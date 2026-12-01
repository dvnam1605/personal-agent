"""Node descriptions shared by navigation, training data and evaluation."""

from __future__ import annotations

from app.services.retrieval.search.decision.describe import (
    document_description,
    section_description,
)


def test_document_description_lists_facts_subject_and_distinct_headings() -> None:
    text = document_description(
        "Quy chế văn thư",
        doc_number="56-QĐ/TNVN",
        doc_category="administrative",
        subject="Về việc ban hành quy chế văn thư",
        headings=["Điều 1. Phạm vi", "Điều 1. Phạm vi", " ", "Điều 2. Giải thích"],
    )
    assert text.splitlines() == [
        "Quy chế văn thư | 56-QĐ/TNVN | administrative",
        "Subject: Về việc ban hành quy chế văn thư",
        "Sections: Điều 1. Phạm vi; Điều 2. Giải thích",
    ]


def test_document_description_skips_subject_equal_to_title_and_clips() -> None:
    assert document_description("A", subject=" A ") == "A"
    long = document_description("T", headings=[f"h{i} " * 20 for i in range(8)], max_chars=50)
    assert len(long) == 50 and long.endswith("…")


def test_section_description_drops_repeated_heading_path() -> None:
    text = section_description(
        ["NHỮNG QUY ĐỊNH CHUNG", "Điều 2. Giải thích"],
        "NHỮNG QUY ĐỊNH CHUNG Điều 2. Giải thích Trong Quy chế này...",
        document_title="56-QĐ/TNVN",
    )
    assert text == "56-QĐ/TNVN — NHỮNG QUY ĐỊNH CHUNG > Điều 2. Giải thích: Trong Quy chế này..."
    assert section_description([], "x " * 400, max_chars=20).endswith("…")


def test_document_description_samples_headings_across_the_document() -> None:
    text = document_description("T", headings=[f"h{i}" for i in range(20)], max_headings=4)
    assert text.splitlines()[1] == "Sections: h0; h5; h10; h15"
