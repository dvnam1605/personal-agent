"""Turn one long recording into a conversation: who said what, and when.

The steps run one after the other and each model is dropped before the next one loads, so
the peak stays near 1.2 GB instead of the sum of all models.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import structlog
from pydantic import BaseModel, Field

from app.domain.errors import ValidationError
from app.services.speech.audio import SAMPLE_RATE, decode, segment_bounds, write_playback
from app.services.speech.diarization import (
    DIARIZATION_FILES,
    DiarizationError,
    SpeakerActivity,
    assign_speakers,
)
from app.services.speech.punctuation import PUNCTUATION_FILES, SENTENCE_END, PunctuationRestorer
from app.services.speech.recogniser import (
    RECOGNISER_FILES,
    Word,
    load_recogniser,
    recognise,
    timed_words,
)
from app.services.speech.voices import VOICE_FILE, VoicePrints

logger = structlog.get_logger(__name__)

DIALOGUE_FILES = (*RECOGNISER_FILES, *PUNCTUATION_FILES, *DIARIZATION_FILES, VOICE_FILE)
# A long speech is shown in pieces that end with a sentence, so it can be played and edited.
PIECE_SECONDS = 30.0
LONGEST_PIECE_SECONDS = 60.0

Progress = Callable[[int, str], None]


class Turn(BaseModel):
    """One stretch of speech by one speaker (numbered from 0), in seconds from the start."""

    start: float
    end: float
    speaker: int = Field(ge=0)
    text: str


class Dialogue(BaseModel):
    """The conversation of one recording.

    ``separated`` is false when the speakers could not be told apart; everything then
    belongs to speaker 0 and the words are still there.
    """

    seconds: float
    turns: list[Turn]
    separated: bool = True


def transcribe_dialogue(
    source: Path,
    *,
    models: Path,
    playback: Path | None,
    speakers: int = 0,
    max_seconds: int,
    workers: int,
    progress: Progress,
) -> Dialogue:
    """Transcribe ``source`` by speaker and write a playable copy to ``playback`` if given.

    ``speakers`` is the number the user gave: 0 finds it, 1 skips the separation.
    """
    progress(2, "Đang đọc tệp âm thanh")
    audio = decode(source, max_seconds)
    if playback is not None:
        write_playback(audio, playback)
    words = _recognise(audio, models, workers, progress)
    if not words:
        raise ValidationError("Không nghe rõ lời nào trong bản ghi.")
    who, separated = [0] * len(words), True
    if speakers != 1:
        progress(45, "Đang tách người nói")
        try:
            who = _separate(audio, words, models, speakers, workers, progress)
        except (OSError, DiarizationError) as exc:
            separated = False
            logger.warning("speech.diarization_failed", error=str(exc))
    progress(95, "Đang thêm dấu câu")
    restorer = PunctuationRestorer(*(models / name for name in PUNCTUATION_FILES))
    turns = build_turns(words, who, restorer)
    return Dialogue(seconds=round(audio.size / SAMPLE_RATE, 1), turns=turns, separated=separated)


def _recognise(audio: np.ndarray, models: Path, workers: int, progress: Progress) -> list[Word]:
    """Recognise the segments in parallel and return every word with its time."""
    recogniser = load_recogniser(models)
    bounds = segment_bounds(audio)
    words: list[Word] = []
    with ThreadPoolExecutor(workers) as pool:
        results = pool.map(lambda b: recognise(recogniser, audio[b[0] : b[1]]), bounds)
        for done, ((start, _), result) in enumerate(zip(bounds, results, strict=True), 1):
            words += timed_words(result, start / SAMPLE_RATE)
            progress(5 + 40 * done // len(bounds), "Đang nhận dạng lời nói")
    return words


def _separate(
    audio: np.ndarray,
    words: list[Word],
    models: Path,
    speakers: int,
    workers: int,
    progress: Progress,
) -> list[int]:
    activity = SpeakerActivity(models)
    probabilities = activity.probabilities(
        audio, lambda share: progress(45 + int(30 * share), "Đang tách người nói")
    )
    progress(75, "Đang kiểm tra từng giọng nói")
    prints = VoicePrints(models / VOICE_FILE, audio, words, workers)
    return assign_speakers(words, probabilities, activity.seconds_per_frame, prints, speakers)


def build_turns(words: list[Word], who: list[int], restorer: PunctuationRestorer) -> list[Turn]:
    """Group the words by speaker, punctuate them, and cut long speeches at sentence ends."""
    groups: list[list[int]] = []
    for i, speaker in enumerate(who):
        if groups and who[groups[-1][0]] == speaker:
            groups[-1].append(i)
        else:
            groups.append([i])
    texts = restorer.restore_turns([" ".join(words[i].text for i in group) for group in groups])
    turns: list[Turn] = []
    for group, shown in zip(groups, texts, strict=True):
        first = 0
        for n, i in enumerate(group):
            length = words[i].end - words[group[first]].start
            finished = shown[n].endswith(SENTENCE_END) and length >= PIECE_SECONDS
            if n + 1 == len(group) or finished or length >= LONGEST_PIECE_SECONDS:
                turns.append(
                    Turn(
                        start=round(words[group[first]].start, 2),
                        end=round(words[i].end, 2),
                        speaker=who[i],
                        text=" ".join(shown[first : n + 1]),
                    )
                )
                first = n + 1
    return turns
