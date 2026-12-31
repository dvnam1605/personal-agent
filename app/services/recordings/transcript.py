"""The conversation of a recording as text, and the names of its speakers."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.core.config import settings

_DEFAULT_LABEL = re.compile(r"\bNgười (\d{1,2})\b")


def speaker_label(names: Mapping[str, str], speaker: int) -> str:
    """The name the user gave this speaker, else "Người 1", "Người 2"…"""
    return names.get(str(speaker)) or f"Người {speaker + 1}"


def speaker_labels(turns: Sequence[Mapping[str, Any]], names: Mapping[str, str]) -> list[str]:
    """Every speaker of the conversation once, in speaker order."""
    speakers = sorted({int(turn["speaker"]) for turn in turns})
    return list(dict.fromkeys(speaker_label(names, speaker) for speaker in speakers))


def conversation_text(turns: Sequence[Mapping[str, Any]], names: Mapping[str, str]) -> str:
    """One "Tên: lời nói" paragraph per speaker change, for the language model."""
    lines: list[str] = []
    previous = None
    for turn in turns:
        label, text = speaker_label(names, int(turn["speaker"])), str(turn["text"]).strip()
        if not text:
            continue
        if label == previous:
            lines[-1] += f" {text}"
        else:
            lines.append(f"{label}: {text}")
        previous = label
    return "\n".join(lines)


def with_names(value: Any, names: Mapping[str, str]) -> Any:
    """Replace "Người N" by the name given since, anywhere in a stored summary."""
    if isinstance(value, str):
        return _DEFAULT_LABEL.sub(lambda m: names.get(str(int(m[1]) - 1)) or m[0], value)
    if isinstance(value, list):
        return [with_names(item, names) for item in value]
    if isinstance(value, dict):
        return {key: with_names(item, names) for key, item in value.items()}
    return value


def when_recorded(recorded_at: datetime) -> str:
    """Local date and time of the recording, as shown in minutes and reports."""
    return f"{recorded_at.astimezone(ZoneInfo(settings.proactive.timezone)):%H:%M %d/%m/%Y}"
