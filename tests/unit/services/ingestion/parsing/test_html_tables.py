"""HTML tables from the OCR become pipe tables, table nodes and header-repeating children."""

from __future__ import annotations

import unicodedata

from app.core.config import ChunkingSettings
from app.domain.models.ingestion.chunks import ChunkLevel
from app.domain.models.ingestion.documents import SourceDocument
from app.domain.models.ingestion.parsed_document import NodeType, TableNode
from app.services.ingestion.chunking.children import SentenceChildChunker
from app.services.ingestion.chunking.parents import SectionParentChunker
from app.services.ingestion.parsing.html_tables import convert_html_tables, html_table_to_markdown
from app.services.ingestion.parsing.markdown_parser import MarkdownDocumentParser
from tests.unit.services._repo import fixtures_root
from tests.unit.services.ingestion.chunking.chunking_testkit import context

FIXTURE = fixtures_root() / "parsing" / "markdown" / "ocr_html_table.md"
HEADER = "| STT | Họ và tên | Hệ số lương | Mã ngạch | Đơn vị |"


def _source() -> SourceDocument:
    return SourceDocument(
        source_id="md-html", source_type="preparsed_markdown", filename="ocr_html_table.md"
    )


async def _table_children(settings: ChunkingSettings) -> list[str]:
    parsed = await MarkdownDocumentParser().parse(_source(), FIXTURE.read_bytes())
    ctx = context(filename="ocr_html_table.md")
    parents = SectionParentChunker(ctx, settings).build_parents(parsed)
    chunker = SentenceChildChunker(ctx, settings)
    children = [child for parent in parents for child in chunker.build_children(parent)]
    for child in children:
        assert "<td" not in child.raw_text
        assert "style=" not in child.raw_text
        assert "<table" not in child.embedding_text
    return [child.raw_text for child in children if child.level is ChunkLevel.TABLE_CHILD]


async def test_ocr_html_table_parses_into_a_table_node() -> None:
    parsed = await MarkdownDocumentParser().parse(_source(), FIXTURE.read_bytes())
    tables = [node for node in parsed.nodes if node.node_type is NodeType.TABLE]
    assert len(tables) == 1
    table = tables[0]
    assert isinstance(table, TableNode)
    assert table.column_count == 5
    assert table.row_count == 11
    assert table.markdown.splitlines()[0] == HEADER
    assert "Ban TCCB&HTQT" in table.markdown
    assert "Ban Văn học - Nghệ thuật (Kênh 3)" in table.markdown
    paragraphs = [node.text for node in parsed.nodes if node.node_type is NodeType.PARAGRAPH]
    assert paragraphs[-1] == "Điều 2. Quyết định này có hiệu lực kể từ ngày ký."


async def test_large_table_children_repeat_the_header() -> None:
    small = ChunkingSettings(
        child_target_tokens=80,
        child_hard_max_tokens=120,
        parent_target_tokens=200,
        parent_hard_max_tokens=300,
    )
    tables = await _table_children(small)
    assert len(tables) > 2
    for text in tables:
        lines = text.splitlines()
        assert lines[0] == HEADER
        assert lines[1].startswith("| ---")


async def test_default_budget_keeps_the_small_table_whole() -> None:
    tables = await _table_children(ChunkingSettings())
    assert len(tables) == 1
    assert tables[0].splitlines()[0] == HEADER


def test_spans_are_resolved() -> None:
    fragment = (
        "<table><tr><th>A</th><th colspan='2'>B</th><td></td></tr>"
        "<tr><td rowspan=2>x</td><td>1</td><td>2</td><td></td></tr>"
        "<tr><td>3</td><td>4 | 5</td><td></td></tr></table>"
    )
    assert html_table_to_markdown(fragment).splitlines() == [
        "| A | B |  |",
        "| --- | --- | --- |",
        "| x | 1 | 2 |",
        "| x | 3 | 4 \\| 5 |",
    ]


def test_one_column_table_becomes_lines_and_fenced_html_is_kept() -> None:
    assert html_table_to_markdown("<table><tr><td>a</td></tr><tr><td>b</td></tr></table>") == (
        "a\nb"
    )
    fenced = "```\n<table><tr><td>a</td><td>b</td></tr></table>\n```"
    assert convert_html_tables(fenced) == fenced


async def test_decomposed_vietnamese_is_composed() -> None:
    decomposed = unicodedata.normalize("NFD", "# Quyết định\n\nĐiều 1. Cử viên chức.")
    parsed = await MarkdownDocumentParser().parse(_source(), decomposed.encode("utf-8"))
    for node in parsed.nodes:
        assert unicodedata.is_normalized("NFC", node.text)
    assert parsed.nodes[0].text == "Quyết định"
