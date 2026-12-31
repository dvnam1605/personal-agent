"""Who speaks when: NVIDIA Nemotron-3-Diarization (GGUF Q8, up to 8 voices) on the CPU.

The model runs in NVIDIA's NeMo-Speech.cpp, called through its C interface; the library is
only published for Linux, which is what the backend image runs. It finds the number of
speakers by itself and returns, for every 10 ms frame, how likely each one is talking.
"""

from __future__ import annotations

import ctypes
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from app.services.speech.audio import SAMPLE_RATE
from app.services.speech.recogniser import Word
from app.services.speech.voices import VoicePrints, best_path

MODEL_FILE = "nemotron-diarization.q8_0.gguf"
LIBRARY_FILE = "nemo-speech/libnemo_speech_asr_c.so.3"
PRESET = b"v3-offline"
CPU = -1
KEEP_DEFAULT = -1
BLOCK_FRAMES = 750  # 60 s of audio at a time: faster than the default 27 s, same result
# The library keeps the probabilities of the last 20 minutes only, so they are read each minute.
PUSH_SAMPLES = 60 * SAMPLE_RATE

SWITCH_PENALTY = 0.3  # evidence needed to change speaker between two words
WORD_MARGIN = 0.1  # seconds added on both sides of a word
STRAY_SECONDS = 0.3
MAX_SPEAKERS = 12
# Short answers that really are another person talking, unlike other stray single words.
ANSWERS = frozenset("dạ vâng ừ ừm ờ à ạ có không rồi đúng được ok".split())

DIARIZATION_FILES = (MODEL_FILE, LIBRARY_FILE)


class DiarizationError(RuntimeError):
    """The native library refused a call."""


class _Config(ctypes.Structure):
    """``nemo_speech_diar_config`` of the C interface."""

    _fields_ = [
        ("size", ctypes.c_size_t),
        ("model_path", ctypes.c_char_p),
        ("gpu", ctypes.c_int32),
        ("preset", ctypes.c_char_p),
        ("chunk", ctypes.c_int32),
        ("right", ctypes.c_int32),
        ("left", ctypes.c_int32),
        ("fifo", ctypes.c_int32),
        ("cache", ctypes.c_int32),
        ("update", ctypes.c_int32),
    ]


def _bind(path: Path) -> Any:
    """Load the library and declare the functions used here."""
    library = ctypes.CDLL(str(path))
    handle, pointer = ctypes.c_void_p, ctypes.POINTER
    floats = pointer(ctypes.c_float)
    signatures: dict[str, tuple[Any, list[Any]]] = {
        "asr_last_error": (ctypes.c_char_p, []),
        "diar_create": (ctypes.c_int, [pointer(_Config), pointer(handle)]),
        "diar_num_speakers": (ctypes.c_int32, [handle]),
        "diar_seconds_per_frame": (ctypes.c_double, [handle]),
        "diar_stream_open": (ctypes.c_int, [handle, pointer(handle)]),
        "diar_stream_push_f32": (ctypes.c_int, [handle, floats, ctypes.c_size_t, ctypes.c_int32]),
        "diar_stream_finish": (ctypes.c_int, [handle]),
        "diar_stream_close": (None, [handle]),
        "diar_frame_count": (ctypes.c_int64, [handle]),
        "diar_frame_probs_start": (ctypes.c_int64, [handle]),
        "diar_frame_probs": (ctypes.c_int, [handle, floats, ctypes.c_size_t]),
    }
    for name, (result, arguments) in signatures.items():
        function = getattr(library, f"nemo_speech_{name}")
        function.restype, function.argtypes = result, arguments
    return library


class SpeakerActivity:
    """The diarization model; ``probabilities`` runs it over one recording."""

    def __init__(self, folder: Path) -> None:
        self._library = _bind(folder / LIBRARY_FILE)
        config = _Config(
            ctypes.sizeof(_Config),
            str(folder / MODEL_FILE).encode(),
            CPU,
            PRESET,
            BLOCK_FRAMES,
            0,
            KEEP_DEFAULT,
        )
        self._model = ctypes.c_void_p()
        self._check(
            self._library.nemo_speech_diar_create(ctypes.byref(config), ctypes.byref(self._model))
        )
        self._speakers = int(self._library.nemo_speech_diar_num_speakers(self._model))
        self.seconds_per_frame = float(
            self._library.nemo_speech_diar_seconds_per_frame(self._model)
        )

    def _check(self, code: int) -> None:
        if code:
            detail = self._library.nemo_speech_asr_last_error() or b"unknown error"
            raise DiarizationError(detail.decode("utf-8", "replace"))

    def probabilities(
        self, audio: np.ndarray, on_share: Callable[[float], None] = lambda _share: None
    ) -> np.ndarray:
        """Frames × speakers: how likely each speaker is talking.

        ``on_share`` hears the share of the audio done, about once per minute of audio.
        """
        library, stream = self._library, ctypes.c_void_p()
        parts: list[np.ndarray] = []
        self._check(library.nemo_speech_diar_stream_open(self._model, ctypes.byref(stream)))
        try:
            for start in range(0, audio.size, PUSH_SAMPLES):
                piece = np.ascontiguousarray(audio[start : start + PUSH_SAMPLES], np.float32)
                self._check(
                    library.nemo_speech_diar_stream_push_f32(
                        stream, _floats(piece), piece.size, SAMPLE_RATE
                    )
                )
                self._collect(stream, parts)
                on_share(min(1.0, (start + PUSH_SAMPLES) / audio.size))
            self._check(library.nemo_speech_diar_stream_finish(stream))
            self._collect(stream, parts)
        finally:
            library.nemo_speech_diar_stream_close(stream)
        return np.concatenate(parts) if parts else np.zeros((0, self._speakers), np.float32)

    def _collect(self, stream: ctypes.c_void_p, parts: list[np.ndarray]) -> None:
        """Append the frames finished since the last call."""
        done = sum(len(part) for part in parts)
        total = int(self._library.nemo_speech_diar_frame_count(stream))
        first = int(self._library.nemo_speech_diar_frame_probs_start(stream))
        if total <= done:
            return
        if first > done:
            raise DiarizationError("frames were dropped before they were read")
        buffer = np.empty((total - first, self._speakers), np.float32)
        self._check(
            self._library.nemo_speech_diar_frame_probs(stream, _floats(buffer), buffer.size)
        )
        parts.append(buffer[done - first :].copy())


def _floats(array: np.ndarray) -> Any:
    return array.ctypes.data_as(ctypes.POINTER(ctypes.c_float))


def assign_speakers(
    words: list[Word],
    probabilities: np.ndarray,
    seconds_per_frame: float,
    prints: VoicePrints,
    wanted: int = 0,
) -> list[int]:
    """The speaker of every word, numbered in order of first appearance.

    ``wanted`` is the number of speakers the user gave, 0 to find it. The model sometimes
    merges two similar voices, so each speaker's voice is checked and split when it holds
    two; with a given number, the closest voices are merged or split until it is reached
    (fewer come back when no further voice can be told apart).
    """
    if not words or not len(probabilities):
        return [0] * len(words)
    who = _most_likely(words, probabilities, seconds_per_frame)
    who = _split_merged(who, prints, wanted)
    if wanted:
        who = _join_closest(who, prints, wanted)
    who = _absorb_strays(words, who)
    order: dict[int, int] = {}
    return [order.setdefault(int(speaker), len(order)) for speaker in who]


def _most_likely(words: list[Word], probabilities: np.ndarray, step: float) -> np.ndarray:
    """Viterbi over the words, so the speaker only changes when the evidence is clear."""
    count = len(probabilities)
    total = np.vstack(
        [np.zeros(probabilities.shape[1]), np.cumsum(probabilities, axis=0, dtype=np.float64)]
    )
    first = np.clip([int((w.start - WORD_MARGIN) / step) for w in words], 0, count - 1)
    last = np.clip([int((w.end + WORD_MARGIN) / step) + 1 for w in words], first + 1, count)
    fit = (total[last] - total[first]) / (last - first)[:, None]
    return best_path(fit, np.full(len(words) - 1, SWITCH_PENALTY))


def _split_merged(who: np.ndarray, prints: VoicePrints, wanted: int) -> np.ndarray:
    """Split a speaker who holds two voices, most different first, until none is left."""
    who = who.copy()
    checked: dict[int, Any] = {}
    while True:
        speakers = np.unique(who)
        if speakers.size >= (wanted or MAX_SPEAKERS):
            return who
        for speaker in speakers:
            if speaker not in checked:
                checked[speaker] = prints.two_voices(np.flatnonzero(who == speaker))
        speaker = max(speakers, key=lambda s: checked[s].apart)
        found = checked.pop(speaker)
        if not found.divided or (not wanted and not found.clear):
            return who
        side = found.sides()
        if np.unique(side).size < 2:
            checked[speaker] = found.undivided()
            continue
        who[np.flatnonzero(who == speaker)[side == 1]] = who.max() + 1


def _join_closest(who: np.ndarray, prints: VoicePrints, wanted: int) -> np.ndarray:
    """Give the speaker who says least to the most similar voice until ``wanted`` are left."""
    who = who.copy()
    while (speakers := np.unique(who)).size > wanted:
        spoken = {s: prints.seconds(np.flatnonzero(who == s)) for s in speakers}
        least = min(speakers, key=lambda s: spoken[s])
        voice = prints.average(np.flatnonzero(who == least))
        rest = [s for s in speakers if s != least]
        closest = max(rest, key=lambda s: float(voice @ prints.average(np.flatnonzero(who == s))))
        who[who == least] = closest
    return who


def _absorb_strays(words: list[Word], who: np.ndarray) -> np.ndarray:
    """A single short word inside another person's sentence is noise, unless it is an answer."""
    who = who.copy()
    for i in range(1, len(who) - 1):
        word = words[i]
        stray = who[i] != who[i - 1] == who[i + 1] and word.end - word.start < STRAY_SECONDS
        if stray and word.text not in ANSWERS:
            who[i] = who[i - 1]
    return who
