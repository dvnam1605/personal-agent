"""Speech-to-text settings."""

from pydantic import BaseModel, Field


class SpeechSettings(BaseModel):
    """Turn a voice message into text on this machine; no audio leaves the server.

    The models are fetched once with ``scripts/fetch_speech_models.py``. While they are
    missing, or with ``enabled`` off, the feature reports itself unavailable instead of
    failing. ``max_seconds`` keeps a transcript inside the query length limit.
    """

    enabled: bool = Field(default=True, description="Accept voice messages")
    model_dir: str = Field(default="models/speech", description="Folder holding the models")
    max_seconds: int = Field(default=180, ge=5, le=600, description="Longest recording accepted")
    max_bytes: int = Field(default=20_000_000, ge=100_000, description="Largest upload accepted")
    workers: int = Field(default=4, ge=1, le=16, description="Segments recognised at once")


class RecordingSettings(BaseModel):
    """Recordings the user keeps: transcript by speaker, summary and Word reports.

    One recording is processed at a time in a separate process, so its memory (about
    1.2 GB at the peak) is returned as soon as it is done. The audio is deleted after
    ``audio_retention_days``; the transcript stays until the user deletes the recording.
    """

    enabled: bool = Field(default=True, description="Accept recordings")
    folder: str = Field(default="storage/recordings", description="Folder holding the audio")
    max_minutes: int = Field(default=60, ge=1, le=120, description="Longest recording accepted")
    max_bytes: int = Field(default=700_000_000, ge=1_000_000, description="Largest file accepted")
    workers: int = Field(default=4, ge=1, le=16, description="Threads used by one recording")
    timeout_minutes: int = Field(default=90, ge=1, description="Give up on a recording after this")
    audio_retention_days: int = Field(default=30, ge=1, description="Age at which audio is deleted")
