"""Mix the built sources into one train/val/test set small enough for a Kaggle session.

Inputs are the ``*.jsonl`` files written by ``build_seed.py`` / ``build_public.py``
(already split by document). Train keeps every row of the hand-written sources
(``--keep-all``) and fills the rest of ``--train-rows`` from the public sources
by ``--weights``. Val and
test are sampled by whole states (every question asked about one candidate
list stays together), so group metrics such as Hit@1 can be computed on them.

Run:
    uv run python scripts/training/decision_judge/build_seed.py --max-chars 500
    uv run --with pyarrow python scripts/training/decision_judge/build_public.py zalo viquad \\
        --group-size 6 --max-chars 500
    uv run python scripts/training/decision_judge/export_kaggle.py --train-rows 22000

Round 2 (hierarchical seed + more public sources):
    uv run python scripts/training/decision_judge/export_kaggle.py --train-rows 28000         --keep-all seed,seed_tree --weights zalo=0.15,viquad=0.2,bkai=0.25,vilegal=0.2,qasper=0.2         --out-dir data/training/decision_judge/kaggle_r2
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter, defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(HERE))

from samples import write_jsonl  # noqa: E402

DATA_DIR = REPO_ROOT / "data" / "training" / "decision_judge"


def state_key(row: dict[str, Any]) -> str:
    """Rows asking about the same candidate list share everything before the question."""
    return row["messages"][1]["content"].split("\n\nQuestion:", 1)[0]


def load(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def sample_states(
    rows: list[dict[str, Any]], max_rows: int, rng: random.Random
) -> list[dict[str, Any]]:
    """Whole states, in random order, until ``max_rows`` would be exceeded."""
    by_state: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_state[state_key(row)].append(row)
    states = list(by_state.values())
    rng.shuffle(states)
    picked: list[dict[str, Any]] = []
    for state_rows in states:
        if len(picked) + len(state_rows) > max_rows:
            continue
        picked += state_rows
    return picked


def mix(
    sources: dict[str, list[dict[str, Any]]],
    *,
    keep_all: Sequence[str],
    weights: dict[str, float],
    train_rows: int,
    eval_rows: int,
    rng: random.Random,
) -> dict[str, list[dict[str, Any]]]:
    """Train = every ``keep_all`` row + weighted public rows; val/test = state-sampled per source."""
    by_split: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for name, rows in sources.items():
        for row in rows:
            by_split[row["split"]][name].append(row)

    train = [row for name in keep_all for row in by_split["train"].get(name, [])]
    budget = max(0, train_rows - len(train))
    total_weight = sum(weights.get(n, 0.0) for n in sources if n not in keep_all) or 1.0
    for name in sources:
        if name in keep_all:
            continue
        pool = by_split["train"].get(name, [])
        take = min(len(pool), round(budget * weights.get(name, 0.0) / total_weight))
        train += rng.sample(pool, take)
    rng.shuffle(train)

    out = {"train": train}
    for split in ("val", "test"):
        per_source = max(1, eval_rows // max(1, len(sources)))
        rows: list[dict[str, Any]] = []
        for name in sources:
            rows += sample_states(by_split[split].get(name, []), per_source, rng)
        out[split] = rows
    return out


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR)
    parser.add_argument("--out-dir", type=Path, default=DATA_DIR / "kaggle")
    parser.add_argument("--train-rows", type=int, default=22000)
    parser.add_argument("--eval-rows", type=int, default=2400, help="val and test size each")
    parser.add_argument("--weights", default="zalo=0.5,viquad=0.5", help="public source mix")
    parser.add_argument("--keep-all", default="seed", help="sources kept whole in train")
    parser.add_argument("--random-seed", type=int, default=13)
    args = parser.parse_args()

    weights = {k: float(v) for k, v in (item.split("=") for item in args.weights.split(","))}
    keep_all = [n for n in args.keep_all.split(",") if n]
    names = [*keep_all, *weights]
    sources = {name: load(args.data_dir / f"{name}.jsonl") for name in names}
    splits = mix(
        sources,
        keep_all=keep_all,
        weights=weights,
        train_rows=args.train_rows,
        eval_rows=args.eval_rows,
        rng=random.Random(args.random_seed),
    )
    manifest: dict[str, Any] = {"args": {k: str(v) for k, v in vars(args).items()}, "splits": {}}
    for split, rows in splits.items():
        write_jsonl(args.out_dir / f"{split}.jsonl", rows)
        counts = Counter((r["source"].split(":")[0], r["label"]) for r in rows)
        manifest["splits"][split] = {
            "rows": len(rows),
            "by_source_label": {f"{s}/{lab}": n for (s, lab), n in sorted(counts.items())},
        }
        print(split, len(rows), dict(sorted(counts.items())))
    (args.out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
