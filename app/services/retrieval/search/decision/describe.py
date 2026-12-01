"""The short texts the decision judge reads for a document or a section.

Navigation never shows the judge a whole document: a document is its profile
(title, number, category, date, one-line subject) plus a sample of its section
headings, and a section is its heading path plus the opening of its text. The
pipeline, the training-data builders and the evaluation all describe nodes with
these functions, so the judge is trained on exactly what it will see.
"""

from __future__ import annotations

from collections.abc import Sequence

HEADING_SEPARATOR = " > "


def _clean(text: str) -> str:
    return " ".join(text.split())


def _clip(text: str, max_chars: int) -> str:
    text = _clean(text)
    return text if len(text) <= max_chars else text[: max_chars - 1].rstrip() + "…"


def document_description(
    title: str,
    *,
    doc_number: str | None = None,
    doc_category: str | None = None,
    doc_date: str | None = None,
    subject: str | None = None,
    headings: Sequence[str] = (),
    max_headings: int = 8,
    max_chars: int = 600,
) -> str:
    """One line of profile facts, the subject, then ``max_headings`` distinct headings.

    Headings are sampled evenly across the document rather than taken from the
    start, which is usually a cover page and a table of contents.
    """
    facts = [_clean(title)]
    facts += [_clean(v) for v in (doc_number, doc_category, doc_date) if v and _clean(v)]
    lines = [" | ".join(facts)]
    if subject and _clean(subject) and _clean(subject) != _clean(title):
        lines.append(f"Subject: {_clean(subject)}")
    distinct = list(dict.fromkeys(_clean(h) for h in headings if _clean(h)))
    if len(distinct) > max_headings:
        step = len(distinct) / max_headings
        distinct = [distinct[int(i * step)] for i in range(max_headings)]
    if distinct:
        lines.append("Sections: " + "; ".join(distinct))
    text = "\n".join(lines)
    return text if len(text) <= max_chars else text[: max_chars - 1].rstrip() + "…"


def section_description(
    heading_path: Sequence[str], text: str, *, document_title: str = "", max_chars: int = 500
) -> str:
    """Document title and heading path, then the section text with the repeated path removed."""
    path = HEADING_SEPARATOR.join(_clean(h) for h in heading_path if _clean(h))
    body = _clean(text)
    flat_path = " ".join(_clean(h) for h in heading_path if _clean(h))
    if flat_path and body.startswith(flat_path):
        body = body[len(flat_path) :].lstrip()
    head = " — ".join(part for part in (_clean(document_title), path) if part)
    return _clip(f"{head}: {body}" if head else body, max_chars)
