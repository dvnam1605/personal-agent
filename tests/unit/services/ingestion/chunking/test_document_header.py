"""The document header names a chunk's document from its profile, deterministically."""

from __future__ import annotations

from datetime import date

from app.services.ingestion.chunking.document_header import (
    MAX_HEADER_CHARS,
    document_header,
    with_document_header,
)
from app.services.ingestion.profiling.categories import DocCategory
from app.services.ingestion.profiling.profiler import DocumentProfileDraft


def test_header_lists_the_profiled_identity() -> None:
    profile = DocumentProfileDraft(
        doc_subtype="Quyết định",
        doc_number="80/QĐ-ĐHBK",
        issuer="Trường Đại học Bách khoa",
        doc_date=date(2026, 4, 28),
        subject="ban hành quy chế công tác phí",
    )
    assert document_header(profile) == (
        "Văn bản: Quyết định số 80/QĐ-ĐHBK, của Trường Đại học Bách khoa, "
        "ngày 28/04/2026, về ban hành quy chế công tác phí"
    )


def test_missing_fields_are_left_out_and_an_empty_profile_adds_nothing() -> None:
    assert document_header(DocumentProfileDraft(doc_category=DocCategory.OTHER)) == ""
    assert document_header(None) == ""
    assert with_document_header("", "nội dung") == "nội dung"
    assert with_document_header("Văn bản: X", "nội dung") == "Văn bản: X\nnội dung"


def test_header_is_bounded() -> None:
    profile = DocumentProfileDraft(doc_subtype="Báo cáo", subject="x" * 1000)
    assert len(document_header(profile)) == MAX_HEADER_CHARS
