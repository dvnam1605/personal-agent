"""Rank sections for every evaluation query with the production retrieval stack.

The rankings mirror the baselines of the DecisionRAG paper on this corpus:

- ``dense``: top-100 CHILD chunks by embedding distance;
- ``hybrid``: dense + sparse fused by RRF (top-100 each);
- ``production``: what the knowledge route really runs without the judge —
  dense 50 deep, diversity hygiene without a per-document cap, no cross-encoder
  (the route builds its pipeline with ``use_viranker=False``), at most 16 chunks;
- ``previous_production``: the route before that change — hybrid (dense 50,
  sparse 60) with at most 4 chunks per document;
- with ``DECISION_JUDGE__ENABLED=true`` (a served judge), also ``dense_judge``:
  dense top-100 with the judge reordering the top ``rerank_depth`` — what the
  knowledge route returns with the judge on (no per-document cap, top 16).

Cross-encoder baselines (ViRanker, Qwen3-Reranker) run in the Kaggle notebook,
where the models fit next to the judge.

Chunks are mapped to their PARENT sections in rank order, the unit the
navigator returns. Reads the queries as a JSON file path and writes
``{query_id: {ranking: [section ids], "seconds": {ranking: s}}}`` on stdout, so it
runs inside the backend container:

    wsl -e docker exec -i assistant_backend sh -c "cat > /tmp/q.json" < queries.json
    wsl -e docker exec -i assistant_backend python - /tmp/q.json \\
        < scripts/training/decision_judge/dense_baseline.py > baselines.json
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from app.core.config import settings
from app.domain.models.retrieval import RetrievalQuery, RetrievedChunk
from app.services.retrieval.evidence.diversity import apply_diversity
from app.services.retrieval.factory import (
    build_decision_reranker,
    get_shared_embedding_service,
)
from app.services.retrieval.provider import SqlAlchemyRowProvider
from app.services.retrieval.search.dense import DenseRetrievalService
from app.services.retrieval.search.hybrid import HybridRetrievalService
from app.services.retrieval.search.sparse import SparseRetrievalService
from app.services.routing.query.knowledge import (
    _RAG_MAX_CANDIDATES,
    _RAG_TOP_K_DENSE,
    _RAG_TOP_K_SPARSE,
)

TOP_K = 100
JUDGE_ATTEMPTS = 3
PREVIOUS_PER_DOCUMENT_CAP = 4


def parent_ranking(chunks: Sequence[RetrievedChunk]) -> list[str]:
    """Section ids in the order their first child appears."""
    return list(dict.fromkeys(c.parent_id or c.chunk_id for c in chunks))


async def rank_all(queries: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    provider = SqlAlchemyRowProvider()
    dense = DenseRetrievalService(get_shared_embedding_service(), provider=provider)
    hybrid = HybridRetrievalService(dense, SparseRetrievalService(provider=provider))

    def deep(text: str) -> RetrievalQuery:
        return RetrievalQuery(
            original_query=text, search_query=text, top_k_dense=TOP_K, top_k_sparse=TOP_K
        )

    def live(text: str) -> RetrievalQuery:
        return RetrievalQuery(
            original_query=text,
            search_query=text,
            top_k_dense=_RAG_TOP_K_DENSE,
            top_k_sparse=_RAG_TOP_K_SPARSE,
        )

    async def production(text: str) -> list[RetrievedChunk]:
        return apply_diversity(await dense.retrieve(live(text)))[:_RAG_MAX_CANDIDATES]

    async def previous_production(text: str) -> list[RetrievedChunk]:
        diverse = apply_diversity(
            await hybrid.retrieve(live(text)), per_document_cap=PREVIOUS_PER_DOCUMENT_CAP
        )
        return diverse[:_RAG_MAX_CANDIDATES]

    systems: dict[str, Callable[[str], Awaitable[list[RetrievedChunk]]]] = {
        "dense": lambda text: dense.retrieve(deep(text)),
        "hybrid": lambda text: hybrid.retrieve(deep(text)),
        "production": production,
        "previous_production": previous_production,
    }
    if settings.decision_judge.enabled:
        judge = build_decision_reranker()

        async def dense_judge(text: str) -> list[RetrievedChunk]:
            """Judge-reranked dense ranking; retried so a transient outage never scores as dense."""
            chunks = await dense.retrieve(deep(text))
            for _ in range(JUDGE_ATTEMPTS):
                ranked = await judge.rerank(text, chunks, top_k=len(chunks))
                if not ranked or ranked[0].rerank_score is not None:
                    return ranked
            print(f"dense_judge_fallback {text[:60]!r}", file=sys.stderr)
            return ranked

        systems["dense_judge"] = dense_judge
    out: dict[str, dict[str, Any]] = {}
    for item in queries:
        entry: dict[str, Any] = {"seconds": {}}
        for name, run in systems.items():
            started = time.perf_counter()
            entry[name] = parent_ranking(await run(item["query"]))
            entry["seconds"][name] = time.perf_counter() - started
        out[item["id"]] = entry
    return out


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    with open(sys.argv[1], encoding="utf-8") as fh:
        queries = json.load(fh)
    json.dump(asyncio.run(rank_all(queries)), sys.stdout, ensure_ascii=False)


if __name__ == "__main__":
    main()
