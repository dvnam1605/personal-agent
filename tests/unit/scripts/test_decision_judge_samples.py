"""Training-row builders for the decision judge: prompt parity with serving, splits, BM25, seed files."""

from __future__ import annotations

import importlib.util
import json
import random
import sys
from collections import Counter
from pathlib import Path

import pytest

from app.services.retrieval.search.decision.local import render_messages, render_state
from app.services.retrieval.search.decision.navigator import relevance_question, relevance_state

_DIR = Path(__file__).resolve().parents[3] / "scripts" / "training" / "decision_judge"
sys.path.insert(0, str(_DIR))


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"{name}_under_test", _DIR / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


samples = _load("samples")
build_seed = _load("build_seed")


def test_rows_use_the_serving_prompt_and_ask_hardest_negatives() -> None:
    cands = [
        samples.Candidate("gold", True),
        samples.Candidate("easy", False, hardness=9),
        samples.Candidate("hard", False, hardness=1),
        samples.Candidate("harder", False, hardness=0),
    ]
    rows = samples.relevance_rows(
        "q", cands, source="t", group_key="g", rng=random.Random(0), neg_per_pos=2
    )

    assert sorted(r["label"] for r in rows) == ["No", "No", "Yes"]
    user = rows[0]["messages"][1]["content"]
    assert "easy" in user
    order = json.loads(user.split("State:\n", 1)[1].split("\n\nQuestion:", 1)[0])["candidates"]
    asked = {
        int(r["messages"][1]["content"].split("candidate [", 1)[1].split("]", 1)[0]): r["label"]
        for r in rows
    }
    texts = {order[i].split("] ", 1)[1]: label for i, label in asked.items()}
    assert texts == {"gold": "Yes", "hard": "No", "harder": "No"}

    index = next(i for i, label in asked.items() if label == "Yes")
    expected, _ = render_messages(
        render_state(relevance_state("q", [o.split("] ", 1)[1] for o in order])),
        relevance_question(index),
    )
    yes_row = next(r for r in rows if r["label"] == "Yes")
    assert yes_row["messages"][:2] == expected
    assert yes_row["messages"][2] == {"role": "assistant", "content": "Yes"}


def test_group_without_positive_still_yields_no_rows() -> None:
    cands = [samples.Candidate(f"c{i}", False, hardness=i) for i in range(5)]
    rows = samples.relevance_rows(
        "q", cands, source="t", group_key="g", rng=random.Random(0), neg_per_pos=3
    )
    assert [r["label"] for r in rows] == ["No"] * 3


def test_split_is_stable_per_group() -> None:
    assert samples.split_for("doc-a") == samples.split_for("doc-a")
    splits = {samples.split_for(f"doc-{i}") for i in range(500)}
    assert splits == {"train", "val", "test"}


def test_bm25_ranks_term_overlap_and_honours_exclude() -> None:
    texts = ["hạn nộp thuế thu nhập cá nhân", "lịch nghỉ phép năm", "nộp hồ sơ bảo hiểm xã hội"] + [
        f"văn bản số {i}" for i in range(20)
    ]
    bm25 = samples.BM25(texts)
    assert bm25.top("hạn nộp thuế", 2)[0] == 0
    assert 0 not in bm25.top("hạn nộp thuế", 2, exclude={0})


def test_truncate_collapses_whitespace_but_keeps_lines() -> None:
    assert samples.truncate("a   b\n\n c ", 10) == "a b\nc"
    assert samples.truncate("x" * 20, 10).endswith("…")


def test_seed_scenario_yields_document_and_passage_rows() -> None:
    scenario = {
        "id": "t-1",
        "query": "hạn nộp?",
        "documents": [{"title": "A", "summary": "a"}, {"title": "B", "summary": "b"}],
        "relevant_documents": [0],
        "passages": [{"doc": 0, "text": "p0"}, {"doc": 1, "text": "p1"}, {"doc": 0, "text": "p2"}],
        "relevant_passages": [2],
    }
    rows = build_seed.scenario_rows(scenario, random.Random(0))
    by_source = {
        s: [r["label"] for r in rows if r["source"] == s] for s in ("seed:document", "seed:passage")
    }
    assert sorted(by_source["seed:document"]) == ["No", "Yes"]
    assert sorted(by_source["seed:passage"]) == ["No", "No", "Yes"]
    assert {r["group"] for r in rows} == {"seed:t-1"}


@pytest.mark.parametrize("path", sorted((_DIR / "seed").glob("*.json")), ids=lambda p: p.name)
def test_seed_files_are_consistent(path: Path) -> None:
    for s in json.loads(path.read_text(encoding="utf-8")):
        docs, passages = s["documents"], s["passages"]
        assert s["query"].strip()
        assert all(0 <= i < len(docs) for i in s["relevant_documents"])
        assert all(0 <= p["doc"] < len(docs) for p in passages)
        assert all(0 <= i < len(passages) for i in s["relevant_passages"])
        assert all(passages[i]["doc"] in s["relevant_documents"] for i in s["relevant_passages"])


export_kaggle = _load("export_kaggle")


def _rows(source: str, split: str, states: int, per_state: int) -> list[dict]:
    return [
        {
            "messages": [{}, {"content": f"State:\n{source}-{s}\n\nQuestion:\nq{i}"}, {}],
            "label": "Yes" if i == 0 else "No",
            "source": f"{source}:passage",
            "split": split,
        }
        for s in range(states)
        for i in range(per_state)
    ]


def test_mix_keeps_all_seed_train_and_whole_eval_states() -> None:
    sources = {
        "seed": _rows("seed", "train", 5, 4) + _rows("seed", "test", 3, 4),
        "zalo": _rows("zalo", "train", 50, 4) + _rows("zalo", "test", 10, 4),
        "viquad": _rows("viquad", "train", 50, 4) + _rows("viquad", "val", 10, 4),
    }
    out = export_kaggle.mix(
        sources,
        keep_all=["seed"],
        weights={"zalo": 0.5, "viquad": 0.5},
        train_rows=60,
        eval_rows=30,
        rng=random.Random(0),
    )

    train_sources = Counter(r["source"].split(":")[0] for r in out["train"])
    assert train_sources == {"seed": 20, "zalo": 20, "viquad": 20}
    test_states = Counter(export_kaggle.state_key(r) for r in out["test"])
    assert set(test_states.values()) == {4}
    assert all(r["split"] == "val" for r in out["val"])


build_seed_tree = _load("build_seed_tree")


def test_tree_scenario_yields_document_and_grouped_section_rows() -> None:
    doc = {
        "title": "Quy chế A",
        "doc_number": "1/QĐ",
        "doc_category": "administrative",
        "doc_date": None,
        "subject": "Về quy chế A",
        "sections": [{"heading_path": ["Điều 1"], "text": f"nội dung {i}"} for i in range(5)],
    }
    scenario = {
        "id": "t-1",
        "documents": [doc, {**doc, "title": "Quy chế B"}],
        "queries": [
            {"query": "q?", "gold_sections": [[0, 3]], "type": "fact"},
            {"query": "none?", "gold_sections": [], "type": "no_answer"},
        ],
    }
    rows = build_seed_tree.scenario_rows(scenario, random.Random(0), group_size=4)
    by_source = Counter((r["source"], r["label"]) for r in rows)
    assert by_source[("seedtree:document", "Yes")] == 1
    assert by_source[("seedtree:section", "Yes")] == 1
    assert by_source[("seedtree:section", "No")] > 0
    assert "Sections: Điều 1" in rows[0]["messages"][1]["content"]
    assert {r["group"] for r in rows} == {"seedtree:t-1"}


@pytest.mark.parametrize("path", sorted((_DIR / "seed_tree").glob("*.json")), ids=lambda p: p.name)
def test_tree_seed_files_are_consistent(path: Path) -> None:
    scenarios = json.loads(path.read_text(encoding="utf-8"))
    assert len({s["id"] for s in scenarios}) == len(scenarios)
    for s in scenarios:
        docs = s["documents"]
        assert all(d["sections"] and all(x["text"].strip() for x in d["sections"]) for d in docs)
        for q in s["queries"]:
            assert q["query"].strip()
            assert (q["type"] == "no_answer") == (not q["gold_sections"])
            assert all(
                0 <= d < len(docs) and 0 <= j < len(docs[d]["sections"])
                for d, j in q["gold_sections"]
            )
