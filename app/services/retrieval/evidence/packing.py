"""Context packing under an explicit token budget.

Greedy fill in caller-priority order; the hard max is respected exactly —
overflow whole units are DROPPED with a warning, never truncated mid-chunk
(rag strategy §7). ``EvidenceBundle.retrieval_trace_id`` gets a fresh uuid4
hex unless the caller supplies one.
"""

from __future__ import annotations

import logging
import math
import uuid
from typing import Any

from app.domain.models.retrieval import Evidence, EvidenceBundle, EvidenceUnitKind, RetrievedChunk
from app.services.ingestion.chunking.tokens import estimate_tokens
from app.services.retrieval.search.sql import preferred_filename

logger = logging.getLogger(__name__)

# Internal routing keys stripped from citation-facing anchor payloads.
_INTERNAL_META_KEYS = frozenset({"node_type", "heading_path", "retrieval_sources"})


def citation_anchors(metadata: dict[str, Any]) -> dict[str, Any]:
    """Keep only citation-facing metadata keys on evidence items."""
    return {key: value for key, value in metadata.items() if key not in _INTERNAL_META_KEYS}


def unit_for_chunk(
    chunk: RetrievedChunk,
    *,
    kind: EvidenceUnitKind | None = None,
) -> Evidence:
    """Wrap a standalone CHILD/TABLE_CHILD hit into a packable unit."""
    resolved_kind: EvidenceUnitKind = kind or (
        "TABLE_CHILD" if chunk.metadata.get("node_type") == "TABLE_CHILD" else "CHILD"
    )
    headings = [str(item) for item in chunk.metadata.get("heading_path", [])]
    doc_ver_id = chunk.metadata.get("document_version_id") or chunk.document_id
    doc_ver = chunk.metadata.get("version_number")
    anchors = citation_anchors(chunk.metadata)
    if doc_ver is not None and anchors.get("version_number") is None:
        anchors["version_number"] = doc_ver
    return Evidence(
        kind=resolved_kind,
        content_raw=chunk.content_raw,
        token_estimate=estimate_tokens(chunk.content_raw),
        primary_chunk_id=chunk.chunk_id,
        document_id=chunk.document_id,
        document_version_id=str(doc_ver_id) if doc_ver_id is not None else None,
        parent_id=chunk.parent_id,
        chunk_ids=[chunk.chunk_id],
        heading_path=headings,
        anchors=anchors,
        score=chunk.score,
        rerank_score=chunk.rerank_score,
        title=chunk.metadata.get("document_title"),
        filename=preferred_filename(chunk.metadata),
        source_type=chunk.metadata.get("source_type"),
    )


def build_bundle(
    units: list[Evidence],
    *,
    token_budget: int,
    trace_id: str | None = None,
) -> EvidenceBundle:
    """Greedy fill; drop-with-warning overflow preserves byte-exact hard max."""
    packed: list[Evidence] = []
    total_tokens = 0
    dropped = 0
    for unit in units:
        if total_tokens + unit.token_estimate <= token_budget:
            packed.append(unit)
            total_tokens += unit.token_estimate
        else:
            dropped += 1
            logger.warning(
                "context_pack_overflow",
                extra={
                    "primary_chunk_id": unit.primary_chunk_id,
                    "unit_kind": unit.kind,
                    "unit_tokens": unit.token_estimate,
                    "budget": token_budget,
                },
            )
    if dropped:
        logger.warning("context_pack_dropped_units", extra={"count": dropped})
    return EvidenceBundle(
        items=packed,
        total_tokens=total_tokens,
        documents_used=sorted({unit.document_id for unit in packed}),
        parent_ids_used=sorted(
            {
                unit.parent_id
                for unit in packed
                if unit.kind in ("PARENT", "NEIGHBOR_GROUP") and unit.parent_id
            }
        ),
        retrieval_trace_id=trace_id or uuid.uuid4().hex,
    )


def in_reading_order(bundle: EvidenceBundle) -> EvidenceBundle:
    """The same evidence, grouped by document and ordered by page inside each one.

    Packing fills the budget in relevance order, which scatters the pieces of
    one procedure: a step that ends "run the commands below" can sit after
    the commands it points to, with another document in between. The answer
    model reads the bundle as text, so each document's units are put back in
    page order; documents keep the order of their best unit, and units
    without a page keep their relevance order.
    """
    first_rank: dict[str, int] = {}
    for rank, item in enumerate(bundle.items):
        first_rank.setdefault(_document_key(item), rank)

    def key(ranked: tuple[int, Evidence]) -> tuple[int, float, float, int]:
        rank, item = ranked
        return (
            first_rank[_document_key(item)],
            _page(item, "page_start"),
            _page(item, "page_end"),
            rank,
        )

    ordered = [item for _, item in sorted(enumerate(bundle.items), key=key)]
    return bundle.model_copy(update={"items": ordered})


def _document_key(item: Evidence) -> str:
    return str(item.document_version_id or item.document_id)


def _page(item: Evidence, anchor: str) -> float:
    """The page anchor as a number; units without one sort after the paged ones."""
    value = item.anchors.get(anchor)
    if value is None:
        return math.inf
    try:
        return float(value)
    except (TypeError, ValueError):
        return math.inf
