"""Restore Vietnamese punctuation and capitals in recognised text with CunCAPU.

The recogniser returns lower-case words without marks. The model labels each word with the
mark that follows it and its case; the words themselves are never changed. Input encoding
follows the model's ``docs/ONNX_CONTRACT.md``. CunCAPU is by Nguyễn Trung Nhẫn (Cún
Research), weights CC BY-SA 4.0, https://github.com/cun-research/CunCAPU
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from pathlib import Path

import numpy as np

PUNCTUATION_FILES = ("cun-capu.onnx", "vocab.json")
MARKS = ("", ",", ".", ":", "?", "!")
SENTENCE_END = (".", "?", "!")
# Long texts are read in overlapping windows; the overlap is dropped, so no word is
# labelled from the edge of a window where it lacks context.
WINDOW = 2048
OVERLAP = 128
MAX_CHARS = 16
TURN_BREAK = "\n"


class PunctuationRestorer:
    """Hold the ONNX session and vocabulary; ``restore`` is safe to call from any thread."""

    def __init__(self, model: Path, vocabulary: Path) -> None:
        import onnxruntime

        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = 1
        self._session = onnxruntime.InferenceSession(
            str(model), options, providers=["CPUExecutionProvider"]
        )
        vocab = json.loads(vocabulary.read_text(encoding="utf-8"))
        self._words: dict[str, int] = vocab["syll"]
        self._chars: dict[str, int] = vocab["chars"]
        self._buckets: int = vocab["hash_buckets"]

    def restore(self, text: str) -> str:
        """Return ``text`` with marks and capitals; it always ends as a sentence."""
        return " ".join(self.restore_turns([text])[0])

    def restore_turns(self, turns: list[str]) -> list[list[str]]:
        """Restore consecutive turns of one conversation, each as its list of words.

        The model reads the whole conversation with a line break between turns, so a sentence
        cut by a change of speaker keeps its context. Every turn starts with a capital and
        ends as a sentence, and keeps exactly as many words as it had.
        """
        lines = [unicodedata.normalize("NFC", turn).lower().split() for turn in turns]
        tokens: list[str] = []
        for line in filter(None, lines):
            tokens += [TURN_BREAK, *line] if tokens else line
        labels = iter(self._labels(tokens))
        restored: list[list[str]] = []
        first = True
        for line in lines:
            if line and not first:
                next(labels)  # the line break between two turns
            first = first and not line
            restored.append(_rebuild(line, [next(labels) for _ in line]))
        return restored

    def _labels(self, words: list[str]) -> list[tuple[int, int]]:
        """The (mark, case) label of every word."""
        labels: list[tuple[int, int]] = []
        start = 0
        while len(labels) < len(words):
            window = words[start : start + WINDOW]
            marks, cases = self._session.run(["punct_logits", "case_logits"], self._encode(window))
            last = start + WINDOW >= len(words)
            low, high = len(labels) - start, len(window) if last else len(window) - OVERLAP
            labels += zip(
                np.asarray(marks)[0, low:high].argmax(1).tolist(),
                np.asarray(cases)[0, low:high].argmax(1).tolist(),
                strict=True,
            )
            start += WINDOW - 2 * OVERLAP
        return labels

    def _encode(self, words: list[str]) -> dict[str, np.ndarray]:
        size = len(words)
        ids = np.zeros((1, size), np.int64)
        chars = np.zeros((1, size, MAX_CHARS), np.int64)
        char_mask = np.zeros((1, size, MAX_CHARS), np.float32)
        features = np.zeros((1, size, 4), np.float32)
        for i, word in enumerate(words):
            ids[0, i] = self._words.get(word) or self._hashed(word)
            for j, char in enumerate(word[:MAX_CHARS]):
                chars[0, i, j], char_mask[0, i, j] = self._chars.get(char, 0), 1
            features[0, i, :2] = any(c.isdigit() for c in word), not word.isalnum()
        return {
            "syll_ids": ids,
            "char_ids": chars,
            "char_mask": char_mask,
            "feats": features,
            "mask": np.ones((1, size, 1), np.float32),
        }

    def _hashed(self, word: str) -> int:
        digest = hashlib.blake2b(word.encode("utf-8"), digest_size=8).digest()
        return len(self._words) + 1 + int.from_bytes(digest, "little") % self._buckets


def _rebuild(words: list[str], labels: list[tuple[int, int]]) -> list[str]:
    """Apply the labels of one turn; sentences start with a capital and the turn ends one."""
    out, sentence_start = [], True
    for word, (mark, case) in zip(words, labels, strict=True):
        shown = _apply_case(word, case)
        if sentence_start:
            shown = shown[:1].upper() + shown[1:]
        out.append(shown + MARKS[mark])
        sentence_start = MARKS[mark] in SENTENCE_END
    if out and not out[-1].endswith(SENTENCE_END):
        out[-1] = out[-1].rstrip(",:") + "."
    return out


def _apply_case(word: str, label: int) -> str:
    """Apply a case label: lower, capital, upper, capital after the first or all but the last."""
    if label == 1:
        return word[:1].upper() + word[1:]
    if label == 2:
        return word.upper()
    if label == 3:
        return word[:1] + word[1:2].upper() + word[2:]
    if label == 4:
        return word[:-1].upper() + word[-1:]
    return word
