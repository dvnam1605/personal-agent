"""Process one recording in its own process: ``python -m app.services.speech.job``.

Progress goes to stdout as one JSON object per line (``percent``, ``step``); the result is
written to a file. A recording that cannot be used is reported as an ``error`` line and exit
code 2. Running apart gives the memory of the models back and keeps a crash in a native
library away from the assistant.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from app.core.config import settings
from app.core.settings.paths import resolve_project_path
from app.domain.errors import ValidationError
from app.services.speech.dialogue import transcribe_dialogue

REJECTED = 2
NICENESS = 10


def _say(**fields: object) -> None:
    print(json.dumps(fields), flush=True)


def main() -> int:
    """Parse the arguments, run the pipeline and write the dialogue as JSON."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("result", type=Path)
    parser.add_argument("--playback", type=Path)
    parser.add_argument("--speakers", type=int, default=0)
    args = parser.parse_args()
    lower_priority = getattr(os, "nice", None)  # absent on Windows
    if lower_priority is not None:
        lower_priority(NICENESS)
    try:
        dialogue = transcribe_dialogue(
            args.source,
            models=resolve_project_path(settings.speech.model_dir),
            playback=args.playback,
            speakers=args.speakers,
            max_seconds=settings.recording.max_minutes * 60,
            workers=settings.recording.workers,
            progress=lambda percent, step: _say(percent=percent, step=step),
        )
    except ValidationError as exc:
        _say(error=exc.message)
        return REJECTED
    args.result.write_text(dialogue.model_dump_json(), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
