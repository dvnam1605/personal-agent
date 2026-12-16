"""A short line naming the document a chunk comes from, prepended to its embedding text.

A paragraph deep inside a decision rarely repeats the decision's number, issuer or
subject, so a question such as "Quyết định 80 quy định gì về…" cannot match it on
meaning alone. Contextual retrieval fixes that by embedding each chunk together with
a description of its document. Here the description is built deterministically from
the profile the ingestion already computed, so it costs no model call and states
nothing the document's own header does not. Only the embedding text changes; the
chunk text shown and cited stays the source text.
"""

from __future__ import annotations

from typing import Any

MAX_HEADER_CHARS = 300


def document_header(profile: Any) -> str:
    """``Văn bản: …`` from a profile's type, number, issuer, date and subject; may be empty."""
    if profile is None:
        return ""
    kind = _text(getattr(profile, "doc_subtype", None)) or _category(profile)
    number = _text(getattr(profile, "doc_number", None))
    issuer = _text(getattr(profile, "issuer", None))
    issued = getattr(profile, "doc_date", None)
    subject = _text(getattr(profile, "subject", None)) or _text(getattr(profile, "title", None))
    parts = [
        " ".join(part for part in (kind, f"số {number}" if number else None) if part),
        f"của {issuer}" if issuer else None,
        f"ngày {issued:%d/%m/%Y}" if issued is not None else None,
        f"về {subject}" if subject else None,
    ]
    text = ", ".join(part for part in parts if part)
    return f"Văn bản: {text}"[:MAX_HEADER_CHARS] if text else ""


def with_document_header(header: str, embedding_text: str) -> str:
    """The embedding text with the header in front, or unchanged when there is none."""
    return f"{header}\n{embedding_text}" if header else embedding_text


def _category(profile: Any) -> str | None:
    category = getattr(profile, "doc_category", None)
    value = getattr(category, "value", category)
    return None if value in (None, "other") else str(value)


def _text(value: Any) -> str | None:
    text = " ".join(str(value).split()) if value is not None else ""
    return text or None
