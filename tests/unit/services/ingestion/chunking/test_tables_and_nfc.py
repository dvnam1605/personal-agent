"""Oversized tables keep their header in parents and children; text and headings are NFC."""

from __future__ import annotations

import unicodedata

from app.core.config import ChunkingSettings
from app.domain.models.ingestion.chunks import ChunkLevel
from app.services.ingestion.chunking.tables import table_row_groups
from app.services.ingestion.chunking.tokens import normalize_text
from tests.unit.services.ingestion.chunking.chunking_testkit import (
    chunk,
    document,
    heading,
    paragraph,
    table,
)

HEADER = "| STT | Họ và tên | Đơn vị |"


def _nfd(text: str) -> str:
    return unicodedata.normalize("NFD", text)


def _big_table(rows: int) -> str:
    body = [f"| {i} | Nguyễn Văn Người Số {i} | Ban Kế hoạch - Tài chính |" for i in range(rows)]
    return "\n".join([HEADER, "| --- | --- | --- |", *body])


def test_table_larger_than_a_parent_repeats_its_header_everywhere() -> None:
    settings = ChunkingSettings(
        child_target_tokens=60,
        child_hard_max_tokens=100,
        parent_target_tokens=200,
        parent_hard_max_tokens=300,
    )
    tree = document([heading("Danh sách"), table(_big_table(80), heading_path=("Danh sách",))])
    drafts = chunk(tree, settings=settings)
    table_parents = [p for p in drafts.parents if "| ---" in p.raw_text]
    assert len(table_parents) > 1
    for parent in table_parents:
        assert HEADER in parent.raw_text.splitlines()
    table_children = [c for c in drafts.children if c.level is ChunkLevel.TABLE_CHILD]
    assert len(table_children) > len(table_parents)
    assert all(c.raw_text.splitlines()[0] == HEADER for c in table_children)
    assert all(c.token_count <= settings.child_hard_max_tokens for c in table_children)


def test_caption_above_a_split_table_is_kept() -> None:
    segment = "Bảng 1. Danh sách\n" + _big_table(40)
    groups = table_row_groups(segment, 100)
    assert groups is not None and len(groups) > 1
    assert groups[0].startswith("Bảng 1. Danh sách\n" + HEADER)
    assert all(HEADER in group for group in groups)


def test_normalize_text_composes_decomposed_vietnamese() -> None:
    composed = "Điều 1. Quyết định có hiệu lực"
    assert normalize_text(unicodedata.normalize("NFD", composed)) == composed


def test_decomposed_heading_and_text_yield_composed_chunks() -> None:
    tree = document(
        [
            heading(_nfd("Quyết định")),
            paragraph(_nfd("Điều 1. Cử viên chức đi học."), heading_path=(_nfd("Quyết định"),)),
        ]
    )
    drafts = chunk(tree)
    assert drafts.parents[0].heading_path == ("Quyết định",)
    child = drafts.children[0]
    assert child.raw_text == "Điều 1. Cử viên chức đi học."
    assert child.embedding_text.startswith("Section: Quyết định")
