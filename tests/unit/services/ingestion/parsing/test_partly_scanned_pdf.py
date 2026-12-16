"""A PDF whose text layer covers only part of its pages is sent to OCR, not indexed short."""

from __future__ import annotations

import pytest

pymupdf = pytest.importorskip("pymupdf")

from app.core.config import ParsingSettings  # noqa: E402
from app.domain.models.ingestion.documents import SourceDocument  # noqa: E402
from app.domain.models.ingestion.parsed_document import ParseStatus  # noqa: E402
from app.services.ingestion.parsing.base import parse_source  # noqa: E402

SETTINGS = ParsingSettings(pdf_engine="pymupdf")
LINES = [
    "Article 1. The working rules of the agency are issued with this decision.",
    "Article 2. This decision takes effect on the date of signing and replaces older rules.",
    "Article 3. Heads of the units are responsible for carrying out this decision.",
]


def _pdf(text_pages: int, scanned_pages: int, blank_pages: int = 0) -> bytes:
    doc = pymupdf.open()
    font = pymupdf.Font("helv")
    for number in range(text_pages):
        page = doc.new_page()
        writer = pymupdf.TextWriter(page.rect)
        for index, line in enumerate(LINES):
            writer.append((72, 100 + index * 20), f"{line} ({number})", font=font, fontsize=10)
        writer.write_text(page)
    for _ in range(scanned_pages):
        page = doc.new_page()
        pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 400, 500), False)
        pixmap.clear_with(180)
        page.insert_image(pymupdf.Rect(50, 50, 450, 550), pixmap=pixmap)
    for _ in range(blank_pages):
        doc.new_page()
    return doc.tobytes()


def _source() -> SourceDocument:
    return SourceDocument(source_id="scan-mix", source_type="upload", filename="mixed.pdf")


async def test_scanned_annex_pages_need_ocr() -> None:
    result = await parse_source(
        _source(), _pdf(4, scanned_pages=2, blank_pages=1), settings=SETTINGS
    )
    assert result.status is ParseStatus.NEEDS_OCR
    assert result.quality is not None and result.quality.empty_page_count == 3
    assert "partly scanned" in (result.failure_reason or "")
    assert "3 of 7 pages" in (result.failure_reason or "")


async def test_one_blank_page_in_a_typed_pdf_still_parses() -> None:
    result = await parse_source(
        _source(), _pdf(6, scanned_pages=0, blank_pages=1), settings=SETTINGS
    )
    assert result.status is ParseStatus.PARSED
    assert result.quality is not None and result.quality.empty_page_count == 1
