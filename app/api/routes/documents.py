"""Generated documents: outline, approve/write, read, download (.docx / .xlsx)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_current_user_id
from app.core.images import MEDIA_TYPES, image_file
from app.infrastructure.db.models import (
    Conversation,
    Document,
    DocumentChunk,
    GeneratedDocument,
)
from app.infrastructure.db.session import get_db_session
from app.services.documents.service import (
    DocumentGenerationService,
    DocumentNotFoundError,
    generated_docs_dir,
    outline_message,
)
from app.services.recordings.report import RecordingReportWriter
from app.services.routing.query.parsing import retrieval_requester_id

router = APIRouter(prefix="/documents", tags=["documents"])

DOCUMENT_NOT_FOUND = "Không tìm thấy tài liệu."
CONVERSATION_NOT_FOUND = "Không tìm thấy cuộc trò chuyện."


class OutlineRequest(BaseModel):
    """A writing request, optionally tied to one of the caller's conversations."""

    model_config = ConfigDict(extra="forbid")
    request: str = Field(min_length=3, max_length=2000)
    conversation_id: str | None = Field(default=None, max_length=64)


class SectionIn(BaseModel):
    """One section of an edited document outline."""

    model_config = ConfigDict(extra="forbid")
    heading: str = Field(min_length=1, max_length=200)
    purpose: str = Field(default="", max_length=400)


class ColumnIn(BaseModel):
    """One column of an edited table outline."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=300)
    source: str = Field(default="content", max_length=32)


class ApproveRequest(BaseModel):
    """The outline the user approves, with optional edits; table fields apply to tables."""

    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, max_length=300)
    sections: list[SectionIn] | None = Field(default=None, max_length=8)
    columns: list[ColumnIn] | None = Field(default=None, max_length=12)
    row_unit: str | None = Field(default=None, max_length=120)
    multi_rows: bool | None = None


class RewriteRequest(BaseModel):
    """User feedback for rewriting one finished section."""

    model_config = ConfigDict(extra="forbid")
    feedback: str = Field(min_length=3, max_length=1000)


def _service() -> DocumentGenerationService:
    """Build the generation service over a retrieval pipeline tuned for drafting."""
    from app.services.retrieval.factory import build_retrieval_pipeline
    from app.services.retrieval.metadata import MetadataLookupService

    return DocumentGenerationService(
        metadata_service=MetadataLookupService(),
        pipeline=build_retrieval_pipeline(use_viranker=False, per_document_cap=6),
    )


_MEDIA_TYPES = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


def _file_format(row: GeneratedDocument) -> str | None:
    return Path(row.docx_path).suffix.lstrip(".") if row.docx_path else None


def _view(row: GeneratedDocument) -> dict[str, Any]:
    """The JSON view of a generated document returned by every route."""
    return {
        "id": row.id,
        "status": row.status,
        "title": row.title,
        "kind": (row.outline or {}).get("kind", "document"),
        "file_format": _file_format(row),
        "template_key": row.template_key,
        "outline": row.outline,
        "sections": row.sections,
        "citations": row.citations,
        "markdown": row.markdown,
        "has_docx": bool(row.docx_path),
        "error": row.error,
    }


async def _owned(session: AsyncSession, user_id: str, doc_id: str) -> GeneratedDocument:
    """Load the caller's generated document, else answer 404."""
    try:
        return await DocumentGenerationService.get_owned(session, user_id, doc_id)
    except DocumentNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, DOCUMENT_NOT_FOUND) from None


@router.get("/images/{key}", summary="An image of an ingested document")
async def document_image(
    key: str,
    user_id: str = Depends(get_current_user_id),
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
) -> FileResponse:
    """Serve an extracted image only when an active document the user can read refers to it."""
    path = image_file(key)
    requester = retrieval_requester_id(user_id)
    owner = Document.user_id.is_(None)
    if requester is not None:
        owner = or_(owner, Document.user_id == requester)
    visible = None
    if path is not None:
        visible = (
            await session.execute(
                select(DocumentChunk.id)
                .join(Document, Document.id == DocumentChunk.document_id)
                .where(
                    Document.is_active,
                    owner,
                    DocumentChunk.content_raw.contains(f"(image:{key})"),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
    if path is None or visible is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Không tìm thấy hình ảnh.")
    return FileResponse(
        path,
        media_type=MEDIA_TYPES[path.suffix.lstrip(".")],
        headers={"Cache-Control": "private, max-age=86400"},
    )


@router.get("", summary="Generated documents of the current user (newest first)")
async def list_documents(
    user_id: str = Depends(get_current_user_id),
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
) -> list[dict[str, Any]]:
    """List the caller's 50 newest generated documents."""
    rows = (
        await session.execute(
            select(GeneratedDocument)
            .where(GeneratedDocument.user_id == user_id)
            .order_by(GeneratedDocument.created_at.desc())
            .limit(50)
        )
    ).scalars()
    return [
        {
            "id": r.id,
            "title": r.title,
            "status": r.status,
            "template_key": r.template_key,
            "kind": (r.outline or {}).get("kind", "document"),
            "has_docx": bool(r.docx_path),
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


@router.post("/outline", summary="Propose an outline and source documents for a request")
async def create_outline(
    body: OutlineRequest,
    user_id: str = Depends(get_current_user_id),
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
) -> dict[str, Any]:
    """Propose an outline for the request; a conversation id must be the caller's own.

    An unknown or foreign conversation id answers 404 instead of linking the
    document to someone else's thread (or failing on the foreign key).
    """
    if body.conversation_id is not None:
        conversation = await session.get(Conversation, body.conversation_id)
        if conversation is None or conversation.user_id != user_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, CONVERSATION_NOT_FOUND)
    row = await _service().create_outline(
        session,
        user_id=user_id,
        requester_id=retrieval_requester_id(user_id),
        request=body.request,
        conversation_id=body.conversation_id,
    )
    await session.commit()
    return {**_view(row), "message": outline_message(row)}


@router.post("/{doc_id}/approve", summary="Approve (optionally edited) outline and write")
async def approve(
    doc_id: str,
    body: ApproveRequest,
    user_id: str = Depends(get_current_user_id),
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
) -> dict[str, Any]:
    """Write the document from the approved (optionally edited) outline."""
    await _owned(session, user_id, doc_id)
    row = await _service().approve_and_write(
        session,
        user_id=user_id,
        requester_id=retrieval_requester_id(user_id),
        doc_id=doc_id,
        sections=[s.model_dump() for s in body.sections] if body.sections else None,
        title=body.title,
        columns=[c.model_dump() for c in body.columns] if body.columns else None,
        row_unit=body.row_unit,
        multi_rows=body.multi_rows,
    )
    await session.commit()
    return _view(row)


@router.post(
    "/{doc_id}/sections/{index}/rewrite",
    summary="Rewrite one section of a finished document following feedback",
)
async def rewrite_section(
    doc_id: str,
    index: int,
    body: RewriteRequest,
    user_id: str = Depends(get_current_user_id),
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
) -> dict[str, Any]:
    """Rewrite one section following feedback; 404 for a bad index, 409 when not finished."""
    owned = await _owned(session, user_id, doc_id)
    try:
        if (owned.outline or {}).get("recording_id"):
            row = await RecordingReportWriter().rewrite_section(
                session, owned, index, body.feedback.strip()
            )
            await session.commit()
            return _view(row)
        row = await _service().rewrite_section(
            session,
            user_id=user_id,
            requester_id=retrieval_requester_id(user_id),
            doc_id=doc_id,
            index=index,
            feedback=body.feedback.strip(),
        )
    except IndexError:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, "Không tìm thấy phần này của tài liệu."
        ) from None
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    await session.commit()
    return _view(row)


@router.get("/{doc_id}", summary="Generated document (outline / Markdown / status)")
async def get_document(
    doc_id: str,
    user_id: str = Depends(get_current_user_id),
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
) -> dict[str, Any]:
    """Return one of the caller's generated documents: outline, Markdown and status."""
    return _view(await _owned(session, user_id, doc_id))


@router.get("/{doc_id}/download", summary="Download the generated .docx / .xlsx")
async def download(
    doc_id: str,
    user_id: str = Depends(get_current_user_id),
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
) -> FileResponse:
    """Download the generated file, served only from the generated-docs directory."""
    row = await _owned(session, user_id, doc_id)
    path = Path(row.docx_path or "")
    base = generated_docs_dir().resolve()
    if not row.docx_path or not path.resolve().is_relative_to(base) or not path.exists():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Tệp chưa sẵn sàng để tải về.")
    safe_title = "".join(ch for ch in row.title if ch.isalnum() or ch in " -_").strip()[:80]
    suffix = path.suffix.lower()
    return FileResponse(
        path,
        media_type=_MEDIA_TYPES.get(suffix, "application/octet-stream"),
        filename=f"{safe_title or 'tai-lieu'}{suffix}",
    )
