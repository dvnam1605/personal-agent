"""Ingestion orchestrator: parse -> profile -> chunk -> embed -> persist.

Runs one source through the pipeline with typed job statuses, per-stage
durations and atomic version activation. One failed file never raises past
this layer; callers inspect the returned observability record.

The parser (and PDF engine) is chosen once per file: the choice is part of the
fingerprint and is reused for the parse. An unchanged fingerprint skips the file
only while its document is active, so a file that comes back after being pruned
is ingested again.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import time
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

import structlog

from app.core.config import ChunkingSettings, get_settings
from app.domain.models.ingestion import (
    IngestionObservability,
    IngestionStatus,
    StoredFingerprintState,
)
from app.domain.models.ingestion.chunks import ChunkLevel
from app.domain.models.ingestion.documents import FingerprintInputs, SourceDocument
from app.domain.models.ingestion.parsed_document import ParseResult, ParseStatus
from app.services.ingestion.chunking.children import SentenceChildChunker
from app.services.ingestion.chunking.document_header import document_header, with_document_header
from app.services.ingestion.chunking.identity import (
    CHILD_CHUNKER_VERSION,
    PARENT_CHUNKER_VERSION,
)
from app.services.ingestion.chunking.parents import SectionParentChunker
from app.services.ingestion.chunking.protocols import ChunkContext
from app.services.ingestion.embedding import LocalEmbeddingService
from app.services.ingestion.enrichment.images import adopt_captions, store_images
from app.services.ingestion.fingerprint import compute_fingerprint, fingerprint_matches_stored
from app.services.ingestion.parsing.base import ParserChoice, choose_parser, parse_source
from app.services.ingestion.parsing.markdown_parser import MARKDOWN_PARSER_VERSION
from app.services.ingestion.persistence import IngestionRepository, UnitOfWork
from app.services.ingestion.profiling import EXTRACTOR_VERSION
from app.services.ingestion.relations.types import RELATIONS_EXTRACTOR_VERSION

logger = structlog.get_logger(__name__)

StatusCallback = Callable[[IngestionStatus], Awaitable[None]]


def logical_document_id_for(source_id: str) -> str:
    """Deterministic grouping key within the String(36) column limit."""
    return "ldg-" + hashlib.sha256(source_id.encode("utf-8")).hexdigest()[:32]


def document_id_for(logical_document_id: str, version_number: int) -> str:
    """Deterministic candidate PK so chunk identity exists before insertion."""
    payload = f"{logical_document_id}#v{version_number}".encode()
    return "doc-" + hashlib.sha256(payload).hexdigest()[:32]


def _parser_version_for(source: SourceDocument) -> str:
    if source.source_type == "preparsed_markdown":
        return MARKDOWN_PARSER_VERSION
    from app.services.ingestion.parsing.docling_parser import docling_version

    return docling_version()


def _accepts_batch_callback(embedding: Any) -> bool:
    """Whether ``embedding.embed_documents`` takes a ``batch_callback`` keyword.

    Test doubles and older services may not, so support is checked up front
    instead of catching a ``TypeError`` that could come from inside the call.
    """
    try:
        params = inspect.signature(embedding.embed_documents).parameters
    except (TypeError, ValueError):
        return False
    return "batch_callback" in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    )


def _parser_name_for(source: SourceDocument) -> str:
    return "markdown" if source.source_type == "preparsed_markdown" else "docling"


class IngestionOrchestrator:
    """Runs one source through the full pipeline with typed status tracking."""

    def __init__(
        self,
        *,
        repository: IngestionRepository,
        transaction: UnitOfWork,
        embedding: LocalEmbeddingService,
        heartbeat_callback: Callable[[str], Awaitable[None]] | None = None,
        chunking_settings: ChunkingSettings | None = None,
        profiler: Any | None = None,
        profile_store: Any | None = None,
        relation_extractor: Any | None = None,
        relation_store: Any | None = None,
        formula_rebuilder: Any | None = None,
        image_describer: Any | None = None,
    ) -> None:
        # Profiling and relations are optional (tests skip the LLM and tables);
        # relations build on the profile, so they need it as well.
        self._profiler = profiler
        self._profiles = profile_store
        self._relation_extractor = relation_extractor
        self._relations = relation_store
        self._formula_rebuilder = formula_rebuilder
        self._image_describer = image_describer
        self._repository = repository
        self._transaction = transaction
        self._embedding = embedding
        self._heartbeat = heartbeat_callback
        self._chunking_settings = (chunking_settings or get_settings().chunking).model_copy()

    async def ingest_source(
        self,
        source: SourceDocument,
        content: bytes,
        *,
        job_id: str | None = None,
        on_status: StatusCallback | None = None,
        force_reindex: bool = False,
        parsed_result: ParseResult | None = None,
    ) -> IngestionObservability:
        """Run one source through the pipeline and return its observability record.

        Unchanged fingerprints skip; failures are recorded, never raised.
        LLM work (profiling, relations) runs before the persistence transaction.
        """
        obs = _Obs(job_id or str(uuid4()), source, len(content))
        choice: ParserChoice | None = None
        if parsed_result is not None and parsed_result.document is not None:
            meta = parsed_result.document.metadata
            identity = (meta.parser_name, meta.parser_version)
        else:
            choice = await asyncio.to_thread(choose_parser, source, content)
            identity = (choice.name, choice.version)
        obs.parser_name, obs.parser_version = identity
        started_stage = time.perf_counter()

        async def mark(status: IngestionStatus) -> None:
            nonlocal started_stage
            obs.status = status
            started_stage = time.perf_counter()
            if on_status is not None:
                await on_status(status)
            if self._heartbeat is not None:
                try:
                    await self._heartbeat(obs.job_id)
                except Exception as exc:  # noqa: BLE001 - heartbeat is best-effort
                    logger.debug(
                        "ingestion_heartbeat_failed",
                        extra={"job_id": obs.job_id, "error": str(exc)},
                    )

        def stage_elapsed() -> float:
            """Seconds since the last stage mark or lap; starts the next lap."""
            nonlocal started_stage
            now = time.perf_counter()
            elapsed, started_stage = round(now - started_stage, 6), now
            return elapsed

        try:
            await mark(IngestionStatus.RUNNING)
            inputs = self._fingerprint_inputs(source, parser_version=identity[1])
            fingerprint = compute_fingerprint(inputs).fingerprint
            logical_id = logical_document_id_for(source.source_id)

            # Read outside the transaction; persist_candidate re-checks under a
            # row lock and resolves concurrent version races.
            state = await self._repository.latest_state(logical_id)
            if (
                state is not None
                and state.is_active
                and fingerprint_matches_stored(state.fingerprint, inputs)
                and not force_reindex
            ):
                obs.warnings.append("fingerprint unchanged; skipping reindex")
                await mark(IngestionStatus.SKIPPED)
                return obs.freeze()

            version_number = state.version_number + 1 if state else 1
            document_id = document_id_for(logical_id, version_number)

            await mark(IngestionStatus.PARSING)
            # A pre-parsed result (e.g. parsed on another machine) skips parsing.
            parsed = parsed_result or await parse_source(source, content, choice=choice)
            obs.durations["parse"] = stage_elapsed()
            if parsed.quality is not None:
                obs.warnings.extend(parsed.quality.parse_warnings)

            if parsed.status is ParseStatus.NEEDS_OCR:
                obs.failure_reason = (
                    parsed.failure_reason or "Document requires OCR before ingestion"
                )
                logger.warning(
                    "ingestion_needs_ocr",
                    extra={
                        "source_id": source.source_id,
                        "filename": source.filename,
                        "failure_reason": obs.failure_reason,
                    },
                )
                await mark(IngestionStatus.NEEDS_OCR)
                return obs.freeze()
            if parsed.status is not ParseStatus.PARSED or parsed.document is None:
                obs.failure_reason = parsed.failure_reason or f"parse {parsed.status.value}"
                await mark(IngestionStatus.FAILED)
                return obs.freeze()
            tree = parsed.document
            if self._formula_rebuilder is not None:
                tree = await self._formula_rebuilder.arebuild(tree)
            # Image files are kept whatever happens next; chunks refer to them by key.
            await asyncio.to_thread(store_images, tree)
            tree = adopt_captions(tree)
            if self._image_describer is not None:
                tree = await self._image_describer.adescribe(tree)
            obs.durations["enrichment"] = stage_elapsed()

            # Profile before the transaction so an LLM call never holds it open.
            profile_draft = None
            profile_overrides: dict[str, Any] = {}
            if self._profiler is not None and self._profiles is not None:
                profile_overrides = await self._profiles.overrides_for(logical_id)
                profile_draft = await self._profiler.aprofile(tree, overrides=profile_overrides)
                obs.durations["profile"] = stage_elapsed()

            await mark(IngestionStatus.BUILDING_PARENTS)
            chunk_context = self._chunk_context(source, document_id)
            parents = SectionParentChunker(chunk_context, self._chunking_settings).build_parents(
                tree
            )
            obs.durations["parents"] = stage_elapsed()

            # May call an LLM, so it also runs before the transaction.
            relation_drafts = None
            if (
                profile_draft is not None
                and self._relation_extractor is not None
                and self._relations is not None
            ):
                relation_drafts = await self._relation_extractor.aextract(
                    "\n".join(p.raw_text for p in parents),
                    category=profile_draft.doc_category.value,
                    entities=profile_draft.entities,
                )
                obs.durations["relations"] = stage_elapsed()

            await mark(IngestionStatus.BUILDING_CHILDREN)
            child_chunker = SentenceChildChunker(chunk_context, self._chunking_settings)
            children = [
                (child, parent)
                for parent in parents
                for child in child_chunker.build_children(parent)
            ]
            obs.durations["children"] = stage_elapsed()

            await mark(IngestionStatus.EMBEDDING)
            header = (
                document_header(profile_draft) if self._chunking_settings.document_header else ""
            )
            texts = [with_document_header(header, child.embedding_text) for child, _ in children]
            heartbeat_fn = self._heartbeat
            if heartbeat_fn is not None and _accepts_batch_callback(self._embedding):
                vectors = await self._embedding.embed_documents(
                    texts, batch_callback=lambda: heartbeat_fn(obs.job_id)
                )
            else:
                vectors = await self._embedding.embed_documents(texts)
            obs.durations["embedding"] = stage_elapsed()

            await mark(IngestionStatus.PERSISTING)
            async with self._transaction.transaction() as session:
                result = await self._repository.persist_candidate(
                    session,
                    source=source,
                    logical_document_id=logical_id,
                    document_id=document_id,
                    version_number=version_number,
                    fingerprint=fingerprint,
                    parser_name=obs.parser_name,
                    parser_version=obs.parser_version,
                    force_new_version=force_reindex,
                    parents=parents,
                    children=[
                        (child, vector)
                        for (child, _), vector in zip(children, vectors, strict=True)
                    ],
                )
                persisted_id, persisted_version = result[0], result[1]
                is_dedup = getattr(
                    result,
                    "is_deduplicated",
                    persisted_id != document_id and persisted_version < version_number,
                )
                if is_dedup:
                    obs.status = IngestionStatus.SKIPPED
                    obs.document_id = persisted_id
                    obs.document_version = persisted_version
                    return obs.freeze()

                await self._repository.activate_candidate(
                    session, logical_document_id=logical_id, document_id=persisted_id
                )
                if profile_draft is not None and self._profiles is not None:
                    await self._profiles.save(
                        session,
                        document_id=persisted_id,
                        logical_document_id=logical_id,
                        draft=profile_draft,
                        overrides=profile_overrides,
                    )
                if relation_drafts is not None and self._relations is not None:
                    await self._relations.replace(
                        session,
                        document_id=persisted_id,
                        logical_document_id=logical_id,
                        drafts=relation_drafts,
                    )
            obs.durations["persist"] = stage_elapsed()

            obs.document_id = persisted_id
            obs.document_version = persisted_version
            obs.counts["parent"] = len(parents)
            obs.counts["child"] = sum(1 for c, _ in children if c.level is ChunkLevel.CHILD)
            obs.counts["table_child"] = sum(
                1 for c, _ in children if c.level is ChunkLevel.TABLE_CHILD
            )
            await mark(IngestionStatus.COMPLETED)
            return obs.freeze()
        except Exception as exc:  # noqa: BLE001 - batch isolation contract
            obs.failure_reason = f"{type(exc).__name__}: {exc}"
            obs.status = IngestionStatus.FAILED
            try:
                await mark(IngestionStatus.FAILED)
            except Exception as mark_exc:  # noqa: BLE001 - never mask the original failure
                logger.warning("ingestion_mark_failed_error", error=str(mark_exc))
            return obs.freeze()

    async def sync_decision(
        self, source: SourceDocument
    ) -> tuple[str, StoredFingerprintState | None]:
        """NEW / MODIFIED / UNCHANGED without ingesting."""
        inputs = self._fingerprint_inputs(source)
        logical_id = logical_document_id_for(source.source_id)
        state = await self._repository.latest_state(logical_id)
        if state is None:
            return "NEW", None
        if state.is_active and fingerprint_matches_stored(state.fingerprint, inputs):
            return "UNCHANGED", state
        return "MODIFIED", state

    async def deactivate_source(self, source_id: str) -> bool:
        """Deleted-source policy: archive versions, never hard-delete."""
        logical_id = logical_document_id_for(source_id)
        async with self._transaction.transaction() as session:
            return await self._repository.deactivate_logical_document(session, logical_id)

    def _fingerprint_inputs(
        self, source: SourceDocument, *, parser_version: str | None = None
    ) -> FingerprintInputs:
        embedding = get_settings().embedding
        chunking = self._chunking_settings
        ocr_meta = source.metadata.get("ocr_sidecar") if isinstance(source.metadata, dict) else None
        ocr_source_checksum = (
            ocr_meta.get("source_checksum") if isinstance(ocr_meta, dict) else None
        )
        ocr_engine = ocr_meta.get("engine") if isinstance(ocr_meta, dict) else None
        ocr_engine_version = ocr_meta.get("engine_version") if isinstance(ocr_meta, dict) else None
        ocr_device = ocr_meta.get("device") if isinstance(ocr_meta, dict) else None
        return FingerprintInputs(
            source_id=source.source_id,
            checksum=source.checksum,
            modified_at=source.modified_at,
            size_bytes=source.size_bytes,
            parser_version=parser_version or _parser_version_for(source),
            parent_chunker_version=PARENT_CHUNKER_VERSION,
            child_chunker_version=CHILD_CHUNKER_VERSION,
            embedding_model=embedding.model,
            embedding_dimensions=embedding.dimensions,
            parent_target_tokens=chunking.parent_target_tokens,
            child_target_tokens=chunking.child_target_tokens,
            parent_hard_max_tokens=chunking.parent_hard_max_tokens,
            child_hard_max_tokens=chunking.child_hard_max_tokens,
            ocr_source_checksum=ocr_source_checksum,
            ocr_engine=ocr_engine,
            ocr_engine_version=ocr_engine_version,
            ocr_device=ocr_device,
            document_header=chunking.document_header,
            llm_enrichment=self._llm_enrichment(),
            profile_extractor_version=EXTRACTOR_VERSION if self._profiles_enabled() else None,
            relations_extractor_version=(
                RELATIONS_EXTRACTOR_VERSION if self._relations_enabled() else None
            ),
            embedding_revision=embedding.revision,
            embedding_max_length=embedding.max_length,
        )

    def _profiles_enabled(self) -> bool:
        return self._profiler is not None and self._profiles is not None

    def _relations_enabled(self) -> bool:
        return (
            self._profiles_enabled()
            and self._relation_extractor is not None
            and self._relations is not None
        )

    def _llm_enrichment(self) -> bool:
        """Whether any stage may call an LLM: formulas, image descriptions, profile, relations."""
        return (
            self._formula_rebuilder is not None
            or self._image_describer is not None
            or (self._profiles_enabled() and bool(getattr(self._profiler, "use_llm", False)))
            or (
                self._relations_enabled()
                and bool(getattr(self._relation_extractor, "use_llm", False))
            )
        )

    def _chunk_context(self, source: SourceDocument, document_id: str) -> ChunkContext:
        embedding = get_settings().embedding
        return ChunkContext(
            document_id=document_id,
            document_version_id=document_id,
            source_id=source.source_id,
            title=source.display_title,
            filename=source.filename,
            mime_type=source.mime_type,
            source_type=source.source_type,
            embedding_model=embedding.model,
        )


class _Obs:
    """Mutable accumulator finalized into the frozen observability record."""

    def __init__(self, job_id: str, source: SourceDocument, content_size: int) -> None:
        self.job_id = job_id
        self.source_id = source.source_id
        self.status = IngestionStatus.QUEUED
        self.source_size_bytes = content_size
        self.document_id: str | None = None
        self.document_version: int | None = None
        self.warnings: list[str] = []
        self.failure_reason: str | None = None
        self.parser_name = _parser_name_for(source)
        self.parser_version = _parser_version_for(source)
        self.durations: dict[str, float] = {
            "parse": 0.0,
            "enrichment": 0.0,
            "profile": 0.0,
            "relations": 0.0,
            "parents": 0.0,
            "children": 0.0,
            "embedding": 0.0,
            "persist": 0.0,
        }
        self.counts = {"parent": 0, "child": 0, "table_child": 0}

    def freeze(self) -> IngestionObservability:
        embedding = get_settings().embedding
        return IngestionObservability(
            job_id=self.job_id,
            source_id=self.source_id,
            document_id=self.document_id,
            document_version=self.document_version,
            status=self.status,
            source_size_bytes=self.source_size_bytes,
            parser_name=self.parser_name,
            parser_version=self.parser_version,
            parent_chunker_version=PARENT_CHUNKER_VERSION,
            child_chunker_version=CHILD_CHUNKER_VERSION,
            embedding_model=embedding.model,
            parse_duration_seconds=self.durations["parse"],
            enrichment_duration_seconds=self.durations["enrichment"],
            profile_duration_seconds=self.durations["profile"],
            parent_build_duration_seconds=self.durations["parents"],
            relations_duration_seconds=self.durations["relations"],
            child_build_duration_seconds=self.durations["children"],
            embedding_duration_seconds=self.durations["embedding"],
            persist_duration_seconds=self.durations["persist"],
            parent_count=self.counts["parent"],
            child_count=self.counts["child"],
            table_child_count=self.counts["table_child"],
            warnings=tuple(self.warnings),
            failure_reason=self.failure_reason,
        )
