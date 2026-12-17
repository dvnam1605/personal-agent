"""Settings-driven wiring for the retrieval pipeline (hybrid RRF + ViRanker).

Default production stack (ADR-0012, rag-retrieval-strategy §3-5)::

    Dense (pgvector HNSW) + Sparse (PostgreSQL FTS)
      → parallel RRF fusion (k=60) → diversity
      → ViRanker cross-encoder rerank → expansion → budget packing
      → sufficiency (calibrated threshold) → bounded retry.

``RetrievalPipeline`` keeps ``IdentityReranker`` + zero-threshold defaults so
unit tests stay deterministic and torch-free; use the builders here whenever
real settings should decide. All heavy model loads stay lazy (first
``embed``/``rerank`` call), so building a pipeline never touches torch/disk —
except :func:`resolve_embedding_snapshot_path`, which resolves the cached
snapshot path when ``EMBEDDING__LOCAL_PATH`` is unset.
"""

from __future__ import annotations

import logging
from typing import Any

from app.core.config import Settings
from app.core.config import settings as global_settings
from app.domain.models.retrieval import RetrievalMode
from app.services.ingestion.embedding import (
    EmbeddingBackend,
    EmbeddingContract,
    LocalEmbeddingService,
    TransformersPoolingBackend,
)
from app.services.retrieval.answer.synthesis import (
    AnswerSynthesizer,
    GenerateCallback,
    PromptAnswerSynthesizer,
)
from app.services.retrieval.evidence.retry import RetryPolicy
from app.services.retrieval.evidence.sufficiency import (
    DEFAULT_MIN_SCORE_THRESHOLD,
    SufficiencyChecker,
)
from app.services.retrieval.pipeline import DEFAULT_RERANK_TOP_K_MAX, RetrievalPipeline
from app.services.retrieval.provider import RowProvider, SqlAlchemyRowProvider
from app.services.retrieval.search.dense import DenseRetrievalService
from app.services.retrieval.search.hybrid import DEFAULT_RRF_K, HybridRetrievalService
from app.services.retrieval.search.rerank import IdentityReranker, Reranker, ViRankerReranker
from app.services.retrieval.search.sparse import SparseRetrievalService

logger = logging.getLogger(__name__)


def resolve_embedding_snapshot_path(settings_obj: Settings | None = None) -> str:
    """Return the local embedding snapshot directory.

    ``EMBEDDING__LOCAL_PATH`` wins when set; otherwise resolve the cached
    HuggingFace snapshot for ``EMBEDDING__MODEL``. Falls back to downloading
    from HuggingFace Hub if local cache is missing.
    """
    from app.core.config import resolve_project_path

    cfg = (settings_obj or global_settings).embedding
    if cfg.local_path:
        return str(resolve_project_path(cfg.local_path))
    from huggingface_hub import snapshot_download

    try:
        return snapshot_download(cfg.model, revision=cfg.revision, local_files_only=True)
    except Exception as exc:  # noqa: BLE001 - fallback to remote download when local snapshot misses
        logger.warning(
            "Local embedding snapshot for '%s' not found. Falling back to HuggingFace Hub download: %s",
            cfg.model,
            exc,
        )
        return snapshot_download(cfg.model, revision=cfg.revision, local_files_only=False)


_shared_embedding_service: LocalEmbeddingService | None = None


def get_shared_embedding_service(
    settings_obj: Settings | None = None,
) -> LocalEmbeddingService:
    """Return the process-wide shared LocalEmbeddingService singleton."""
    global _shared_embedding_service
    if _shared_embedding_service is None:
        _shared_embedding_service = build_embedding_service(settings_obj)
    return _shared_embedding_service


def build_embedding_service(
    settings_obj: Settings | None = None,
    *,
    backend: EmbeddingBackend | None = None,
    batch_size: int | None = None,
) -> LocalEmbeddingService:
    """Build the local Vietnamese embedding service from settings."""
    resolved = settings_obj or global_settings
    cfg = resolved.embedding
    service_backend = backend or TransformersPoolingBackend(
        resolve_embedding_snapshot_path(resolved),
        max_length=cfg.max_length,
        device=(cfg.device.strip() if cfg.device else None),
    )
    return LocalEmbeddingService(
        backend=service_backend,
        contract=EmbeddingContract(model_name=cfg.model, dimensions=cfg.dimensions),
        batch_size=batch_size or cfg.batch_size,
    )


def build_reranker(
    settings_obj: Settings | None = None,
    *,
    use_viranker: bool = True,
) -> Reranker:
    """Build the production reranker: ViRanker cross-encoder by default."""
    if not use_viranker:
        return IdentityReranker()
    resolved = settings_obj or global_settings
    return ViRankerReranker.from_settings(resolved.reranker)


def build_decision_reranker(settings_obj: Settings | None = None) -> Reranker:
    """The decision-judge reranker over the served judge (``DECISION_JUDGE__*`` settings)."""
    from app.services.retrieval.search.decision.local import LocalDecisionJudge
    from app.services.retrieval.search.decision.rerank import DecisionReranker

    cfg = (settings_obj or global_settings).decision_judge
    judge = LocalDecisionJudge(
        cfg.base_url,
        cfg.model,
        api_key=cfg.api_key,
        temperature=cfg.temperature,
        max_concurrency=cfg.max_concurrency,
        timeout_seconds=cfg.timeout_seconds,
    )
    return DecisionReranker(
        judge,
        group_size=cfg.group_size,
        depth=cfg.rerank_depth,
        deadline_seconds=cfg.deadline_seconds or 2 * cfg.timeout_seconds,
        breaker_failures=cfg.breaker_failures,
        breaker_cooldown_seconds=cfg.breaker_cooldown_seconds,
        min_score=cfg.min_score,
    )


KNOWLEDGE_MAX_CANDIDATES = 16


def build_knowledge_pipeline(
    settings_obj: Settings | None = None, *, max_candidates: int = KNOWLEDGE_MAX_CANDIDATES
) -> RetrievalPipeline:
    """The pipeline every knowledge answer uses: chat route and agentic retrieval tool alike.

    Dense first stage, no per-document cap; ``DECISION_JUDGE__ENABLED`` adds the judge
    rerank. Measured on the 201-query evaluation set (169 answerable): dense beat hybrid
    RRF (Hit@1 0.734 vs 0.657) and dropping the cap of 4 chunks per document raised
    R@10 from 0.828 to 0.921, because answers sit in several neighbouring chunks of one
    long document. Compare requests still get their balanced cap from
    ``apply_diversity``. Partial coverage is not retried: the same ``max_candidates``
    best chunks would be kept from a deeper pool, so a second round (and a second judge
    pass) could not bring a missing document in.

    With the judge off, ``RETRIEVAL__KNOWLEDGE_RERANKER=viranker`` puts the local
    cross-encoder over the dense candidates instead (cheap, no GPU server); the
    sufficiency gate then follows the reranker's calibrated threshold.
    """
    resolved = settings_obj or global_settings
    judge = resolved.decision_judge
    return build_retrieval_pipeline(
        settings_obj,
        use_viranker=not judge.enabled and resolved.retrieval.knowledge_reranker == "viranker",
        reranker=build_decision_reranker(settings_obj) if judge.enabled else None,
        first_stage=judge.first_stage if judge.enabled else "dense",
        per_document_cap=None,
        rerank_top_k_max=max_candidates,
        retry_policy=RetryPolicy(retry_on_partial=False),
    )


def build_retrieval_pipeline(
    settings_obj: Settings | None = None,
    provider: RowProvider | None = None,
    *,
    engine: Any | None = None,
    hybrid_service: Any | None = None,
    embedding_service: LocalEmbeddingService | None = None,
    reranker: Reranker | None = None,
    use_viranker: bool = True,
    rerank_top_k_max: int = DEFAULT_RERANK_TOP_K_MAX,
    per_document_cap: int | None = None,
    sufficiency_checker: SufficiencyChecker | None = None,
    retry_policy: RetryPolicy | None = None,
    synthesizer: AnswerSynthesizer | None = None,
    generate: GenerateCallback | None = None,
    rrf_k: int = DEFAULT_RRF_K,
    first_stage: str = "hybrid",
) -> RetrievalPipeline:
    """Assemble the full hybrid + cross-encoder pipeline from settings.

    An explicit ``reranker`` (or ``sufficiency_checker``) always wins; otherwise
    a ``ViRankerReranker`` is built when ``use_viranker`` is true and the
    sufficiency gate is calibrated to ``RERANKER__THRESHOLD`` (sigmoid-scale
    cross-encoder scores). A dense first stage kept in its own order is gated on
    ``RETRIEVAL__DENSE_MIN_SCORE`` (cosine); hybrid RRF with ``IdentityReranker``
    keeps the zero-threshold baseline. Dense, sparse and expansion share one ``RowProvider``.
    ``first_stage="dense"`` drops the sparse branch: the candidate generator is
    then dense retrieval alone (the DecisionRAG paper's "dense + reranker" setup).
    """
    resolved = settings_obj or global_settings
    if provider is None and engine is not None:
        provider = SqlAlchemyRowProvider(engine)
    shared_provider: RowProvider = provider or SqlAlchemyRowProvider()

    if hybrid_service is not None:
        hybrid = hybrid_service
    else:
        embedding = embedding_service or get_shared_embedding_service(resolved)
        dense = DenseRetrievalService(embedding_service=embedding, provider=shared_provider)
        hybrid = (
            dense
            if first_stage == "dense"
            else HybridRetrievalService(
                dense_service=dense,
                sparse_service=SparseRetrievalService(provider=shared_provider),
                k=rrf_k,
            )
        )

    effective_reranker = (
        reranker if reranker is not None else build_reranker(resolved, use_viranker=use_viranker)
    )
    effective_sufficiency = sufficiency_checker
    if effective_sufficiency is None:
        if isinstance(effective_reranker, ViRankerReranker):
            effective_sufficiency = SufficiencyChecker(
                min_score_threshold=resolved.reranker.threshold
            )
        elif first_stage == "dense" and isinstance(effective_reranker, IdentityReranker):
            # Dense order kept as is: the scores are cosine similarities.
            effective_sufficiency = SufficiencyChecker(
                min_score_threshold=resolved.retrieval.dense_min_score,
                score_floor_modes=frozenset({RetrievalMode.CORPUS_SEARCH}),
            )
        else:
            effective_sufficiency = SufficiencyChecker(
                min_score_threshold=DEFAULT_MIN_SCORE_THRESHOLD
            )

    effective_synthesizer = synthesizer
    if effective_synthesizer is None and generate is not None:
        effective_synthesizer = PromptAnswerSynthesizer(generate=generate)

    pipeline = RetrievalPipeline(
        hybrid,
        shared_provider,
        reranker=effective_reranker,
        per_document_cap=per_document_cap,
        rerank_top_k_max=rerank_top_k_max,
        sufficiency_checker=effective_sufficiency,
        retry_policy=retry_policy or RetryPolicy(),
        synthesizer=effective_synthesizer,
    )
    logger.info(
        "retrieval_pipeline_built",
        extra={
            "reranker": type(effective_reranker).__name__,
            "rrf_k": rrf_k,
            "rerank_top_k_max": rerank_top_k_max,
            "min_score_threshold": effective_sufficiency._min_score,
        },
    )
    return pipeline
