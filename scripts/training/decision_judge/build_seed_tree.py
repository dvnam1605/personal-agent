"""Turn the hand-written hierarchical scenarios (``seed_tree/*.json``) into training rows.

A scenario is a small corpus (documents with heading paths and section texts)
plus several queries with gold sections. Nodes are described with the
pipeline's own ``document_description`` / ``section_description``, so the rows
show the judge exactly what navigation will show it. Each query yields:

- a document-level state over every document of the scenario;
- section-level states over the sections of the gold documents and of one
  confusable document, split into groups of ``--group-size`` like the
  navigator does. No-answer queries still get both levels, all "No".

Run:
    uv run python scripts/training/decision_judge/build_seed_tree.py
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

from app.services.retrieval.search.decision.describe import (  # noqa: E402
    document_description,
    section_description,
)

SEED_DIR = Path(__file__).resolve().parent / "seed_tree"
DEFAULT_OUT = REPO_ROOT / "data" / "training" / "decision_judge" / "seed_tree.jsonl"
MAX_CHARS = 1200  # descriptions are already bounded by describe.py; this only guards outliers


def describe_document(doc: dict[str, Any]) -> str:
    return document_description(
        doc["title"],
        doc_number=doc.get("doc_number"),
        doc_category=doc.get("doc_category"),
        doc_date=doc.get("doc_date"),
        subject=doc.get("subject"),
        headings=[s["heading_path"][-1] for s in doc["sections"] if s["heading_path"]],
    )


def query_rows(
    scenario: dict[str, Any], query: dict[str, Any], rng: random.Random, group_size: int
) -> list[dict[str, Any]]:
    docs = scenario["documents"]
    key = f"seedtree:{scenario['id']}"
    gold = {tuple(pair) for pair in query["gold_sections"]}
    gold_docs = {d for d, _ in gold}
    common = {"group_key": key, "rng": rng, "neg_per_pos": 10, "max_chars": MAX_CHARS}

    doc_candidates = [Candidate(describe_document(d), i in gold_docs) for i, d in enumerate(docs)]
    rows = relevance_rows(query["query"], doc_candidates, source="seedtree:document", **common)

    others = [i for i in range(len(docs)) if i not in gold_docs]
    opened = sorted(gold_docs | set(rng.sample(others, min(1, len(others)))))
    sections = [
        Candidate(
            section_description(s["heading_path"], s["text"], document_title=docs[d]["title"]),
            (d, j) in gold,
        )
        for d in opened
        for j, s in enumerate(docs[d]["sections"])
    ]
    rng.shuffle(sections)
    for start in range(0, len(sections), group_size):
        rows += relevance_rows(
            query["query"],
            sections[start : start + group_size],
            source="seedtree:section",
            **common,
        )
    return rows


def scenario_rows(
    scenario: dict[str, Any], rng: random.Random, group_size: int = 8
) -> list[dict[str, Any]]:
    return [row for q in scenario["queries"] for row in query_rows(scenario, q, rng, group_size)]


def load_scenarios(seed_dir: Path) -> Iterator[dict[str, Any]]:
    for path in sorted(seed_dir.glob("*.json")):
        yield from json.loads(path.read_text(encoding="utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--seed-dir", type=Path, default=SEED_DIR)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--shuffles", type=int, default=2, help="orderings per scenario")
    parser.add_argument("--group-size", type=int, default=8)
    parser.add_argument("--random-seed", type=int, default=13)
    args = parser.parse_args()

    rng = random.Random(args.random_seed)
    scenarios = list(load_scenarios(args.seed_dir))
    rows = [
        row
        for s in scenarios
        for _ in range(args.shuffles)
        for row in scenario_rows(s, rng, args.group_size)
    ]
    count = write_jsonl(args.out, rows)
    stats = Counter((r["source"], r["split"], r["label"]) for r in rows)
    print(f"scenarios={len(scenarios)} rows={count} -> {args.out}")
    print(dict(sorted(stats.items())))


if __name__ == "__main__":
    main()
