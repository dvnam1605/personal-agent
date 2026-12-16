"""Pipe-table detection and header-repeating row groups, shared by both chunkers.

A table that does not fit its chunk budget is cut between rows, never inside
one, and every piece starts with the header and separator lines so it still
reads as a table and keeps its column names. A single row larger than the
budget stays whole and becomes its own (over-budget) piece.
"""

from __future__ import annotations

import re

from app.services.ingestion.chunking.tokens import estimate_tokens

TABLE_SEPARATOR_RE = re.compile(r"^\s*\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)+\|?\s*$")


def is_table_segment(segment: str) -> bool:
    """Whether a text segment is a pipe table (at least a row and a separator line)."""
    lines = [line for line in segment.splitlines() if line.strip().startswith("|")]
    return len(lines) >= 2 and any(TABLE_SEPARATOR_RE.match(line) for line in lines)


def table_row_groups(segment: str, budget: int) -> list[str] | None:
    """The table cut into header-repeating groups of rows within ``budget`` tokens.

    A table that fits comes back whole. Lines above the header (a caption) stay
    in front of the first group. Returns None when the segment has no header row
    above its separator (nothing to repeat), so the caller keeps it whole.
    """
    if estimate_tokens(segment) <= budget:
        return [segment]
    lines = [line for line in segment.splitlines() if line.strip()]
    separator_index = next(
        (i for i, line in enumerate(lines) if TABLE_SEPARATOR_RE.match(line)),
        None,
    )
    # A separator at index 0 means "no header row"; truthiness alone would read it as "no table".
    if separator_index is None or separator_index == 0:
        return None
    preamble = lines[: separator_index - 1]
    header = lines[separator_index - 1]
    separator = lines[separator_index]
    body_rows = lines[separator_index + 1 :]
    if not body_rows:
        return [segment]

    header_tokens = estimate_tokens(header) + estimate_tokens(separator)
    groups: list[list[str]] = []
    group: list[str] = []
    group_tokens = 0
    for row in body_rows:
        row_tokens = estimate_tokens(row)
        if row_tokens + header_tokens > budget:
            if group:
                groups.append(group)
                group, group_tokens = [], 0
            groups.append([row])
            continue
        if group and header_tokens + group_tokens + row_tokens > budget:
            groups.append(group)
            group, group_tokens = [], 0
        group.append(row)
        group_tokens += row_tokens
    if group:
        groups.append(group)
    pieces = ["\n".join([header, separator, *rows]) for rows in groups]
    if preamble:
        pieces[0] = "\n".join([*preamble, pieces[0]])
    return pieces
