"""Citation labels and numbering shared by streaming and non-streaming synthesis.

The model sees short labels (``E1`` … ``En``) instead of 32-hex evidence
ids: they are cheaper, harder to garble, and impossible to confuse with
content. A :class:`CitationNumberer` maps every label the model writes to a
footnote number in order of first use; labels that are not in the bundle
(hallucinated or mistyped) are dropped and never get a number, so the
inline ``[n]`` badges always match the returned citation list. Legacy 32-hex
ids are still accepted for older prompts and tools. A bracket that opens with
labels and then describes the source (``[E7, Hướng dẫn …, phần 3]``) cites
every label in it (``[E1, E2 và E3]`` cites three); the description is dropped. A bracket with no label that describes
its source (``[Theo phần "…" của tài liệu …, trang 14-15]``) is a citation only
when the quoted section and the pages single out one evidence unit.
"""

from __future__ import annotations

import re

from app.domain.models.retrieval import Evidence, EvidenceBundle

_TOKEN = r"(?:E\d{1,3}|[0-9a-fA-F]{32})"
CITATION_BRACKET_RE = re.compile(
    rf"\[\s*(?:evidence_id=)?[\"']?{_TOKEN}[\"']?(?:\s*[,;]?\s*(?:evidence_id=)?[\"']?{_TOKEN}[\"']?)*\s*\]"
)
_TOKEN_RE = re.compile(_TOKEN)
_LABEL = r"E\d{1,3}"
_LED_BRACKET_RE = re.compile(rf"\[\s*({_LABEL}(?:\s*[,;]\s*{_LABEL})*)\s*[,;:–—-]\s*[^\[\]]*\]")
_LABEL_RE = re.compile(rf"\b{_LABEL}\b")
_ORPHAN_HEX_RE = re.compile(r"\b[0-9a-fA-F]{32}\b")
_DESCRIBED_RE = re.compile(r"\[\s*Theo\s[^\[\]]{5,300}\]", re.IGNORECASE)
_ANY_BRACKET_RE = re.compile(r"\[[^\[\]]{1,700}\]")
_PAGES_RE = re.compile(r"trang\s+(\d+)(?:\s*[-–]\s*(\d+))?", re.IGNORECASE)
_QUOTED_RE = re.compile(r"[\"“']([^\"”']{4,})[\"”']")

# Phrases that say the documents hold nothing on the question. Negations about a
# document's content ("quyết định không quy định mức phạt") are answers, so only
# sentences whose subject is the documents themselves, or that say "no information",
# count.
REFUSAL_RE = re.compile(
    r"(?i)\b(?:không tìm thấy|không có thông tin|chưa có thông tin|không đủ (?:thông tin|bằng chứng)|"
    r"tài liệu không đề cập|không được đề cập|không có trong (?:các |những )?(?:tài liệu|văn bản)|"
    r"không thể trả lời|"
    r"(?:tài liệu|văn bản|bằng chứng)(?: nội bộ)?(?: hiện có| được cung cấp| đã cung cấp)? "
    r"(?:đều )?(?:không|chưa) (?:có|đề cập|nêu|chứa|nhắc|quy định)|"
    r"không (?:chứa|thấy) (?:thông tin|nội dung|quy định)|chưa có quy định nào)\b"
)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n")
_MARKUP = re.compile(r"[*_#>`]")


def opens_with_refusal(answer: str) -> bool:
    """Whether the answer's first sentence says the documents do not answer the question.

    The synthesis prompt asks for exactly that opening when the evidence misses, so a
    refusal that still cites what it looked at is recognised as one.
    """
    text = _MARKUP.sub("", answer).strip()
    first = _SENTENCE_END.split(text, maxsplit=1)[0][:400] if text else ""
    return bool(REFUSAL_RE.search(first))


def _labels_only(bracket: str) -> str:
    """A label-led bracket reduced to its labels; a plain citation or other text unchanged."""
    if CITATION_BRACKET_RE.fullmatch(bracket):
        return bracket
    if not _LED_BRACKET_RE.fullmatch(bracket):
        return bracket
    return f"[{', '.join(dict.fromkeys(_LABEL_RE.findall(bracket)))}]"


def _unit_pages(item: Evidence) -> tuple[int, int] | None:
    """The unit's page range, when it has one."""
    start, end = item.anchors.get("page_start"), item.anchors.get("page_end")
    try:
        return (int(start), int(end if end is not None else start)) if start is not None else None
    except (TypeError, ValueError):
        return None


def _unit_text(item: Evidence) -> str:
    """Headings and content in lower case, to look a quoted section up in."""
    return " ".join([*item.heading_path, item.content_raw or ""]).lower()


def evidence_label(index: int) -> str:
    """Label shown to the model for the ``index``-th bundle item (0-based)."""
    return f"E{index + 1}"


class CitationNumberer:
    """Stateful label → footnote-number mapping for one answer."""

    def __init__(self, bundle: EvidenceBundle) -> None:
        self._eid_by_token: dict[str, str] = {}
        for idx, item in enumerate(bundle.items):
            self._eid_by_token[evidence_label(idx)] = item.evidence_id
            self._eid_by_token[item.evidence_id.lower()] = item.evidence_id
        self._units = [
            (item.evidence_id, _unit_pages(item), _unit_text(item)) for item in bundle.items
        ]
        self._number_by_eid: dict[str, int] = {}
        self.cited_ids: list[str] = []
        self.dropped: list[str] = []

    def _resolve(self, token: str) -> str | None:
        key = token.upper() if token[:1] in "eE" and len(token) <= 4 else token.lower()
        return self._eid_by_token.get(key)

    def render_bracket(self, bracket: str) -> str:
        """``[E2, E5]`` → ``[1][2]``; unknown labels vanish."""
        bracket = _labels_only(bracket)
        badges: list[str] = []
        for token in _TOKEN_RE.findall(bracket):
            eid = self._resolve(token)
            if eid is None:
                self.dropped.append(token)
                continue
            badge = self._badge(eid)
            if badge not in badges:
                badges.append(badge)
        return "".join(badges)

    def _badge(self, eid: str) -> str:
        if eid not in self._number_by_eid:
            self._number_by_eid[eid] = len(self._number_by_eid) + 1
            self.cited_ids.append(eid)
        return f"[{self._number_by_eid[eid]}]"

    def render_described(self, bracket: str) -> str | None:
        """The badge for a bracket that describes one evidence unit; None when it does not.

        The quoted section must occur in the unit and the pages must be the
        unit's pages; a description that fits no unit or several is left alone.
        """
        if not _DESCRIBED_RE.fullmatch(bracket):
            return None
        quoted = [phrase.lower() for phrase in _QUOTED_RE.findall(bracket)]
        pages = _PAGES_RE.search(bracket)
        if not quoted and pages is None:
            return None
        units = self._units
        if quoted:
            units = [unit for unit in units if any(phrase in unit[2] for phrase in quoted)]
        if pages is not None:
            wanted = (int(pages.group(1)), int(pages.group(2) or pages.group(1)))
            units = [unit for unit in units if unit[1] == wanted]
        return self._badge(units[0][0]) if len(units) == 1 else None

    def _render(self, bracket: str) -> str:
        """One bracket of an answer: its badges when it is a citation, itself otherwise.

        Brackets are rendered in reading order, whatever their form, so footnote
        numbers follow first use.
        """
        if self.looks_like_citation(bracket):
            return self.render_bracket(bracket)
        described = self.render_described(bracket)
        return bracket if described is None else described

    def number_of(self, evidence_id: str) -> int | None:
        return self._number_by_eid.get(evidence_id)

    def evidence_id_of(self, number: int) -> str | None:
        return self.cited_ids[number - 1] if 0 < number <= len(self.cited_ids) else None

    def rewrite(self, text: str) -> str:
        """Rewrite every citation bracket in a complete answer."""
        out = _ANY_BRACKET_RE.sub(lambda m: self._render(m.group(0)), text)
        out = _ORPHAN_HEX_RE.sub("", out)
        out = re.sub(r"\[\s*\]", "", out)
        return re.sub(r"[ \t]+([.,;:])", r"\1", out)

    @staticmethod
    def looks_like_citation(fragment: str) -> bool:
        return bool(CITATION_BRACKET_RE.fullmatch(fragment) or _LED_BRACKET_RE.fullmatch(fragment))

    @staticmethod
    def mentions_evidence(fragment: str) -> bool:
        return bool(_TOKEN_RE.search(fragment))


def strip_orphan_ids(text: str) -> str:
    return _ORPHAN_HEX_RE.sub("", text)


def evidence_snapshot(
    bundle: EvidenceBundle, numberer: CitationNumberer | None = None
) -> list[dict]:
    """Exactly what the model was shown, per evidence unit, plus citation use.

    Persisted as ``run_evidence`` so a past answer can be audited and its
    citations rebuilt server-side even after the corpus is re-ingested.
    """
    import hashlib

    from app.services.retrieval.answer.injection_boundary import sanitize_evidence_for_prompt

    rows: list[dict] = []
    for idx, item in enumerate(bundle.items):
        label = evidence_label(idx)
        prompt_text = sanitize_evidence_for_prompt(item, index=idx, label=label)
        number = numberer.number_of(item.evidence_id) if numberer else None
        rows.append(
            {
                "label": label,
                "rank": idx,
                "evidence_id": item.evidence_id,
                "kind": item.kind,
                "primary_chunk_id": item.primary_chunk_id,
                "chunk_ids": list(item.chunk_ids),
                "document_id": item.document_id,
                "document_version_id": item.document_version_id,
                "version_number": item.anchors.get("version_number"),
                "title": item.anchors.get("profile_title") or item.title or item.filename,
                "prompt_text": prompt_text,
                "content_hash": hashlib.sha256(item.content_raw.encode("utf-8")).hexdigest(),
                "score": item.score,
                "cited": number is not None,
                "citation_number": number,
            }
        )
    return rows
