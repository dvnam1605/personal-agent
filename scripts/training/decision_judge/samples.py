"""Training rows for the decision judge, built with the exact inference prompt.

A row is one chat (system, user, assistant) whose assistant turn is the single
answer token ("Yes"/"No"). The state and question come from the navigator's
``relevance_state`` / ``relevance_question`` and are rendered by the local
judge's ``render_messages``, so training and serving can never drift apart.

Every source (public datasets, hand-written seed scenarios) reduces to the same
shape: a query plus a group of candidates, some relevant, the rest hard
negatives ranked by how confusable they are. Splits are assigned by a hash of
the group key (document or scenario), so one document never lands in two
splits. :class:`BM25` is a small in-memory scorer used to mine hard negatives.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.services.retrieval.search.decision.local import render_messages, render_state
from app.services.retrieval.search.decision.navigator import relevance_question, relevance_state

_TOKEN = re.compile(r"\w+", re.UNICODE)


@dataclass(frozen=True, slots=True)
class Candidate:
    """One candidate description; ``hardness`` orders negatives, lower is more confusable."""

    text: str
    relevant: bool
    hardness: int = 0


def tokenize(text: str) -> list[str]:
    return _TOKEN.findall(text.lower())


def truncate(text: str, max_chars: int) -> str:
    """Collapse whitespace inside each line, keep line breaks (multi-line descriptions)."""
    lines = (" ".join(line.split()) for line in text.splitlines())
    text = "\n".join(line for line in lines if line)
    return text if len(text) <= max_chars else text[: max_chars - 1].rstrip() + "…"


def split_for(group_key: str, *, val_pct: int = 5, test_pct: int = 5) -> str:
    bucket = (
        int(hashlib.sha1(group_key.encode("utf-8"), usedforsecurity=False).hexdigest(), 16) % 100
    )
    if bucket < test_pct:
        return "test"
    if bucket < test_pct + val_pct:
        return "val"
    return "train"


def relevance_rows(
    query: str,
    candidates: Sequence[Candidate],
    *,
    source: str,
    group_key: str,
    rng: random.Random,
    neg_per_pos: int = 3,
    max_chars: int = 900,
) -> list[dict[str, Any]]:
    """Shuffle the group into one shared state; ask about every positive and the hardest negatives.

    A group with no relevant candidate still yields ``neg_per_pos`` "No" rows —
    the judge must learn to say no when nothing answers.
    """
    order = list(candidates)
    rng.shuffle(order)
    state_text = render_state(relevance_state(query, [truncate(c.text, max_chars) for c in order]))
    positives = [i for i, c in enumerate(order) if c.relevant]
    negatives = sorted(
        (i for i, c in enumerate(order) if not c.relevant), key=lambda i: order[i].hardness
    )
    asked = positives + negatives[: neg_per_pos * max(1, len(positives))]
    split = split_for(group_key)
    rows: list[dict[str, Any]] = []
    for index in sorted(asked):
        label = "Yes" if order[index].relevant else "No"
        messages, _labels = render_messages(state_text, relevance_question(index))
        rows.append(
            {
                "messages": [*messages, {"role": "assistant", "content": label}],
                "label": label,
                "source": source,
                "group": group_key,
                "split": split,
            }
        )
    return rows


def grouped_rows(
    query: str,
    candidates: Sequence[Candidate],
    *,
    source: str,
    group_key: str,
    rng: random.Random,
    group_size: int = 8,
    max_negative_groups: int | None = None,
    neg_per_pos: int = 3,
    max_chars: int = 900,
) -> list[dict[str, Any]]:
    """Shuffle sections into navigator-sized groups and turn each kept group into one state.

    Every group holding a relevant section is kept. Groups without one are
    ranked by their most confusable member and only the first
    ``max_negative_groups`` survive (all of them when ``None``), so a 500-article
    law does not flood the data with easy all-"No" states.
    """
    order = list(candidates)
    rng.shuffle(order)
    groups = [order[start : start + group_size] for start in range(0, len(order), group_size)]
    positive = [g for g in groups if any(c.relevant for c in g)]
    negative = sorted(
        (g for g in groups if not any(c.relevant for c in g)),
        key=lambda g: min(c.hardness for c in g),
    )
    kept = positive + negative[:max_negative_groups]
    return [
        row
        for group in kept
        for row in relevance_rows(
            query,
            group,
            source=source,
            group_key=group_key,
            rng=rng,
            neg_per_pos=neg_per_pos,
            max_chars=max_chars,
        )
    ]


class BM25:
    """Okapi BM25 over an in-memory list of texts; enough to mine negatives from ~100k passages."""

    def __init__(self, texts: Iterable[str], *, k1: float = 1.5, b: float = 0.75) -> None:
        self._k1, self._b = k1, b
        self._postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
        self._lengths: list[int] = []
        for doc_id, text in enumerate(texts):
            counts = Counter(tokenize(text))
            self._lengths.append(sum(counts.values()))
            for term, tf in counts.items():
                self._postings[term].append((doc_id, tf))
        self._avg = (sum(self._lengths) / len(self._lengths)) if self._lengths else 0.0

    def top(self, query: str, n: int, *, exclude: set[int] | None = None) -> list[int]:
        total = len(self._lengths)
        scores: dict[int, float] = defaultdict(float)
        for term in set(tokenize(query)):
            postings = self._postings.get(term)
            # Terms in over a fifth of the corpus (Vietnamese function syllables) add
            # almost no score but dominate the cost of a pure-Python scan.
            if not postings or len(postings) > total * 0.2:
                continue
            idf = math.log(1 + (total - len(postings) + 0.5) / (len(postings) + 0.5))
            for doc_id, tf in postings:
                norm = self._k1 * (1 - self._b + self._b * self._lengths[doc_id] / self._avg)
                scores[doc_id] += idf * tf * (self._k1 + 1) / (tf + norm)
        skip = exclude or set()
        ranked = sorted((d for d in scores if d not in skip), key=scores.__getitem__, reverse=True)
        return ranked[:n]


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            count += 1
    return count
