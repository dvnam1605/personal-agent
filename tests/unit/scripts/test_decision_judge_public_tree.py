"""Parsing for the public decision-judge sources: ViLegal law texts, Qasper evidence, BKAI ids."""

from __future__ import annotations

import importlib.util
import random
import sys
import tarfile
from pathlib import Path

_DIR = Path(__file__).resolve().parents[3] / "scripts" / "training" / "decision_judge"
sys.path.insert(0, str(_DIR))


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"{name}_under_test", _DIR / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


tree_parsing = _load("tree_parsing")
samples = _load("samples")
build_public = _load("build_public")

PASSAGE = """QUỐC HỘI --------
Luật số: 02/2011/QH13
LUẬT
KHIẾU NẠI
Căn cứ Hiến pháp;

Chương 1. NHỮNG QUY ĐỊNH CHUNG

Chương 2. GIẢI QUYẾT KHIẾU NẠI
MỤC 1. THẨM QUYỀN

Điều 1. Phạm vi điều chỉnh
Luật này quy định về khiếu nại. Và hơn nữa.
Chương: 1

Ðiều 2. Thẩm quyền của Chủ tịch
Chủ tịch giải quyết khiếu nại.
Chương: 2
Mục: 1

MỤC 2. TRÌNH TỰ
Điều 3. Thụ lý
Thụ lý trong 10 ngày.
Chương: 2
Mục: 2
"""


def test_vilegal_passage_splits_into_preamble_and_articles_with_headings() -> None:
    sections = tree_parsing.parse_vilegal_sections(PASSAGE)

    assert [s.heading_path for s in sections] == [
        ("Phần mở đầu",),
        ("Chương 1. NHỮNG QUY ĐỊNH CHUNG", "Điều 1. Phạm vi điều chỉnh"),
        ("Chương 2. GIẢI QUYẾT KHIẾU NẠI", "MỤC 1. THẨM QUYỀN", "Điều 2. Thẩm quyền của Chủ tịch"),
        ("Chương 2. GIẢI QUYẾT KHIẾU NẠI", "MỤC 2. TRÌNH TỰ", "Điều 3. Thụ lý"),
    ]
    assert "Luật số" in sections[0].text
    assert sections[2].text == "Chủ tịch giải quyết khiếu nại."
    assert all("Chương:" not in s.text for s in sections)
    assert [tree_parsing.article_number(s) for s in sections] == [None, "1", "2", "3"]


def test_vilegal_wrapped_headings_are_rejoined() -> None:
    passage = (
        "THÔNG TƯ\n\nQuy định về\n\nbáo cáo\nSố:\n\n57/2015/TT-BYT\n"
        "Điều 1. Phạm vi điều chỉnh và đối tượng áp\n\n  dụng\n1. Thông tư này quy định. Thêm.\n"
        "Chương II\n\nTIÊU CHUẨN\nĐiều 2. Tiêu chuẩn\nNội dung.\n"
    )
    sections = tree_parsing.parse_vilegal_sections(passage)

    assert [s.heading_path for s in sections[1:]] == [
        ("Điều 1. Phạm vi điều chỉnh và đối tượng áp dụng",),
        ("Chương II TIÊU CHUẨN", "Điều 2. Tiêu chuẩn"),
    ]
    assert sections[2].text == "Nội dung."
    assert tree_parsing.vilegal_title(passage, "x") == "THÔNG TƯ Quy định về báo cáo"
    assert tree_parsing.vilegal_doc_number(passage) == "57/2015/TT-BYT"
    assert tree_parsing.vilegal_subject(sections) == "Thông tư này quy định."


def test_vilegal_document_profile_and_gold_article() -> None:
    meta = {"Số hiệu:": "02/2011/QH13", "Loại văn bản:": "Luật", "document": "luật khiếu nại 2011"}
    doc = tree_parsing.vilegal_document(
        "context_1.json", {"passage": PASSAGE, "name": "Luat-khieu-nai-2011-132446"}, meta
    )

    assert doc.title == "LUẬT KHIẾU NẠI"
    assert doc.doc_number == "02/2011/QH13"
    assert doc.subject == "Luật này quy định về khiếu nại."
    assert doc.description().startswith("LUẬT KHIẾU NẠI | 02/2011/QH13 | Luật")
    assert tree_parsing.vilegal_title("không có tiêu đề", "Luat-dat-dai-2013-215836") == (
        "Luat dat dai 2013"
    )
    assert tree_parsing.vilegal_gold_article({"điều": "26"}, "") == "26"
    answer = "Căn cứ Điều 5 Luật khác và Điều 10 Luật Khiếu nại 2011 quy định"
    assert tree_parsing.vilegal_gold_article(meta, answer) == "10"
    assert tree_parsing.vilegal_gold_article(meta, "Theo Điều 7 Nghị định 1/2020") is None


def _paper() -> dict:
    return {
        "title": "A Paper",
        "abstract": "We study things. More text.",
        "full_text": [
            {"section_name": "Introduction", "paragraphs": ["Intro para."]},
            {"section_name": "Empty", "paragraphs": []},
            {"section_name": "Method ::: Model", "paragraphs": ["Model  para.", "Other."]},
            {"section_name": None, "paragraphs": ["Loose para."]},
        ],
    }


def test_qasper_gold_sections_follow_evidence_and_skip_floats() -> None:
    paper = _paper()
    doc = tree_parsing.qasper_document("p1", paper)
    qa = {
        "answers": [
            {"answer": {"unanswerable": False, "evidence": ["Model para.", "FLOAT SELECTED: T1"]}},
            {"answer": {"unanswerable": True, "evidence": ["Intro para."]}},
        ]
    }

    assert [s.heading_path for s in doc.sections] == [
        ("Introduction",),
        ("Method", "Model"),
        ("Untitled",),
    ]
    assert doc.subject == "We study things."
    assert tree_parsing.qasper_gold_sections(paper, qa) == frozenset({1})
    only_float = {"answers": [{"answer": {"evidence": ["FLOAT SELECTED: Table 2"]}}]}
    assert tree_parsing.qasper_gold_sections(paper, only_float) == frozenset()


def test_safe_member_rejects_escaping_names() -> None:
    def member(name: str) -> tarfile.TarInfo:
        info = tarfile.TarInfo(name)
        info.type = tarfile.REGTYPE
        return info

    assert tree_parsing.safe_member(member("qasper-train-v0.3.json"))
    assert not tree_parsing.safe_member(member("/etc/passwd"))
    assert not tree_parsing.safe_member(member("../escape.json"))


def test_bkai_cids_parse_space_and_comma_lists() -> None:
    assert build_public.parse_cids("[62492]") == ["62492"]
    assert build_public.parse_cids("[31682 31677]") == ["31682", "31677"]
    assert build_public.parse_cids("[1, 2]") == ["1", "2"]


def test_grouped_rows_keep_gold_groups_and_cap_negative_ones() -> None:
    cands = [samples.Candidate(f"s{i}", i == 0, hardness=i) for i in range(20)]
    rows = samples.grouped_rows(
        "q",
        cands,
        source="t",
        group_key="g",
        rng=random.Random(0),
        group_size=4,
        max_negative_groups=1,
        neg_per_pos=1,
    )

    assert sum(r["label"] == "Yes" for r in rows) == 1
    assert len({r["messages"][1]["content"].split("Question:")[0] for r in rows}) == 2
