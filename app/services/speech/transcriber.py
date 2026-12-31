"""Vietnamese speech recognition with Gipformer 1.5 (int8 Zipformer transducer) on the CPU."""

from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from typing import Any

import structlog
from pydantic import BaseModel

from app.core.config import settings
from app.core.settings.paths import resolve_project_path
from app.core.settings.speech import SpeechSettings
from app.domain.errors import AppError, ValidationError
from app.services.speech.audio import SAMPLE_RATE, decode, split_at_quiet
from app.services.speech.punctuation import PUNCTUATION_FILES, PunctuationRestorer
from app.services.speech.recogniser import RECOGNISER_FILES, load_recogniser, recognise

logger = structlog.get_logger(__name__)

UNAVAILABLE = "Máy chủ chưa bật nhận dạng giọng nói."


class Transcript(BaseModel):
    """What was said, and how long the recording was."""

    text: str
    seconds: float


class SpeechTranscriber:
    """Decode, cut, recognise the segments in parallel, then restore punctuation.

    Models load on first use and stay in memory. One recording is processed at a time, so a
    burst of voice messages queues instead of competing with the rest of the assistant.
    """

    def __init__(self, config: SpeechSettings) -> None:
        self._config = config
        self._folder = resolve_project_path(config.model_dir)
        self._load_lock = threading.Lock()
        self._models: tuple[Any, PunctuationRestorer] | None = None
        self._turn = asyncio.Lock()

    @property
    def available(self) -> bool:
        """Whether the feature is on and every model file is in place."""
        return self._config.enabled and all(
            (self._folder / name).is_file() for name in (*RECOGNISER_FILES, *PUNCTUATION_FILES)
        )

    @property
    def max_bytes(self) -> int:
        return self._config.max_bytes

    async def warm_up(self) -> None:
        """Load the models ahead of the first recording, which would otherwise wait for them."""
        if self.available:
            await asyncio.to_thread(self._load)

    async def transcribe(self, data: bytes) -> Transcript:
        """Turn one recording into text. The audio is only held in memory."""
        if not self.available:
            raise AppError(UNAVAILABLE, code="SPEECH_UNAVAILABLE", status_code=503)
        if len(data) > self._config.max_bytes:
            raise ValidationError("Đoạn ghi âm quá lớn.")
        async with self._turn:
            return await asyncio.to_thread(self._transcribe, data)

    def _transcribe(self, data: bytes) -> Transcript:
        started = time.perf_counter()
        audio = decode(data, self._config.max_seconds)
        recogniser, punctuation = self._load()

        def hear(segment: Any) -> str:
            return str(recognise(recogniser, segment).text).strip()

        with ThreadPoolExecutor(self._config.workers) as pool:
            words = " ".join(filter(None, pool.map(hear, split_at_quiet(audio))))
        if not words:
            raise ValidationError("Không nghe rõ lời nào trong đoạn ghi âm.")
        seconds = audio.size / SAMPLE_RATE
        # The transcript itself is private and is never logged.
        logger.info(
            "speech.transcribed",
            audio_seconds=round(seconds, 1),
            took_seconds=round(time.perf_counter() - started, 2),
        )
        return Transcript(text=punctuation.restore(words), seconds=round(seconds, 1))

    def _load(self) -> tuple[Any, PunctuationRestorer]:
        with self._load_lock:
            if self._models is None:
                model, vocabulary = (self._folder / n for n in PUNCTUATION_FILES)
                self._models = (
                    load_recogniser(self._folder),
                    PunctuationRestorer(model, vocabulary),
                )
            return self._models


@lru_cache(maxsize=1)
def get_shared_transcriber() -> SpeechTranscriber:
    """Process-wide transcriber, so the web route and the Telegram bot share one model."""
    return SpeechTranscriber(settings.speech)
