"""Decision-judge reranking: the "dense + Jev rerank" setting of the DecisionRAG paper.

The first stage (dense or hybrid) proposes candidates; the judge then reads
them side by side — groups of ``group_size`` candidates share one state, the
regime the judge was trained in — and answers one yes/no question per
candidate. Candidates are reordered by P(relevant). Only the top ``depth``
first-stage candidates are judged; the rest keep their first-stage order
behind them. Each candidate is described like a navigation section (document
title, heading path, text), so the judge sees the same text shape as in
training.

A judge outage must not break answering: on :class:`DecisionJudgeError` the
first-stage order is kept and the failure is logged.
"""

from __future__ import annotations

import logging

from app.domain.models.retrieval import RetrievedChunk
from app.services.retrieval.search.decision.describe import section_description
from app.services.retrieval.search.decision.navigator import NavNode, judge_relevance
from app.services.retrieval.search.decision.types import DecisionJudge, DecisionJudgeError

logger = logging.getLogger(__name__)


def chunk_description(chunk: RetrievedChunk, *, max_chars: int = 500) -> str:
    """The section-style text the judge reads for one candidate chunk."""
    meta = chunk.metadata
    title = str(meta.get("profile_title") or meta.get("document_title") or "")
    headings = [str(h) for h in meta.get("heading_path") or []]
    return section_description(
        headings, chunk.content_raw, document_title=title, max_chars=max_chars
    )


class DecisionReranker:
    """``Reranker`` that orders first-stage candidates by a decision judge's P(relevant)."""

    def __init__(self, judge: DecisionJudge, *, group_size: int = 8, depth: int = 40) -> None:
        if group_size <= 0 or depth <= 0:
            raise ValueError("group_size and depth must be positive")
        self._judge = judge
        self._group_size = group_size
        self._depth = depth

    @property
    def model_name(self) -> str:
        return f"decision:{self._judge.model_name}"

    async def rerank(
        self, query: str, candidates: list[RetrievedChunk], top_k: int
    ) -> list[RetrievedChunk]:
        """Judged candidates best first, then the unjudged tail; the best ``top_k`` of them."""
        if not candidates or top_k <= 0:
            return []
        pool = candidates[: self._depth]
        nodes = [NavNode(str(i), chunk_description(c)) for i, c in enumerate(pool)]
        try:
            scored = await judge_relevance(self._judge, query, nodes, group_size=self._group_size)
        except DecisionJudgeError:
            logger.warning("decision_rerank_failed_keeping_first_stage_order", exc_info=True)
            return candidates[:top_k]
        judged = sorted(
            ((s.score, int(s.node.node_id)) for s in scored), key=lambda item: item[0], reverse=True
        )
        ordered: list[tuple[float | None, int]] = [
            *judged,
            *((None, index) for index in range(len(pool), len(candidates))),
        ]
        return [
            candidates[index].model_copy(
                update={
                    "rerank_model": self.model_name,
                    "pre_rerank_rank": index + 1,
                    "rerank_score": score,
                    "rerank_rank": position,
                }
            )
            for position, (score, index) in enumerate(ordered[:top_k], start=1)
        ]
