"""Convert public Vietnamese retrieval/QA datasets into decision-judge training rows.

Sources (pinned Hub revisions, downloaded into the Hugging Face cache):

- ``zalo``: GreenNode/zalo-ai-legal-text-retrieval-vn (MIT). Legal articles
  ("Điều ...") grouped by law; each query gets its relevant articles, sibling
  articles of the same law (the hardest negatives) and BM25 neighbours from
  other laws.
- ``viquad``: taidng/UIT-ViQuAD2.0 (Wikipedia paragraphs, research use). The
  passage group is the gold paragraph, other paragraphs of the same article and
  BM25 neighbours; unanswerable questions become all-"No" groups. A
  document-level group asks which article titles lead to the answer.
- ``bkai``: hotamago/SoICT-Hackathon-2024-Legal-Document-Retrieval. Legal
  articles (first line = title) with questions labelled by gold article ids;
  each question gets its gold articles and BM25 neighbours (8000 questions by
  default).

ViQuAD ships as parquet, so run with pyarrow added on the fly:
    uv run --with pyarrow python scripts/training/decision_judge/build_public.py zalo viquad
    uv run --with pyarrow python scripts/training/decision_judge/build_public.py zalo --max-queries 500
    uv run --with pyarrow python scripts/training/decision_judge/build_public.py bkai --group-size 6 --max-chars 500
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from samples import BM25, Candidate, relevance_rows, write_jsonl  # noqa: E402

ZALO = ("GreenNode/zalo-ai-legal-text-retrieval-vn", "12d76d4d04b94ceada970fcfbe7fec20bfa97389")
VIQUAD = ("taidng/UIT-ViQuAD2.0", "406f09a45cc106a8f7b7fd0c25078883fe58cb1f")
BKAI = (
    "hotamago/SoICT-Hackathon-2024-Legal-Document-Retrieval",
    "b6bf51d956fd44907e1ff3365b0543f13c338b3c",
)
OUT_DIR = REPO_ROOT / "data" / "training" / "decision_judge"


@dataclass(frozen=True, slots=True)
class Shape:
    """How big one training state is: candidates per group and characters per candidate."""

    group_size: int = 8
    max_chars: int = 900


def _download(dataset: tuple[str, str], filename: str) -> Path:
    from huggingface_hub import hf_hub_download

    repo_id, revision = dataset
    return Path(hf_hub_download(repo_id, filename, repo_type="dataset", revision=revision))


def _jsonl(path: Path) -> Iterator[dict[str, Any]]:
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                yield json.loads(line)


def _fill_group(
    positives: list[int],
    hard: list[int],
    bm25_ranked: list[int],
    texts: list[str],
    relevant: set[int],
    group_size: int,
) -> list[Candidate]:
    """Positives first, then same-document siblings, then BM25 neighbours, up to ``group_size``."""
    chosen: list[int] = []
    for idx in [*positives, *hard, *bm25_ranked]:
        if idx not in chosen:
            chosen.append(idx)
        if len(chosen) == group_size:
            break
    return [Candidate(texts[i], i in relevant, hardness=rank) for rank, i in enumerate(chosen)]


def build_zalo(rng: random.Random, max_queries: int | None, shape: Shape) -> list[dict[str, Any]]:
    corpus = list(_jsonl(_download(ZALO, "corpus.jsonl")))
    queries = {q["_id"]: q["text"] for q in _jsonl(_download(ZALO, "queries.jsonl"))}
    gold: dict[str, set[str]] = defaultdict(set)
    for name in ("qrels/train.jsonl", "qrels/test.jsonl"):
        for qrel in _jsonl(_download(ZALO, name)):
            if qrel.get("score", 1) > 0:
                gold[qrel["query-id"]].add(qrel["corpus-id"])

    index_of = {doc["_id"]: i for i, doc in enumerate(corpus)}
    law_of = [doc["_id"].split("+")[0] for doc in corpus]
    articles_by_law: dict[str, list[int]] = defaultdict(list)
    for i, law in enumerate(law_of):
        articles_by_law[law].append(i)
    texts = [f"{law_of[i]} — {doc['title']}: {doc['text']}" for i, doc in enumerate(corpus)]
    bm25 = BM25(texts)

    query_ids = [q for q in gold if q in queries and all(c in index_of for c in gold[q])]
    rng.shuffle(query_ids)
    rows: list[dict[str, Any]] = []
    for qid in query_ids[:max_queries]:
        positives = [index_of[c] for c in sorted(gold[qid])][:2]
        relevant = {index_of[c] for c in gold[qid]}
        siblings = [
            i
            for law in {law_of[p] for p in positives}
            for i in articles_by_law[law]
            if i not in relevant
        ]
        rng.shuffle(siblings)
        neighbours = bm25.top(queries[qid], shape.group_size * 2, exclude=relevant)
        group = _fill_group(positives, siblings[:2], neighbours, texts, relevant, shape.group_size)
        rows += relevance_rows(
            queries[qid],
            group,
            source="zalo:passage",
            group_key=f"zalo:{law_of[positives[0]]}",
            rng=rng,
            max_chars=shape.max_chars,
        )
    return rows


def build_viquad(
    rng: random.Random, max_queries: int | None, shape: Shape, max_per_context: int = 2
) -> list[dict[str, Any]]:
    import pandas as pd

    frames = [
        pd.read_parquet(_download(VIQUAD, f"data/{split}-00000-of-00001.parquet"))
        for split in ("train", "validation")
    ]
    records = pd.concat(frames).to_dict("records")

    contexts: list[str] = []
    context_index: dict[str, int] = {}
    title_of: list[str] = []
    contexts_by_title: dict[str, list[int]] = defaultdict(list)
    for rec in records:
        if rec["context"] not in context_index:
            context_index[rec["context"]] = len(contexts)
            contexts.append(rec["context"])
            title_of.append(rec["title"])
            contexts_by_title[rec["title"]].append(len(contexts) - 1)
    texts = [f"{title_of[i]}: {c}" for i, c in enumerate(contexts)]
    passage_bm25 = BM25(texts)
    titles = sorted(contexts_by_title)
    title_texts = [f"{t}: {contexts[contexts_by_title[t][0]][:200]}" for t in titles]
    title_bm25 = BM25(title_texts)
    title_index = {t: i for i, t in enumerate(titles)}

    rng.shuffle(records)
    used: Counter[int] = Counter()
    rows: list[dict[str, Any]] = []
    for rec in records:
        if max_queries is not None and used.total() >= max_queries:
            break
        ctx = context_index[rec["context"]]
        if used[ctx] >= max_per_context:
            continue
        used[ctx] += 1
        question, title = rec["question"], rec["title"]
        answerable = not bool(rec["is_impossible"])
        relevant = {ctx} if answerable else set()
        siblings = [i for i in contexts_by_title[title] if i != ctx]
        rng.shuffle(siblings)
        neighbours = passage_bm25.top(question, shape.group_size * 2, exclude={ctx})
        group = _fill_group([ctx], siblings[:3], neighbours, texts, relevant, shape.group_size)
        key = f"viquad:{title}"
        rows += relevance_rows(
            question,
            group,
            source="viquad:passage",
            group_key=key,
            rng=rng,
            max_chars=shape.max_chars,
        )
        if answerable:
            gold_title = title_index[title]
            title_neighbours = title_bm25.top(question, shape.group_size * 2, exclude={gold_title})
            doc_group = _fill_group(
                [gold_title], [], title_neighbours, title_texts, {gold_title}, shape.group_size
            )
            rows += relevance_rows(
                question,
                doc_group,
                source="viquad:document",
                group_key=key,
                rng=rng,
                max_chars=shape.max_chars,
            )
    return rows


def parse_cids(value: str) -> list[str]:
    """Gold article ids from a train.csv cell: a stringified list, space- or comma-separated ("[31682 31677]")."""
    return re.findall(r"\d+", value)


def _csv_rows(path: Path) -> Iterator[dict[str, str]]:
    csv.field_size_limit(1 << 30)
    with path.open(encoding="utf-8", newline="") as fh:
        yield from csv.DictReader(fh)


def build_bkai(
    rng: random.Random,
    max_queries: int | None,
    shape: Shape,
    *,
    default_queries: int = 8000,
    index_size: int = 60_000,
    index_chars: int = 1500,
) -> list[dict[str, Any]]:
    """Flat article retrieval like ``zalo``: gold articles plus BM25 neighbours.

    The corpus holds ~260k articles. The pure-Python :class:`BM25` would need
    several GB and minutes to index all of them, so negatives are mined from a
    random ``index_size`` subset that always contains the gold articles of the
    sampled questions; each article is indexed on its first ``index_chars``
    characters (title line plus opening), which is all the judge sees anyway.
    """
    texts = {row["cid"]: row["text"] for row in _csv_rows(_download(BKAI, "corpus.csv"))}
    questions = [
        (row["question"], cids)
        for row in _csv_rows(_download(BKAI, "train.csv"))
        if (cids := parse_cids(row["cid"])) and all(c in texts for c in cids)
    ]
    rng.shuffle(questions)
    chosen = questions[: default_queries if max_queries is None else max_queries]

    gold_cids = {c for _, cids in chosen for c in cids}
    others = sorted(set(texts) - gold_cids)
    pool = sorted(gold_cids) + rng.sample(
        others, max(0, min(len(others), index_size - len(gold_cids)))
    )
    index_of = {cid: i for i, cid in enumerate(pool)}
    pool_texts = [texts[cid] for cid in pool]
    bm25 = BM25(text[:index_chars] for text in pool_texts)

    rows: list[dict[str, Any]] = []
    for question, cids in chosen:
        relevant = {index_of[c] for c in cids}
        positives = [index_of[c] for c in cids][:2]
        neighbours = bm25.top(question, shape.group_size * 2, exclude=relevant)
        group = _fill_group(positives, [], neighbours, pool_texts, relevant, shape.group_size)
        rows += relevance_rows(
            question,
            group,
            source="bkai:passage",
            group_key=f"bkai:{cids[0]}",
            rng=rng,
            max_chars=shape.max_chars,
        )
    return rows


BUILDERS = {"zalo": build_zalo, "viquad": build_viquad, "bkai": build_bkai}


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("sources", nargs="+", choices=sorted(BUILDERS))
    parser.add_argument("--max-queries", type=int, default=None, help="cap per source")
    parser.add_argument("--out-dir", type=Path, default=OUT_DIR)
    parser.add_argument("--random-seed", type=int, default=13)
    parser.add_argument("--group-size", type=int, default=8, help="candidates per state")
    parser.add_argument("--max-chars", type=int, default=900, help="characters per candidate")
    args = parser.parse_args()

    shape = Shape(group_size=args.group_size, max_chars=args.max_chars)
    for source in args.sources:
        rows = BUILDERS[source](random.Random(args.random_seed), args.max_queries, shape)
        out = args.out_dir / f"{source}.jsonl"
        count = write_jsonl(out, rows)
        stats = Counter((r["split"], r["label"]) for r in rows)
        print(f"{source}: rows={count} -> {out}")
        print(dict(sorted(stats.items())))


if __name__ == "__main__":
    main()
