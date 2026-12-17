"""Whether the models the first knowledge question needs are loaded yet.

Startup loads the embedding model and the knowledge pipeline in the background
(``app.main``); that takes about a minute on a small GPU. Until it is done the
readiness probe reports the models as loading and a streamed question says it is
waiting for them, instead of looking stuck. A process that never starts the warmup
(tests, scripts) counts as warm.
"""

from __future__ import annotations

_state = {"warm": True}


def begin_warmup() -> None:
    """Mark the models as loading; called when the startup warmup begins."""
    _state["warm"] = False


def mark_warm() -> None:
    """Mark the models as loaded (or the warmup as given up, so nothing waits on it)."""
    _state["warm"] = True


def is_warm() -> bool:
    """Whether the first question would no longer wait for model loading."""
    return _state["warm"]
