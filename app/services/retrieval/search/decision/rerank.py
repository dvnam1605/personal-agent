"""Decision-judge reranking: the "dense + Jev rerank" setting of the DecisionRAG paper.

The first stage (dense or hybrid) proposes candidates; the judge then reads
them side by side — groups of ``group_size`` candidates share one state, the
regime the judge was trained in — and answers one yes/no question per
candidate. Candidates are reordered by P(relevant). Only the top ``depth``
first-stage candidates are judged; the rest keep their first-stage order
behind them. Each candidate is described like a navigation section (document
title, heading path, text), so the judge sees the same text shape as in
training. With ``min_score`` set, judged candidates below it are dropped (the
best one always stays), which shortens the answer prompt.

A judge outage must not break answering, nor slow every question down: a
failed or overdue rerank keeps the first-stage order, and after
``breaker_failures`` failures in a row the judge is skipped for
``breaker_cooldown_seconds`` before one question tries it again.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable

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

    def __init__(
        self,
        judge: DecisionJudge,
        *,
        group_size: int = 8,
        depth: int = 40,
        deadline_seconds: float | None = None,
        breaker_failures: int = 2,
        breaker_cooldown_seconds: float = 60.0,
        min_score: float = 0.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if group_size <= 0 or depth <= 0:
            raise ValueError("group_size and depth must be positive")
        if breaker_failures <= 0:
            raise ValueError("breaker_failures must be positive")
        self._judge = judge
        self._group_size = group_size
        self._depth = depth
        self._deadline = deadline_seconds
        self._breaker_failures = breaker_failures
        self._breaker_cooldown = breaker_cooldown_seconds
        self._min_score = min_score
        self._clock = clock
        self._failures = 0
        self._skip_until = 0.0

    @property
    def model_name(self) -> str:
        return f"decision:{self._judge.model_name}"

    async def rerank(
        self, query: str, candidates: list[RetrievedChunk], top_k: int
    ) -> list[RetrievedChunk]:
        """Judged candidates best first, then the unjudged tail; the best ``top_k`` of them."""
        if not candidates or top_k <= 0:
            return []
        if self._clock() < self._skip_until:
            return candidates[:top_k]
        pool = candidates[: self._depth]
        nodes = [NavNode(str(i), chunk_description(c)) for i, c in enumerate(pool)]
        try:
            async with asyncio.timeout(self._deadline):
                scored = await judge_relevance(
                    self._judge, query, nodes, group_size=self._group_size
                )
        except (DecisionJudgeError, TimeoutError):
            self._record_failure()
            return candidates[:top_k]
        self._failures = 0
        judged = sorted(
            ((s.score, int(s.node.node_id)) for s in scored), key=lambda item: item[0], reverse=True
        )
        kept = [item for item in judged if item[0] >= self._min_score] or judged[:1]
        # With a score cut the unjudged tail would only refill the slots it freed.
        tail = range(len(pool), len(candidates)) if self._min_score <= 0.0 else range(0)
        ordered: list[tuple[float | None, int]] = [*kept, *((None, index) for index in tail)]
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

    def _record_failure(self) -> None:
        """Count a failed rerank and open the breaker once the limit is reached."""
        self._failures += 1
        opened = self._failures >= self._breaker_failures
        if opened:
            self._skip_until = self._clock() + self._breaker_cooldown
            self._failures = 0
        logger.warning(
            "decision_rerank_failed_keeping_first_stage_order",
            extra={"breaker_opened": opened, "cooldown_seconds": self._breaker_cooldown},
            exc_info=True,
        )
