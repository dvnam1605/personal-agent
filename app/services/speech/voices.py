"""Tell voices apart with ERes2NetV2 speaker embeddings, on the CPU.

The diarization model sometimes gives two people with similar voices the same speaker. This
module listens to one speaker's words again and says whether they hold one voice or two.
"""

from __future__ import annotations

from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np

from app.services.speech.audio import SAMPLE_RATE
from app.services.speech.recogniser import Word

VOICE_FILE = "eres2netv2.onnx"
BLOCK_SECONDS = 5.0  # longest block heard at once; longer blocks give steadier embeddings
BLOCK_PAUSE = 0.5
CLEAR_SECONDS = 1.5  # shorter blocks are too short to recognise a voice
SAMPLE_BLOCKS = 20  # blocks heard per speaker, to bound the time on long recordings
LEAST_SECONDS = 4.0  # each of two voices must speak at least this long
# Similarity inside the two groups minus between them. On real files one person measured
# 0.02–0.11 and two merged people 0.18–0.30.
TWO_VOICES = 0.14
CHANGE_PENALTY = 0.1
UNKNOWN = -1.0

Span = tuple[float, float]


@dataclass(frozen=True)
class VoiceSplit:
    """How different the two best groups of a speaker's blocks are, and what tells them apart."""

    apart: float
    prints: VoicePrints | None = None
    at: np.ndarray | None = None
    centres: np.ndarray | None = None

    @property
    def divided(self) -> bool:
        return self.centres is not None

    @property
    def clear(self) -> bool:
        return self.apart >= TWO_VOICES

    def undivided(self) -> VoiceSplit:
        return replace(self, apart=UNKNOWN, centres=None)

    def sides(self) -> np.ndarray:
        """0 or 1 for every word: which of the two voices says it."""
        assert self.prints is not None and self.at is not None and self.centres is not None
        return self.prints.assign(self.at, self.centres)


class VoicePrints:
    """The voice of any stretch of one recording, computed once and kept."""

    def __init__(self, model: Path, audio: np.ndarray, words: list[Word], workers: int) -> None:
        import sherpa_onnx

        self._extractor: Any = sherpa_onnx.SpeakerEmbeddingExtractor(
            sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                model=str(model), num_threads=1, provider="cpu"
            )
        )
        self._audio, self._words, self._workers = audio, words, workers
        self._known: dict[Span, np.ndarray] = {}

    def seconds(self, at: np.ndarray) -> float:
        """How long the words at these positions last."""
        return sum(self._words[i].end - self._words[i].start for i in at)

    def average(self, at: np.ndarray) -> np.ndarray:
        """One embedding for the voice that says these words, from its longest blocks."""
        spans = sorted(self._spans(self._blocks(at)), key=lambda s: s[0] - s[1])[:SAMPLE_BLOCKS]
        lengths = np.array([b - a for a, b in spans])
        return _unit((self._voices(spans) * lengths[:, None]).sum(axis=0))

    def two_voices(self, at: np.ndarray) -> VoiceSplit:
        """The best division of these words into two voices, and how far apart they are."""
        spans = self._spans(self._blocks(at))
        length = np.array([b - a for a, b in spans])
        clear = np.flatnonzero(length >= CLEAR_SECONDS)
        if clear.size < 4 or length[clear].sum() < 2 * LEAST_SECONDS:
            return VoiceSplit(UNKNOWN)
        if clear.size > SAMPLE_BLOCKS:
            clear = clear[np.linspace(0, clear.size - 1, SAMPLE_BLOCKS).round().astype(int)]
        voices = self._voices([spans[i] for i in clear])
        apart, side = _best_division(voices, length[clear])
        if side is None:
            return VoiceSplit(UNKNOWN)
        return VoiceSplit(apart, self, at, _centres(voices, length[clear], side))

    def assign(self, at: np.ndarray, centres: np.ndarray) -> np.ndarray:
        """Give every word to the nearer of two voices, block by block.

        Blocks too short to recognise follow the nearest clear block in time.
        """
        blocks = self._blocks(at)
        spans = self._spans(blocks)
        length = np.array([b - a for a, b in spans])
        clear = np.flatnonzero(length >= CLEAR_SECONDS)
        fit = self._voices([spans[i] for i in clear]) @ centres.T
        fit = fit * np.minimum(length[clear], 2.0)[:, None]
        pauses = [spans[b][0] - spans[a][1] for a, b in zip(clear, clear[1:], strict=False)]
        penalties = np.array([CHANGE_PENALTY * (1.0 if p < 0.15 else 0.5) for p in pauses])
        side = np.zeros(len(spans), dtype=int)
        side[clear] = best_path(fit, penalties)
        for i in np.flatnonzero(length < CLEAR_SECONDS):
            start, end = spans[i]
            side[i] = side[min(clear, key=lambda j: max(spans[j][0] - end, start - spans[j][1]))]
        return np.concatenate([[s] * len(block) for block, s in zip(blocks, side, strict=True)])

    def _blocks(self, at: Sequence[int] | np.ndarray) -> list[list[int]]:
        """Group neighbouring words into blocks of at most ``BLOCK_SECONDS``."""
        words, blocks = self._words, []
        for i in at:
            block = blocks[-1] if blocks else None
            if (
                block is not None
                and block[-1] == i - 1
                and words[i].start - words[i - 1].end < BLOCK_PAUSE
                and words[i].end - words[block[0]].start < BLOCK_SECONDS
            ):
                block.append(int(i))
            else:
                blocks.append([int(i)])
        return blocks

    def _spans(self, blocks: list[list[int]]) -> list[Span]:
        return [(self._words[b[0]].start, self._words[b[-1]].end) for b in blocks]

    def _voices(self, spans: list[Span]) -> np.ndarray:
        missing = [span for span in spans if span not in self._known]
        if missing:
            with ThreadPoolExecutor(self._workers) as pool:
                self._known.update(zip(missing, pool.map(self._embed, missing), strict=True))
        return np.stack([self._known[span] for span in spans])

    def _embed(self, span: Span) -> np.ndarray:
        clip = self._audio[int(span[0] * SAMPLE_RATE) : int(span[1] * SAMPLE_RATE) + 1]
        # Very short clips are repeated: the model needs about half a second.
        if clip.size < SAMPLE_RATE // 2:
            clip = np.resize(clip, SAMPLE_RATE // 2)
        stream = self._extractor.create_stream()
        stream.accept_waveform(SAMPLE_RATE, clip)
        stream.input_finished()
        return _unit(np.asarray(self._extractor.compute(stream), dtype=np.float32))


def best_path(fit: np.ndarray, penalties: np.ndarray) -> np.ndarray:
    """The best sequence of columns of ``fit``, paying ``penalties[i]`` to change after row i."""
    best, back = fit[0].astype(np.float64), []
    for row, penalty in zip(fit[1:], penalties, strict=True):
        switch = best.max() - penalty
        back.append(np.where(best >= switch, np.arange(best.size), best.argmax()))
        best = np.maximum(best, switch) + row
    path = [int(best.argmax())]
    for step in reversed(back):
        path.append(int(step[path[-1]]))
    return np.array(path[::-1])


def _unit(vectors: np.ndarray) -> np.ndarray:
    return vectors / (np.linalg.norm(vectors, axis=-1, keepdims=True) + 1e-9)


def _centres(voices: np.ndarray, length: np.ndarray, side: np.ndarray) -> np.ndarray:
    weighted = voices * length[:, None]
    return _unit(np.stack([weighted[side == s].sum(axis=0) for s in (0, 1)]))


def _best_division(voices: np.ndarray, length: np.ndarray) -> tuple[float, np.ndarray | None]:
    """Try three linkages, refine each like k-means and keep the one that separates best."""
    from scipy.cluster.hierarchy import fcluster, linkage

    similar = voices @ voices.T
    other = ~np.eye(len(voices), dtype=bool)
    best: tuple[float, np.ndarray | None] = (UNKNOWN, None)
    for method, metric in (("average", "cosine"), ("complete", "cosine"), ("ward", "euclidean")):
        side = fcluster(linkage(voices, method, metric=metric), 2, "maxclust") - 1
        for _ in range(5):
            if np.unique(side).size < 2:
                break
            nearer = (voices @ _centres(voices, length, side).T).argmax(axis=1)
            if (nearer == side).all():
                break
            side = nearer
        spoken = np.bincount(side, weights=length, minlength=2)
        if spoken.min() < LEAST_SECONDS or np.bincount(side, minlength=2).min() < 2:
            continue
        same = side[:, None] == side[None]
        apart = float(similar[same & other].mean() - similar[~same].mean())
        if apart > best[0]:
            best = apart, side
    return best
