"""Convert public hierarchical QA datasets into document- and section-level judge rows.

Each question yields the same two levels the navigator walks, like
``build_seed_tree.py``:

- a document-level state: the gold document plus ``--documents - 1``
  confusable documents ranked by BM25 against the question;
- section-level states: the sections of the gold document and of the most
  confusable document, shuffled into groups of ``--group-size``. Every group
  with a gold section is kept; of the all-"No" groups only the
  ``--max-negative-groups`` most confusable are, so long laws do not flood the
  data with easy states.

Sources:

- ``vilegal``: DatNguyenAIML/ViLegalExperts (pinned revision). Questions from
  every ``QA_single_context`` split; at this revision only ~4% of the referenced
  ``contexts/`` files exist, so only questions whose law text is published are
  used. The gold section is the article ("Điều") named by the record or cited by
  its answer; questions whose article cannot be found in the text are skipped.
- ``qasper``: allenai Qasper v0.3 (CC-BY-4.0), train and dev papers from the
  official tarball. Gold sections hold an evidence paragraph; unanswerable and
  figure/table-only questions are skipped.

Run:
    uv run python scripts/training/decision_judge/build_public_tree.py vilegal qasper
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import tarfile
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from samples import BM25, Candidate, grouped_rows, relevance_rows, write_jsonl  # noqa: E402
from tree_parsing import (  # noqa: E402
    TreeDocument,
    TreeQuery,
    article_number,
    qasper_document,
    qasper_gold_sections,
    safe_member,
    vilegal_document,
    vilegal_gold_article,
)

VILEGAL = ("DatNguyenAIML/ViLegalExperts", "0bb255d8016b3bb8829d5b4b55e8719fd847e034")
VILEGAL_QA = tuple(
    f"QA_single_context/{name}.json"
    for name in ("train_3k_data", "train_data", "dev_data", "test_data")
)
QASPER_URL = "https://qasper-dataset.s3.us-west-2.amazonaws.com/qasper-train-dev-v0.3.tgz"
OUT_DIR = REPO_ROOT / "data" / "training" / "decision_judge"
MAX_CHARS = 1200  # descriptions are already bounded by describe.py; this only guards outliers


@dataclass(frozen=True, slots=True)
class TreeShape:
    """State sizes and caps shared by every hierarchical source."""

    group_size: int = 8
    documents: int = 8
    max_negative_groups: int = 2
    max_per_document: int = 8
    neg_per_pos: int = 3


class Corpus:
    """Documents with a BM25 over their index texts and lazily built per-document section scorers."""

    def __init__(self, documents: Sequence[TreeDocument], index_texts: Sequence[str]) -> None:
        self.documents = list(documents)
        self.position = {d.key: i for i, d in enumerate(self.documents)}
        self.descriptions = [d.description() for d in self.documents]
        self._titles = [d.title.lower() for d in self.documents]
        self._bm25 = BM25(index_texts)
        self._sections: dict[str, tuple[list[str], BM25]] = {}

    def confusable(self, question: str, doc_key: str, n: int) -> list[int]:
        """Top-``n`` other documents for the question, skipping copies of the gold title."""
        title = self._titles[self.position[doc_key]]
        same = {i for i, t in enumerate(self._titles) if t == title}
        return self._bm25.top(question, n, exclude=same)

    def section_candidates(
        self, question: str, doc_key: str, gold: frozenset[int]
    ) -> list[Candidate]:
        """Section descriptions of one document, hardness = BM25 rank within that document."""
        if doc_key not in self._sections:
            texts = self.documents[self.position[doc_key]].section_texts()
            self._sections[doc_key] = (texts, BM25(texts))
        texts, bm25 = self._sections[doc_key]
        rank = {idx: r for r, idx in enumerate(bm25.top(question, len(texts)))}
        return [
            Candidate(text, i in gold, hardness=rank.get(i, len(texts)))
            for i, text in enumerate(texts)
        ]


def tree_rows(
    query: TreeQuery, corpus: Corpus, *, source: str, rng: random.Random, shape: TreeShape
) -> list[dict[str, Any]]:
    gold_doc = corpus.position[query.doc_key]
    key = f"{source}:{query.doc_key}"
    others = corpus.confusable(query.question, query.doc_key, shape.documents - 1)
    documents = [Candidate(corpus.descriptions[gold_doc], True)] + [
        Candidate(corpus.descriptions[i], False, hardness=rank) for rank, i in enumerate(others)
    ]
    rows = relevance_rows(
        query.question,
        documents,
        source=f"{source}:document",
        group_key=key,
        rng=rng,
        neg_per_pos=shape.neg_per_pos,
        max_chars=MAX_CHARS,
    )
    sections = corpus.section_candidates(query.question, query.doc_key, query.gold)
    if others:
        other_key = corpus.documents[others[0]].key
        sections += corpus.section_candidates(query.question, other_key, frozenset())
    rows += grouped_rows(
        query.question,
        sections,
        source=f"{source}:section",
        group_key=key,
        rng=rng,
        group_size=shape.group_size,
        max_negative_groups=shape.max_negative_groups,
        neg_per_pos=shape.neg_per_pos,
        max_chars=MAX_CHARS,
    )
    return rows


def sample_queries(
    queries: Sequence[TreeQuery],
    rng: random.Random,
    max_queries: int | None,
    max_per_document: int,
) -> list[TreeQuery]:
    """Shuffle, then keep at most ``max_per_document`` questions per document and ``max_queries`` overall."""
    order = list(queries)
    rng.shuffle(order)
    used: Counter[str] = Counter()
    kept: list[TreeQuery] = []
    for query in order:
        if max_queries is not None and len(kept) >= max_queries:
            break
        if used[query.doc_key] < max_per_document:
            used[query.doc_key] += 1
            kept.append(query)
    return kept


def _vilegal_records(files: set[str]) -> tuple[list[tuple[str, str, dict[str, Any], str]], Counter]:
    """(question, context file, metadata, article) for every question whose law text is published."""
    from huggingface_hub import hf_hub_download

    repo_id, revision = VILEGAL
    seen: set[tuple[str, str]] = set()
    records: list[tuple[str, str, dict[str, Any], str]] = []
    skipped: Counter[str] = Counter()
    for name in VILEGAL_QA:
        path = hf_hub_download(repo_id, name, repo_type="dataset", revision=revision)
        with open(path, encoding="utf-8") as fh:
            data: dict[str, Any] = json.load(fh)
        for record in data.values():
            for meta in (record.get("contexts") or {}).values():
                context = str(meta.get("content") or "")
                if (record["question"], context) in seen:
                    continue
                seen.add((record["question"], context))
                if f"contexts/{context}" not in files:
                    skipped["context file not published"] += 1
                    continue
                article = vilegal_gold_article(meta, str(record.get("answer") or ""))
                if article is None:
                    skipped["no article named"] += 1
                    continue
                records.append((record["question"], context, dict(meta), article))
        del data
    return records, skipped


def build_vilegal(
    rng: random.Random, max_queries: int | None, shape: TreeShape
) -> list[dict[str, Any]]:
    from huggingface_hub import list_repo_files, snapshot_download

    repo_id, revision = VILEGAL
    files = set(list_repo_files(repo_id, repo_type="dataset", revision=revision))
    records, skipped = _vilegal_records(files)
    needed = sorted({f"contexts/{context}" for _, context, _, _ in records})
    root = Path(
        snapshot_download(
            repo_id, repo_type="dataset", revision=revision, allow_patterns=needed, max_workers=8
        )
    )
    meta_of = {context: meta for _, context, meta, _ in records}
    documents: dict[str, TreeDocument] = {}
    for context, meta in meta_of.items():
        path = root / "contexts" / context
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            skipped["context file unreadable"] += 1
            continue
        document = vilegal_document(context, payload, meta)
        if any(article_number(s) for s in document.sections):
            documents[context] = document
        else:
            skipped["document without articles"] += 1

    queries: list[TreeQuery] = []
    for question, context, _, article in records:
        document = documents.get(context)
        if document is None:
            skipped["question on unusable document"] += 1
            continue
        gold = next(
            (i for i, s in enumerate(document.sections) if article_number(s) == article), None
        )
        if gold is None:
            skipped["article not found in text"] += 1
            continue
        queries.append(TreeQuery(question, context, frozenset({gold})))
    print(f"vilegal: documents={len(documents)} questions={len(queries)} skipped={dict(skipped)}")

    corpus = Corpus(list(documents.values()), [d.description() for d in documents.values()])
    chosen = sample_queries(queries, rng, max_queries, shape.max_per_document)
    return [
        row for q in chosen for row in tree_rows(q, corpus, source="vilegal", rng=rng, shape=shape)
    ]


def _qasper_tarball(raw_dir: Path) -> Path:
    import httpx

    target = raw_dir / "qasper-train-dev-v0.3.tgz"
    if target.exists():
        return target
    raw_dir.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".part")
    with httpx.stream("GET", QASPER_URL, timeout=120, follow_redirects=True) as response:
        response.raise_for_status()
        with partial.open("wb") as fh:
            for chunk in response.iter_bytes():
                fh.write(chunk)
    partial.replace(target)
    return target


def load_qasper(raw_dir: Path) -> dict[str, dict[str, Any]]:
    """Train and dev papers read straight from the tarball; unsafe member names are refused."""
    papers: dict[str, dict[str, Any]] = {}
    with tarfile.open(_qasper_tarball(raw_dir), "r:gz") as tar:
        for member in tar.getmembers():
            if not member.name.endswith(".json"):
                continue
            if not safe_member(member):
                raise ValueError(f"unsafe tar member: {member.name!r}")
            handle = tar.extractfile(member)
            if handle is not None:
                papers.update(json.load(handle))
    return papers


def build_qasper(
    rng: random.Random, max_queries: int | None, shape: TreeShape
) -> list[dict[str, Any]]:
    papers = load_qasper(OUT_DIR / "raw")
    documents: list[TreeDocument] = []
    index_texts: list[str] = []
    queries: list[TreeQuery] = []
    skipped: Counter[str] = Counter()
    for paper_id, paper in papers.items():
        document = qasper_document(paper_id, paper)
        if not document.sections:
            skipped["paper without text"] += 1
            continue
        documents.append(document)
        index_texts.append(f"{document.title}\n{paper.get('abstract') or ''}")
        for qa in paper.get("qas") or []:
            gold = qasper_gold_sections(paper, qa)
            if gold:
                queries.append(TreeQuery(qa["question"], paper_id, gold))
            else:
                skipped["no text evidence (unanswerable or figure/table only)"] += 1
    print(f"qasper: documents={len(documents)} questions={len(queries)} skipped={dict(skipped)}")

    corpus = Corpus(documents, index_texts)
    chosen = sample_queries(queries, rng, max_queries, shape.max_per_document)
    return [
        row for q in chosen for row in tree_rows(q, corpus, source="qasper", rng=rng, shape=shape)
    ]


BUILDERS: dict[str, Callable[[random.Random, int | None, TreeShape], list[dict[str, Any]]]] = {
    "vilegal": build_vilegal,
    "qasper": build_qasper,
}


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("sources", nargs="+", choices=sorted(BUILDERS))
    parser.add_argument("--max-queries", type=int, default=None, help="cap per source")
    parser.add_argument("--out-dir", type=Path, default=OUT_DIR)
    parser.add_argument("--random-seed", type=int, default=13)
    parser.add_argument("--group-size", type=int, default=8, help="sections per state")
    parser.add_argument("--documents", type=int, default=8, help="documents per state")
    parser.add_argument("--max-negative-groups", type=int, default=2)
    parser.add_argument("--max-per-document", type=int, default=8, help="questions per document")
    args = parser.parse_args()

    shape = TreeShape(
        group_size=args.group_size,
        documents=args.documents,
        max_negative_groups=args.max_negative_groups,
        max_per_document=args.max_per_document,
    )
    for source in args.sources:
        rows = BUILDERS[source](random.Random(args.random_seed), args.max_queries, shape)
        out = args.out_dir / f"{source}.jsonl"
        count = write_jsonl(out, rows)
        stats = Counter((r["source"], r["split"], r["label"]) for r in rows)
        print(f"{source}: rows={count} -> {out}")
        print(dict(sorted(stats.items())))


if __name__ == "__main__":
    main()
