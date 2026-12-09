"""Let code deep in a request show answer text to the user while it is written.

The SSE path installs a sink for the length of a non-streamed handler (the
multi-domain supervisor). A step that writes the final answer with a streamed model
call passes each piece to ``emit_token``; without a sink (JSON path, scripts, tests)
nothing happens and the caller simply returns its text as before. Tasks spawned
during the request share the sink.

The same goes for progress: a long step names what it is doing with ``emit_status``
and the SSE path shows that line until the answer starts.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

TokenSink = Callable[[str], None]

_SINK: ContextVar[TokenSink | None] = ContextVar("live_token_sink", default=None)
_STATUS_SINK: ContextVar[TokenSink | None] = ContextVar("live_status_sink", default=None)


@contextmanager
def token_sink(sink: TokenSink) -> Iterator[None]:
    """Route ``emit_token`` calls made inside the block to ``sink``."""
    token = _SINK.set(sink)
    try:
        yield
    finally:
        _SINK.reset(token)


@contextmanager
def status_sink(sink: TokenSink) -> Iterator[None]:
    """Route ``emit_status`` calls made inside the block to ``sink``."""
    token = _STATUS_SINK.set(sink)
    try:
        yield
    finally:
        _STATUS_SINK.reset(token)


def emit_status(message: str) -> None:
    """Tell the user what the request is doing now, when it is being streamed."""
    sink = _STATUS_SINK.get()
    if sink is not None and message:
        sink(message)


def live_tokens_wanted() -> bool:
    """Whether someone is listening, so a streamed model call is worth making."""
    return _SINK.get() is not None


def emit_token(delta: str) -> None:
    """Show ``delta`` to the user now, when the request is being streamed."""
    sink = _SINK.get()
    if sink is not None and delta:
        sink(delta)


__all__ = [
    "TokenSink",
    "emit_status",
    "emit_token",
    "live_tokens_wanted",
    "status_sink",
    "token_sink",
]
