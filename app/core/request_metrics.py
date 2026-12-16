"""Per-request timing of pipeline stages, a count of model calls and the tokens they used.

One ``RequestMetrics`` lives in a context variable for the length of a query. Code
anywhere below the orchestrator wraps a step in ``stage("name")``, reports a model
call with ``count_call("kind")`` and its ``usage`` block with ``record_usage``; all
three do nothing when no request is being measured (scripts, ingestion, tests).
Tasks spawned during the request share the same object, so parallel work adds up: a
stage's value is the time spent in it summed over every entry, which can exceed
wall-clock time for steps that run concurrently.

Token counts come from the gateway's OpenAI-style ``usage`` (streamed answers carry
none, so they are not counted). Cached prompt tokens are read from either the
OpenAI field (``prompt_tokens_details.cached_tokens``) or the Anthropic one
(``cache_read_input_tokens``), which shows whether prompt caching hits at all. The
cost is an estimate from the per-million-token prices in ``settings.llm``.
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
    tokens: dict[str, int] = field(default_factory=dict)

    def snapshot(self) -> dict[str, Any]:
        """The numbers as plain JSON: stage seconds, LLM calls by kind, judge calls apart."""
        llm = {kind: count for kind, count in self.calls.items() if kind != JUDGE_CALL}
        return {
            "stage_seconds": {name: round(value, 3) for name, value in self.stages.items()},
            "llm_calls": sum(llm.values()),
            "llm_calls_by_kind": llm,
            "judge_calls": self.calls.get(JUDGE_CALL, 0),
            "tokens": dict(self.tokens),
            "estimated_cost_usd": round(estimated_cost_usd(self.tokens), 6),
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


def add_stage(name: str, seconds: float) -> None:
    """Add ``seconds`` to stage ``name``, for a span measured by hand.

    A streamed step (time to first token, a generator crossing ``yield``) cannot sit
    inside one ``with stage(...)`` block, so it reports its own duration here.
    """
    metrics = _CURRENT.get()
    if metrics is not None:
        metrics.stages[name] = metrics.stages.get(name, 0.0) + seconds


def count_call(kind: str) -> None:
    """Record one model call of ``kind`` (``JUDGE_CALL`` for the decision judge)."""
    metrics = _CURRENT.get()
    if metrics is not None:
        metrics.calls[kind] = metrics.calls.get(kind, 0) + 1


def usage_tokens(usage: Any) -> dict[str, int]:
    """Prompt, completion and cached-prompt tokens of one OpenAI-style ``usage`` block."""
    if not isinstance(usage, dict):
        return {}
    details = usage.get("prompt_tokens_details")
    cached = (details.get("cached_tokens") if isinstance(details, dict) else None) or usage.get(
        "cache_read_input_tokens"
    )
    counts = {
        "prompt": usage.get("prompt_tokens"),
        "completion": usage.get("completion_tokens"),
        "cached_prompt": cached,
    }
    return {key: int(value) for key, value in counts.items() if isinstance(value, int | float)}


def record_usage(usage: Any) -> None:
    """Add one response's token usage to the current request."""
    metrics = _CURRENT.get()
    if metrics is None:
        return
    for key, value in usage_tokens(usage).items():
        metrics.tokens[key] = metrics.tokens.get(key, 0) + value


def estimated_cost_usd(tokens: dict[str, int]) -> float:
    """Cost of ``tokens`` at the configured prices; cached prompt tokens at the cached price."""
    from app.core.config import settings

    llm = settings.llm
    cached = tokens.get("cached_prompt", 0)
    fresh = max(tokens.get("prompt", 0) - cached, 0)
    return (
        fresh * llm.price_input_per_mtok
        + cached * llm.price_cached_input_per_mtok
        + tokens.get("completion", 0) * llm.price_output_per_mtok
    ) / 1_000_000


__all__ = [
    "JUDGE_CALL",
    "RequestMetrics",
    "count_call",
    "estimated_cost_usd",
    "record_usage",
    "stage",
    "start_request_metrics",
    "usage_tokens",
]
