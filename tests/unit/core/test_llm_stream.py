"""Reading one frame of a streamed chat completion."""

from __future__ import annotations

import pytest

from app.core.llm import _frame_text


def test_a_text_frame_gives_its_text() -> None:
    assert _frame_text('{"choices": [{"delta": {"content": "xin chào"}}]}') == "xin chào"


@pytest.mark.parametrize(
    "frame",
    [
        "not json",
        "[1, 2]",
        '"text"',
        "{}",
        '{"choices": null}',
        '{"choices": []}',
        '{"choices": ["text"]}',
        '{"choices": [{"delta": null}]}',
        '{"choices": [{"delta": "text"}]}',
        '{"choices": [{"delta": {"role": "assistant"}}]}',
        '{"choices": [{"delta": {"content": null}}]}',
    ],
)
def test_a_frame_without_text_is_skipped(frame: str) -> None:
    assert _frame_text(frame) is None
