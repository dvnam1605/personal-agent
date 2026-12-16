"""Optional LangSmith tracing of requests, model calls and agentic runs.

Tracing is off unless ``LANGSMITH__TRACING_ENABLED`` is true and an API key is
set. ``configure_tracing`` then exports the variables the LangSmith SDK reads, so
LangGraph runs are traced as well, and ``traced`` spans wrap the request and each
model call. When tracing is off the spans cost nothing beyond a flag check.

Turning it on sends prompts, retrieved text and mail content to the configured
LangSmith endpoint; that is the operator's decision, which is why it is opt-in.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from typing import Any, TypeVar

from app.core.config import settings

logger = logging.getLogger(__name__)

F = TypeVar("F", bound=Callable[..., Any])


def tracing_enabled() -> bool:
    """Whether LangSmith tracing is configured and switched on."""
    config = settings.langsmith
    return bool(config.tracing_enabled and (config.api_key or "").strip())


def configure_tracing() -> bool:
    """Export the LangSmith variables when tracing is enabled; returns whether it is."""
    if not tracing_enabled():
        return False
    config = settings.langsmith
    os.environ["LANGSMITH_TRACING"] = "true"
    os.environ["LANGSMITH_API_KEY"] = str(config.api_key)
    os.environ["LANGSMITH_ENDPOINT"] = config.endpoint
    os.environ["LANGSMITH_PROJECT"] = config.project
    logger.info("langsmith_tracing_enabled", extra={"project": config.project})
    return True


def traced(name: str, run_type: str = "chain") -> Callable[[F], F]:
    """Wrap a function in a LangSmith span when tracing is enabled at import time."""

    def decorate(function: F) -> F:
        if not tracing_enabled():
            return function
        from langsmith import traceable

        return traceable(name=name, run_type=run_type)(function)  # type: ignore[return-value]

    return decorate


__all__ = ["configure_tracing", "traced", "tracing_enabled"]
