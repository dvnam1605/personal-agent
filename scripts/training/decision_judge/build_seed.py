"""Turn the hand-written seed scenarios (``seed/*.json``) into decision-judge training rows.

Each scenario carries a query, 4–6 documents and 5–7 passages with confusable
negatives. It yields two groups: a document-level group (title + summary, the
navigator's first level) and a passage-level group. Every candidate is asked
about, and each scenario is reshuffled ``--shuffles`` times so the answer is
not tied to a position in the list.

Run:
    uv run python scripts/training/decision_judge/build_seed.py
    uv run python scripts/training/decision_judge/build_seed.py --out data/training/decision_judge/seed.jsonl
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from samples import Candidate, relevance_rows, write_jsonl  # noqa: E402

SEED_DIR = Path(__file__).resolve().parent / "seed"
DEFAULT_OUT = REPO_ROOT / "data" / "training" / "decision_judge" / "seed.jsonl"


def scenario_rows(
    scenario: dict[str, Any], rng: random.Random, max_chars: int = 900
) -> list[dict[str, Any]]:
    """Document-level and passage-level rows for one scenario, every candidate asked."""
    query = scenario["query"]
    key = f"seed:{scenario['id']}"
    docs = scenario["documents"]
    relevant_docs = set(scenario["relevant_documents"])
    doc_candidates = [
        Candidate(f"{d['title']} — {d['summary']}", i in relevant_docs) for i, d in enumerate(docs)
    ]
    relevant_passages = set(scenario["relevant_passages"])
    passage_candidates = [
        Candidate(f"{docs[p['doc']]['title']}: {p['text']}", i in relevant_passages)
        for i, p in enumerate(scenario["passages"])
    ]
    common = {"group_key": key, "rng": rng, "neg_per_pos": 10, "max_chars": max_chars}
    return [
        *relevance_rows(query, doc_candidates, source="seed:document", **common),
        *relevance_rows(query, passage_candidates, source="seed:passage", **common),
    ]


def load_scenarios(seed_dir: Path) -> Iterator[dict[str, Any]]:
    for path in sorted(seed_dir.glob("*.json")):
        yield from json.loads(path.read_text(encoding="utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--seed-dir", type=Path, default=SEED_DIR)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--shuffles", type=int, default=3, help="orderings per scenario")
    parser.add_argument("--random-seed", type=int, default=13)
    parser.add_argument("--max-chars", type=int, default=900, help="characters per candidate")
    args = parser.parse_args()

    rng = random.Random(args.random_seed)
    scenarios = list(load_scenarios(args.seed_dir))
    rows = [
        row
        for s in scenarios
        for _ in range(args.shuffles)
        for row in scenario_rows(s, rng, args.max_chars)
    ]
    count = write_jsonl(args.out, rows)
    stats = Counter((r["split"], r["label"]) for r in rows)
    print(f"scenarios={len(scenarios)} rows={count} -> {args.out}")
    print(dict(sorted(stats.items())))


if __name__ == "__main__":
    main()
