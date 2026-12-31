"""The summary of a recording: main points, decisions and tasks, written by the model."""

from __future__ import annotations

from typing import Any

from app.infrastructure.db.models import Recording
from app.services.meetings.minutes import write_minutes
from app.services.recordings.transcript import (
    conversation_text,
    speaker_labels,
    when_recorded,
)

# A long answer is sometimes broken JSON; asking again usually gives a sound one.
ATTEMPTS = 2


async def write_summary(recording: Recording) -> dict[str, Any] | None:
    """Summarise the corrected conversation; None when the model gave nothing usable.

    It shares the writer of Meet minutes, so the conversation reaches the model only inside
    the untrusted boundary: whatever was said cannot instruct the assistant.
    """
    for _ in range(ATTEMPTS):
        minutes = await write_minutes(
            recording.title,
            when_recorded(recording.recorded_at),
            speaker_labels(recording.turns, recording.names),
            None,
            conversation_text(recording.turns, recording.names),
        )
        if minutes.summary or minutes.decisions or minutes.action_items:
            return {
                "summary": minutes.summary,
                "decisions": minutes.decisions,
                "action_items": minutes.action_items,
            }
    return None
