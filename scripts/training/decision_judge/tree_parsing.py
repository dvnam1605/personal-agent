"""Pure parsing for the hierarchical public sources: raw records → documents, sections, gold.

Every hierarchical source reduces to :class:`TreeDocument` (a profile plus
ordered :class:`TreeSection` nodes) and :class:`TreeQuery` (a question, its
document and the indices of its gold sections). Node texts are rendered with
the pipeline's ``document_description`` / ``section_description`` so the rows
show the judge exactly what navigation shows it.

- ViLegalExperts ships each law as one raw text crawled from a legal portal.
  Articles start with "Điều N." (sometimes typed with the Icelandic "Ð"); the
  chapter and sub-section headings are mostly listed up front like a table of
  contents, and each article is followed by crawl markers such as
  "Chương: II" / "Mục: 1" naming where it belongs. Headings are resolved
  through those markers, falling back to the last heading seen in reading order.
- Qasper papers come as ``full_text`` sections whose names encode nesting with
  " ::: "; the gold sections of a question are those holding an evidence
  paragraph of any annotator.

No network or file access happens here, so the parsing is unit-testable.
"""

from __future__ import annotations

import re
import tarfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from app.services.retrieval.search.decision.describe import (
    document_description,
    section_description,
)

PREAMBLE_TITLE = "Phần mở đầu"
_ARTICLE = re.compile(r"^\s*Điều\s+(\d+[a-zđ]?)\s*[.:]\s*(.*)$")
_CHAPTER = re.compile(r"^\s*(?:Chương|CHƯƠNG)\s+([IVXLCDM]+|\d+)\s*(?:[.:]\s*(.*))?$")
_SUBSECTION = re.compile(r"^\s*(?:Mục|MỤC)\s+([IVXLCDM]+|\d+)\s*(?:[.:]\s*(.*))?$")
_MARKER = re.compile(r"^\s*(Chương|Mục|Phần)\s*:\s*(\S{1,12})\s*$")
_DOC_TYPE = re.compile(
    r"^(BỘ LUẬT|LUẬT|NGHỊ ĐỊNH|THÔNG TƯ LIÊN TỊCH|THÔNG TƯ|QUYẾT ĐỊNH|NGHỊ QUYẾT|PHÁP LỆNH"
    r"|CHỈ THỊ|VĂN BẢN HỢP NHẤT|HIẾN PHÁP|ĐIỀU LỆ|QUY CHẾ|QUY CHUẨN)\b(.*)$"
)
_DOC_NUMBER = re.compile(r"\bsố\s*:\s*([^\s,;]*)", re.IGNORECASE)
_SENTENCE_END = re.compile(r"(?<=[^\W\d][.!?;])\s+")
_FLOAT = "FLOAT SELECTED"
# The enacting clause ("Căn cứ ...") or the line naming the signing authority ends a title.
_TITLE_STOPS = (
    "Căn cứ",
    "BỘ TRƯỞNG",
    "THỦ TƯỚNG",
    "CHỦ TỊCH",
    "CHÍNH PHỦ",
    "QUỐC HỘI",
    "THỐNG ĐỐC",
    "TỔNG GIÁM ĐỐC",
    "ỦY BAN",
)
# Lines that open the enacting clause ("Căn cứ ...") or name the signing authority end a title. _TITLE_STOPS = ( "Căn cứ", "BỘ TRƯỞNG", "THỦ TƯỚNG", "CHỦ TỊCH", "CHÍNH PHỦ", "QUỐC HỘI", "THỐNG ĐỐC", "TỔNG GIÁM ĐỐC", "ỦY BAN", )


@dataclass(frozen=True, slots=True)
class TreeSection:
    """One navigable node: its heading path (outermost first) and its body text."""

    heading_path: tuple[str, ...]
    text: str


@dataclass(frozen=True, slots=True)
class TreeDocument:
    """A document profile plus its sections, described exactly like the serving pipeline does."""

    key: str
    title: str
    sections: tuple[TreeSection, ...]
    doc_number: str | None = None
    doc_category: str | None = None
    doc_date: str | None = None
    subject: str | None = None

    def description(self) -> str:
        return document_description(
            self.title,
            doc_number=self.doc_number,
            doc_category=self.doc_category,
            doc_date=self.doc_date,
            subject=self.subject,
            headings=[s.heading_path[-1] for s in self.sections if s.heading_path],
        )

    def section_texts(self) -> list[str]:
        return [
            section_description(s.heading_path, s.text, document_title=self.title)
            for s in self.sections
        ]


@dataclass(frozen=True, slots=True)
class TreeQuery:
    """A question about one document; ``gold`` indexes ``TreeDocument.sections``."""

    question: str
    doc_key: str
    gold: frozenset[int]


def _clean(text: str) -> str:
    return " ".join(text.split())


def first_sentence(text: str, max_chars: int = 200) -> str:
    """The opening sentence, ignoring a leading list number ("1. ...")."""
    body = re.sub(r"^(?:\d+|[a-zđ])[.)]\s+", "", _clean(text))
    sentence = _SENTENCE_END.split(body, maxsplit=1)[0]
    return sentence if len(sentence) <= max_chars else sentence[: max_chars - 1].rstrip() + "…"


def _numeral(value: str) -> str:
    return value.strip().rstrip(".:").upper()


def _is_title_line(line: str) -> bool:
    """An upper-case line that is not itself a heading, article or marker: a wrapped heading title."""
    return (
        line == line.upper()
        and any(ch.isalpha() for ch in line)
        and not (_ARTICLE.match(line) or _CHAPTER.match(line) or _SUBSECTION.match(line))
        and not _MARKER.match(line)
    )


@dataclass(slots=True)
class _Article:
    heading: str
    lines: list[str]
    chapter: str | None
    subsection: str | None
    marker_chapter: str | None = None
    marker_subsection: str | None = None


def _heading_index(
    lines: Sequence[str],
) -> tuple[dict[str, str], dict[tuple[str | None, str], str]]:
    """First pass: chapter titles by numeral and sub-section titles by (chapter, numeral).

    A sub-section belongs to the chapter named by the latest chapter heading or
    chapter marker before it, which handles both the table-of-contents block and
    sub-section headings placed between articles. A heading whose title wrapped
    onto following upper-case lines ("Chương II" / "TIÊU CHUẨN ...") takes them along.
    """
    chapters: dict[str, str] = {}
    subsections: dict[tuple[str | None, str], str] = {}
    current: str | None = None
    for i, line in enumerate(lines):
        if marker := _MARKER.match(line):
            if marker.group(1) == "Chương":
                current = _numeral(marker.group(2))
            continue
        heading = _CHAPTER.match(line) or _SUBSECTION.match(line)
        if heading is None:
            continue
        title = [line]
        for follow in lines[i + 1 : i + 4]:
            if not _is_title_line(follow):
                break
            title.append(follow)
        if heading.re is _CHAPTER:
            current = _numeral(heading.group(1))
            chapters.setdefault(current, _clean(" ".join(title)))
        else:
            subsections.setdefault((current, _numeral(heading.group(1))), _clean(" ".join(title)))
    return chapters, subsections


def _split_articles(lines: Sequence[str]) -> tuple[list[str], list[_Article]]:
    """Second pass: the preamble and the articles, with their markers and in-order heading keys.

    Headings met before the first article are a table of contents, so in-order
    tracking starts at the first article. A lower-case line right after an
    article heading continues that heading (the crawl wraps long titles).
    """
    preamble: list[str] = []
    articles: list[_Article] = []
    chapter: str | None = None
    subsection: str | None = None
    skip_title = False
    for line in lines:
        if skip_title and _is_title_line(line):
            continue
        skip_title = False
        if marker := _MARKER.match(line):
            if articles and marker.group(1) == "Chương":
                articles[-1].marker_chapter = articles[-1].marker_chapter or _numeral(
                    marker.group(2)
                )
            elif articles and marker.group(1) == "Mục":
                articles[-1].marker_subsection = articles[-1].marker_subsection or _numeral(
                    marker.group(2)
                )
            continue
        if _ARTICLE.match(line):
            articles.append(_Article(_clean(line), [], chapter, subsection))
        elif not articles:
            preamble.append(line)
        elif heading := _CHAPTER.match(line):
            chapter, subsection = _numeral(heading.group(1)), None
            skip_title = True
        elif heading := _SUBSECTION.match(line):
            subsection = _numeral(heading.group(1))
            skip_title = True
        elif not articles[-1].lines and line[:1].islower() and len(articles[-1].heading) < 200:
            articles[-1].heading = _clean(f"{articles[-1].heading} {line}")
        else:
            articles[-1].lines.append(line)
    return preamble, articles


def parse_vilegal_sections(passage: str) -> list[TreeSection]:
    """Split a raw ViLegal law text into a preamble section and one section per article."""
    lines = [x.strip() for x in passage.replace("Ð", "Đ").splitlines() if x.strip()]
    chapters, subsections = _heading_index(lines)
    preamble, articles = _split_articles(lines)
    sections: list[TreeSection] = []
    if preamble:
        sections.append(TreeSection((PREAMBLE_TITLE,), "\n".join(preamble)))
    for art in articles:
        chapter_key = art.marker_chapter or art.chapter
        subsection_key = art.marker_subsection or (None if art.marker_chapter else art.subsection)
        path = (
            chapters.get(chapter_key) if chapter_key else None,
            subsections.get((chapter_key, subsection_key)) if subsection_key else None,
            art.heading,
        )
        sections.append(TreeSection(tuple(h for h in path if h), "\n".join(art.lines)))
    return sections


def article_number(section: TreeSection) -> str | None:
    match = _ARTICLE.match(section.heading_path[-1]) if section.heading_path else None
    return match.group(1).lower() if match else None


def _head_lines(passage: str) -> list[str]:
    """Non-empty stripped lines before the first article (the crawl puts blank lines everywhere)."""
    lines = [x.strip() for x in passage.replace("Ð", "Đ").splitlines() if x.strip()]
    return lines[: next((i for i, x in enumerate(lines) if _ARTICLE.match(x)), len(lines))]


def vilegal_title(passage: str, fallback: str) -> str:
    """The document type line plus its subject lines, else ``fallback`` (a name or crawl slug).

    The subject after a bare type line ("THÔNG TƯ") is either one sentence-case
    line, possibly wrapped, or several upper-case lines; a bare type with no
    subject is not a useful title, so it also falls back.
    """
    head = _head_lines(passage)[:60]
    for i, line in enumerate(head):
        match = _DOC_TYPE.match(line)
        if not match or line != line.upper():
            continue
        parts = [line]
        if not match.group(2).strip(" :"):
            for follow in head[i + 1 : i + 5]:
                if follow.startswith(_TITLE_STOPS) or _CHAPTER.match(follow):
                    break
                upper = follow == follow.upper()
                if len(parts) == 1 or (upper and parts[-1] == parts[-1].upper()):
                    parts.append(follow)
                elif follow[:1].islower():
                    parts.append(follow)
                else:
                    break
        if len(parts) > 1 or match.group(2).strip(" :"):
            return _clean(" ".join(parts))[:200]
        break
    return _clean(re.sub(r"-\d+$", "", fallback).replace("-", " "))


def vilegal_doc_number(passage: str) -> str | None:
    """The "Số: ..." value of the header; the number may sit on the line after the label."""
    head = _head_lines(passage)[:20]
    for i, line in enumerate(head):
        if match := _DOC_NUMBER.search(line):
            value = match.group(1) or (head[i + 1].split()[0] if i + 1 < len(head) else "")
            if re.search(r"\d", value):
                return value.rstrip(".")
    return None


def vilegal_subject(sections: Sequence[TreeSection]) -> str | None:
    """The first sentence of the "Phạm vi điều chỉnh" article — the closest thing to a subject line."""
    for section in sections:
        if section.text and "phạm vi điều chỉnh" in section.heading_path[-1].lower():
            return first_sentence(section.text)
    return None


def vilegal_document(key: str, context: Mapping[str, Any], meta: Mapping[str, Any]) -> TreeDocument:
    """Build a document from a ``contexts/context_N.json`` payload and the question's metadata."""
    passage = str(context.get("passage") or "")
    sections = parse_vilegal_sections(passage)
    return TreeDocument(
        key=key,
        title=vilegal_title(passage, str(context.get("name") or meta.get("document") or key)),
        sections=tuple(sections),
        doc_number=vilegal_doc_number(passage) or (meta.get("Số hiệu:") or None),
        doc_category=meta.get("Loại văn bản:") or None,
        doc_date=meta.get("Ngày ban hành:") or None,
        subject=vilegal_subject(sections),
    )


def vilegal_gold_article(meta: Mapping[str, Any], answer: str) -> str | None:
    """The article number of a question: the record's "điều" field, else the answer's citation.

    Most records leave "điều" empty; their answers usually open with "Căn cứ Điều N
    <document>". A citation counts only when the document number or name follows
    it closely, since answers also cite articles of other laws.
    """
    explicit = re.match(r"\s*(\d+[a-zđ]?)", str(meta.get("điều") or ""))
    if explicit:
        return explicit.group(1).lower()
    names = [str(meta.get(k) or "").lower() for k in ("Số hiệu:", "document")]
    names = [n for n in names if n]
    for match in re.finditer(r"Điều\s+(\d+[a-zđ]?)\b(?=([^\n]{0,120}))", answer.replace("Ð", "Đ")):
        tail = re.split(r"Điều\s+\d", match.group(2))[0].lower()
        if any(n in tail for n in names):
            return match.group(1).lower()
    return None


def qasper_document(paper_id: str, paper: Mapping[str, Any]) -> TreeDocument:
    """One paper as a document: subject is the abstract's first sentence, sections keep their nesting."""
    sections: list[TreeSection] = []
    for section in paper.get("full_text") or []:
        paragraphs = [_clean(p) for p in section.get("paragraphs") or [] if _clean(p)]
        if not paragraphs:
            continue
        name = section.get("section_name") or "Untitled"
        path = tuple(part.strip() for part in name.split(":::") if part.strip()) or ("Untitled",)
        sections.append(TreeSection(path, "\n".join(paragraphs)))
    return TreeDocument(
        key=paper_id,
        title=_clean(paper.get("title") or paper_id),
        sections=tuple(sections),
        subject=first_sentence(paper.get("abstract") or "") or None,
    )


def qasper_gold_sections(paper: Mapping[str, Any], qa: Mapping[str, Any]) -> frozenset[int]:
    """Indices (into ``qasper_document(...).sections``) of sections holding any evidence paragraph.

    Unanswerable annotations and figure/table evidence ("FLOAT SELECTED") are
    ignored; an empty result means the question has no usable text evidence.
    """
    where: dict[str, int] = {}
    index = 0
    for section in paper.get("full_text") or []:
        paragraphs = [_clean(p) for p in section.get("paragraphs") or [] if _clean(p)]
        if not paragraphs:
            continue
        for paragraph in paragraphs:
            where.setdefault(paragraph, index)
        index += 1
    gold: set[int] = set()
    for answer in qa.get("answers") or []:
        body = answer.get("answer") or {}
        if body.get("unanswerable"):
            continue
        for evidence in body.get("evidence") or []:
            text = _clean(evidence)
            if text and not text.startswith(_FLOAT) and text in where:
                gold.add(where[text])
    return frozenset(gold)


def safe_member(member: tarfile.TarInfo) -> bool:
    """A regular file whose name is relative and never climbs out of the extraction root."""
    path = PurePosixPath(member.name)
    return member.isfile() and not path.is_absolute() and ".." not in path.parts
