"""Per-request timing of pipeline stages and a count of model calls.

One ``RequestMetrics`` lives in a context variable for the length of a query. Code
anywhere below the orchestrator wraps a step in ``stage("name")`` or reports a model
call with ``count_call("kind")``; both do nothing when no request is being measured
(scripts, ingestion, tests). Tasks spawned during the request share the same object,
so parallel work adds up: a stage's value is the time spent in it summed over every
entry, which can exceed wall-clock time for steps that run concurrently.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

JUDGE_CALL = "judge"


@dataclass
class RequestMetrics:
    """Seconds per stage and calls per kind, collected while one query runs."""

    stages: dict[str, float] = field(default_factory=dict)
    calls: dict[str, int] = field(default_factory=dict)

    def snapshot(self) -> dict[str, Any]:
        """The numbers as plain JSON: stage seconds, LLM calls by kind, judge calls apart."""
        llm = {kind: count for kind, count in self.calls.items() if kind != JUDGE_CALL}
        return {
            "stage_seconds": {name: round(value, 3) for name, value in self.stages.items()},
            "llm_calls": sum(llm.values()),
            "llm_calls_by_kind": llm,
            "judge_calls": self.calls.get(JUDGE_CALL, 0),
        }


_CURRENT: ContextVar[RequestMetrics | None] = ContextVar("request_metrics", default=None)


def start_request_metrics() -> RequestMetrics:
    """Begin measuring the current request, replacing any earlier measurement."""
    metrics = RequestMetrics()
    _CURRENT.set(metrics)
    return metrics


@contextmanager
def stage(name: str) -> Iterator[None]:
    """Add the time spent inside the block to stage ``name`` of the current request."""
    metrics = _CURRENT.get()
    if metrics is None:
        yield
        return
    started = time.perf_counter()
    try:
        yield
    finally:
        metrics.stages[name] = metrics.stages.get(name, 0.0) + time.perf_counter() - started


def count_call(kind: str) -> None:
    """Record one model call of ``kind`` (``JUDGE_CALL`` for the decision judge)."""
    metrics = _CURRENT.get()
    if metrics is not None:
        metrics.calls[kind] = metrics.calls.get(kind, 0) + 1


__all__ = ["JUDGE_CALL", "RequestMetrics", "count_call", "stage", "start_request_metrics"]
