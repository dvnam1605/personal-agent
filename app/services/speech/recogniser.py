"""Gipformer 1.5 (int8 Zipformer transducer) through sherpa-onnx, on the CPU."""

from __future__ import annotations

from pathlib import Path
from typing import Any, NamedTuple

import numpy as np

from app.services.speech.audio import SAMPLE_RATE

RECOGNISER_FILES = ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt")
# Length given to the last piece of a word: the model only reports when a piece starts.
PIECE_SECONDS = 0.08
WORD_START = "\u2581"


class Word(NamedTuple):
    """One recognised word and when it was said, in seconds from the start."""

    text: str
    start: float
    end: float


def load_recogniser(folder: Path) -> Any:
    """Load the recogniser; one instance may decode several segments at the same time."""
    import sherpa_onnx

    encoder, decoder, joiner, tokens = (str(folder / name) for name in RECOGNISER_FILES)
    return sherpa_onnx.OfflineRecognizer.from_transducer(
        encoder=encoder,
        decoder=decoder,
        joiner=joiner,
        tokens=tokens,
        num_threads=1,
        sample_rate=SAMPLE_RATE,
        feature_dim=80,
        decoding_method="greedy_search",
        provider="cpu",
    )


def recognise(recogniser: Any, segment: np.ndarray) -> Any:
    """Decode one segment; the result carries the text and the time of every piece."""
    stream = recogniser.create_stream()
    stream.accept_waveform(SAMPLE_RATE, segment)
    recogniser.decode_stream(stream)
    return stream.result


def timed_words(result: Any, offset: float) -> list[Word]:
    """Join a result's pieces into lower-case words with their times in the whole recording."""
    words: list[Word] = []
    for piece, at in zip(result.tokens, result.timestamps, strict=False):
        text = piece.replace(WORD_START, " ")
        end = offset + at + PIECE_SECONDS
        if text.startswith(" ") or not words:
            words.append(Word(text.strip().lower(), offset + at, end))
        else:
            last = words[-1]
            words[-1] = Word(last.text + text.lower(), last.start, end)
    return [word for word in words if word.text]
