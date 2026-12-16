"""HTML tables in Markdown (the OCR output) rewritten as pipe tables.

The offline OCR writes tables as ``<table><tr><td style=…>…</td></tr></table>``.
Left as HTML, a table becomes one long paragraph: chunking cuts it mid-tag,
later pieces lose the header row and full-text search indexes ``td`` and
``style``. Rewriting each table as a pipe table lets the rest of the pipeline
treat it like any other Markdown table (a ``TableNode`` whose children repeat
the header row).

Conversion keeps only cell text: attributes and inner tags are dropped, ``<br>``
and newlines become spaces, HTML entities are unescaped. A ``rowspan`` cell is
repeated in every row it spans, so each row group keeps its context once the
table is split; a ``colspan`` cell keeps its text in the first column it covers
and leaves the others empty. Columns that are empty in every row are removed.
The first row is the header. A one-column table has no pipe form the parsers
recognise, so it becomes plain lines instead.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser

_TABLE_RE = re.compile(r"<table\b[^>]*>.*?</table\s*>", re.IGNORECASE | re.DOTALL)
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
# OCR occasionally misreads a span; a cap keeps one bad attribute from exploding the grid.
_MAX_SPAN = 100


class _Cell:
    """One HTML cell as read: its text and how far it spans."""

    __slots__ = ("colspan", "rowspan", "text")

    def __init__(self, colspan: int, rowspan: int) -> None:
        self.text: list[str] = []
        self.colspan = colspan
        self.rowspan = rowspan


def _span(value: str | None) -> int:
    try:
        return min(max(int(value or 1), 1), _MAX_SPAN)
    except ValueError:
        return 1


class _TableReader(HTMLParser):
    """Collects rows of cells (text and spans) from one ``<table>`` fragment."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[_Cell]] = []
        self._cell: _Cell | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr":
            self._close_cell()
            self.rows.append([])
        elif tag in ("td", "th"):
            self._close_cell()
            if not self.rows:
                self.rows.append([])
            values = dict(attrs)
            self._cell = _Cell(_span(values.get("colspan")), _span(values.get("rowspan")))
            self.rows[-1].append(self._cell)
        elif tag == "br" and self._cell is not None:
            self._cell.text.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th", "tr", "table"):
            self._close_cell()

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.text.append(data)

    def _close_cell(self) -> None:
        self._cell = None


def _cell_text(cell: _Cell) -> str:
    return " ".join("".join(cell.text).split()).replace("|", "\\|")


def _take_carried(out: list[str], carried: dict[int, tuple[str, int]], column: int) -> int:
    """Fill columns still covered by a rowspan from above; returns the next free column."""
    while column in carried:
        text, remaining = carried[column]
        out.append(text)
        if remaining > 1:
            carried[column] = (text, remaining - 1)
        else:
            del carried[column]
        column += 1
    return column


def table_grid(fragment: str) -> list[list[str]]:
    """The cell grid of one ``<table>`` fragment with spans resolved; may be empty."""
    reader = _TableReader()
    reader.feed(fragment)
    reader.close()
    grid: list[list[str]] = []
    carried: dict[int, tuple[str, int]] = {}
    for row in reader.rows:
        out: list[str] = []
        column = 0
        for cell in row:
            column = _take_carried(out, carried, column)
            text = _cell_text(cell)
            for offset in range(cell.colspan):
                value = text if offset == 0 else ""
                out.append(value)
                if cell.rowspan > 1:
                    carried[column] = (value, cell.rowspan - 1)
                column += 1
        _take_carried(out, carried, column)
        if out:
            grid.append(out)
    width = max((len(row) for row in grid), default=0)
    grid = [row + [""] * (width - len(row)) for row in grid]
    keep = [c for c in range(width) if any(row[c] for row in grid)]
    return [[row[c] for c in keep] for row in grid if any(row[c] for c in keep)]


def grid_markdown(grid: list[list[str]]) -> str:
    """Pipe-table Markdown for a grid (first row = header); plain lines for one column."""
    if not grid:
        return ""
    if len(grid[0]) == 1:
        return "\n".join(row[0] for row in grid)
    header, *body = grid
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join("---" for _ in header) + " |",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in body)
    return "\n".join(lines)


def html_table_to_markdown(fragment: str) -> str:
    """One ``<table>…</table>`` fragment as a pipe table (or plain lines; empty if no text)."""
    return grid_markdown(table_grid(fragment))


def _replace_tables(text: str) -> str:
    return _TABLE_RE.sub(lambda m: f"\n\n{html_table_to_markdown(m.group(0))}\n\n", text)


def convert_html_tables(text: str) -> str:
    """Markdown with every HTML table outside code fences rewritten as a pipe table."""
    if "<table" not in text.lower():
        return text
    out: list[str] = []
    pending: list[str] = []
    in_fence = False
    for line in text.split("\n"):
        if _FENCE_RE.match(line):
            if not in_fence and pending:
                out.append(_replace_tables("\n".join(pending)))
                pending = []
            in_fence = not in_fence
            out.append(line)
            continue
        if in_fence:
            out.append(line)
        else:
            pending.append(line)
    if pending:
        out.append(_replace_tables("\n".join(pending)))
    return "\n".join(out)
