"""Compile a :class:`MetadataFilterSpec` into parameterised SQLAlchemy Core.

User text only ever reaches the database as bound parameters. Visibility is
always enforced through ``documents``: active version + owner scope
(``user_id = requester OR user_id IS NULL``), mirroring ``retrieval.sql``.
"""

from __future__ import annotations

from sqlalchemy import ColumnElement, Select, and_, func, or_, select

from app.core.text import unaccent_vietnamese
from app.domain.models.retrieval.metadata_filter import MetadataFilterSpec, MetadataOperation
from app.infrastructure.db.models import Document, DocumentProfile
from app.services.ingestion.profiling.rules import normalize_doc_number

ROW_COLUMNS = (
    "document_id",
    "title",
    "doc_category",
    "doc_subtype",
    "doc_number",
    "doc_date",
    "issuer",
    "file_name",
)


def _number_condition(raw: str) -> ColumnElement[bool]:
    """Match one document number; bare digits match any suffix but not longer digits."""
    norm = normalize_doc_number(raw) or ""
    if not norm.isdigit():
        return DocumentProfile.doc_number_norm == norm
    # "1119" matches 1119QDTNVN (any separators) but not 11190QD…:
    # the character right after the digits must not be a digit.
    next_char = func.substr(DocumentProfile.doc_number_norm, len(norm) + 1, 1)
    return or_(
        DocumentProfile.doc_number_norm == norm,
        and_(
            DocumentProfile.doc_number_norm.like(f"{norm}%"),
            next_char.not_in(list("0123456789")),
        ),
    )


def _like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _conditions(spec: MetadataFilterSpec, requester_id: str | None) -> list[ColumnElement[bool]]:
    conds: list[ColumnElement[bool]] = [Document.is_active.is_(True)]
    if requester_id is None:
        conds.append(Document.user_id.is_(None))
    else:
        conds.append(or_(Document.user_id == requester_id, Document.user_id.is_(None)))
    if spec.categories:
        conds.append(DocumentProfile.doc_category.in_(spec.categories))
    if spec.subtypes:
        conds.append(DocumentProfile.doc_subtype.in_(spec.subtypes))
    if spec.date_from:
        conds.append(DocumentProfile.doc_date >= spec.date_from)
    if spec.date_to:
        conds.append(DocumentProfile.doc_date <= spec.date_to)
    if spec.doc_number:
        numbers = (spec.doc_number, *spec.more_doc_numbers)
        conds.append(or_(*(_number_condition(number) for number in numbers)))
    if spec.issuer:
        pattern = f"%{_like_escape(unaccent_vietnamese(spec.issuer))}%"
        conds.append(DocumentProfile.issuer_norm.like(pattern, escape="\\"))
    if spec.person:
        pattern = f"%{_like_escape(unaccent_vietnamese(spec.person))}%"
        conds.append(DocumentProfile.entity_names_norm.like(pattern, escape="\\"))
    return conds


def _base(spec: MetadataFilterSpec, requester_id: str | None) -> Select:
    return (
        select(
            Document.id.label("document_id"),
            func.coalesce(DocumentProfile.title, Document.title).label("title"),
            DocumentProfile.doc_category,
            DocumentProfile.doc_subtype,
            DocumentProfile.doc_number,
            DocumentProfile.doc_date,
            DocumentProfile.issuer,
            Document.title.label("file_name"),
        )
        .join(DocumentProfile, DocumentProfile.document_id == Document.id)
        .where(and_(*_conditions(spec, requester_id)))
    )


def compile_rows(spec: MetadataFilterSpec, requester_id: str | None) -> Select:
    """Rows matching ``spec`` that ``requester_id`` may read, newest first, undated last."""
    stmt = _base(spec, requester_id)
    # Undated documents last; newest first for both "list" and "latest".
    stmt = stmt.order_by(
        DocumentProfile.doc_date.is_(None), DocumentProfile.doc_date.desc(), Document.title
    )
    limit = 1 if spec.operation is MetadataOperation.LATEST else spec.limit
    return stmt.limit(limit)


def compile_count(spec: MetadataFilterSpec, requester_id: str | None) -> Select:
    return (
        select(func.count())
        .select_from(Document)
        .join(DocumentProfile, DocumentProfile.document_id == Document.id)
        .where(and_(*_conditions(spec, requester_id)))
    )
