"""Pack the navigation evaluation into a folder ready to upload as a private Kaggle dataset.

Merges the hand-written ``queries_*.json`` files and checks every gold id against
the tree, replaces full section texts by their opening (the judge reads
descriptions; the cross-encoder baseline reads ``rerank_text``), and copies the ``decision`` package with stub parent packages so the
notebook imports exactly the code the pipeline runs. ``baselines.json`` comes
from ``dense_baseline.py`` and is copied when present.

    uv run python scripts/training/decision_judge/pack_eval.py
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
EVAL_DIR = REPO_ROOT / "data" / "eval" / "decision_judge"
DECISION_PACKAGE = REPO_ROOT / "app" / "services" / "retrieval" / "search" / "decision"
RERANK_TEXT_CHARS = 2000  # about a 512-token cross-encoder window of Vietnamese text
STUB_PACKAGES = ("app", "app/services", "app/services/retrieval", "app/services/retrieval/search")


def merge_queries(eval_dir: Path, tree: dict[str, Any]) -> list[dict[str, Any]]:
    """All query files in one list; raises if a gold id is unknown or misplaced."""
    sections = {s["id"]: d["id"] for d in tree["documents"] for s in d["sections"]}
    documents = {d["id"] for d in tree["documents"]}
    merged: list[dict[str, Any]] = []
    for path in sorted(eval_dir.glob("queries_*.json")):
        merged += json.loads(path.read_text(encoding="utf-8"))
    ids = [q["id"] for q in merged]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate query ids")
    for q in merged:
        unknown = set(q["gold_documents"]) - documents
        misplaced = [s for s in q["gold_sections"] if sections.get(s) not in q["gold_documents"]]
        if unknown or misplaced:
            raise ValueError(f"{q['id']}: unknown documents {unknown}, misplaced {misplaced}")
    return merged


def _slim_section(section: dict[str, Any]) -> dict[str, Any]:
    """Description for the judge plus the opening text a cross-encoder baseline reads."""
    slim = {k: v for k, v in section.items() if k != "text"}
    slim["rerank_text"] = " ".join(section.get("text", "").split())[:RERANK_TEXT_CHARS]
    return slim


def pack(eval_dir: Path, out_dir: Path, dataset_id: str) -> int:
    tree = json.loads((eval_dir / "tree.json").read_text(encoding="utf-8"))
    queries = merge_queries(eval_dir, tree)
    out_dir.mkdir(parents=True, exist_ok=True)
    slim = {
        "documents": [
            {**d, "sections": [_slim_section(s) for s in d["sections"]]} for d in tree["documents"]
        ]
    }
    (out_dir / "tree.json").write_text(json.dumps(slim, ensure_ascii=False), encoding="utf-8")
    (out_dir / "queries.json").write_text(
        json.dumps(queries, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    if (eval_dir / "baselines.json").exists():
        shutil.copy(eval_dir / "baselines.json", out_dir / "baselines.json")
    for package in STUB_PACKAGES:
        (out_dir / package).mkdir(parents=True, exist_ok=True)
        (out_dir / package / "__init__.py").write_text("", encoding="utf-8")
    target = out_dir / "app/services/retrieval/search/decision"
    shutil.copytree(
        DECISION_PACKAGE, target, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__")
    )
    metadata = {
        "title": dataset_id.split("/")[-1],
        "id": dataset_id,
        "licenses": [{"name": "other"}],
    }
    (out_dir / "dataset-metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    return len(queries)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--eval-dir", type=Path, default=EVAL_DIR)
    parser.add_argument("--out-dir", type=Path, default=EVAL_DIR / "kaggle")
    parser.add_argument("--dataset-id", default="dvnamm/decision-judge-nav-eval")
    args = parser.parse_args()
    count = pack(args.eval_dir, args.out_dir, args.dataset_id)
    print(f"packed {count} queries into {args.out_dir}")


if __name__ == "__main__":
    main()
