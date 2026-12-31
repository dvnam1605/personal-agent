"""Speech-to-text: Vietnamese voice messages become the text of a normal request."""

from app.services.speech.transcriber import (
    SpeechTranscriber,
    Transcript,
    get_shared_transcriber,
)

__all__ = ["SpeechTranscriber", "Transcript", "get_shared_transcriber"]
