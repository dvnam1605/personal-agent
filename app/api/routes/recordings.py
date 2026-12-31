"""Recordings: upload in pieces, follow the transcription, correct it, summarise and report."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import FileResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_current_user_id
from app.core.config import settings
from app.domain.errors import AppError, ExternalServiceError, NotFoundError
from app.infrastructure.db.models import Recording
from app.infrastructure.db.session import get_db_session
from app.services.recordings import RecordingStore, audio_path, recordings_available
from app.services.recordings.report import RecordingReportWriter
from app.services.recordings.store import MAX_NAME_CHARS, MAX_TURN_CHARS, NO_AUDIO, PLAYABLE
from app.services.recordings.summary import write_summary
from app.services.recordings.transcript import speaker_label, with_names
from app.services.speech.diarization import MAX_SPEAKERS

router = APIRouter(prefix="/recordings", tags=["recordings"])

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Speaker = Annotated[int, Field(ge=0, le=99)]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateRequest(_Body):
    """A new recording; ``recorded_at`` is now for a live one, the file's date for an upload."""

    title: Title
    recorded_at: AwareDatetime


class ProcessRequest(_Body):
    """How many people speak: 0 lets the model find out."""

    speakers: int = Field(default=0, ge=0, le=MAX_SPEAKERS)


class UpdateRequest(_Body):
    """New title, date or speaker names; an empty name goes back to "Người N"."""

    title: Title | None = None
    recorded_at: AwareDatetime | None = None
    names: dict[Speaker, Annotated[str, Field(max_length=MAX_NAME_CHARS)]] | None = None


class TurnRequest(_Body):
    """A correction of one turn."""

    text: str | None = Field(default=None, min_length=1, max_length=MAX_TURN_CHARS)
    speaker: Speaker | None = None


class MergeRequest(_Body):
    """Two speaker numbers that are the same person."""

    source: Speaker
    into: Speaker


class ReportRequest(_Body):
    """Which report to write, with optional wishes ("tập trung vào ngân sách")."""

    kind: Literal["meeting_minutes", "conversation_report"]
    wishes: str = Field(default="", max_length=500)


class RecordingSummary(BaseModel):
    """One recording in the list."""

    id: str
    title: str
    recorded_at: datetime
    status: str
    percent: int
    step: str | None
    error: str | None
    seconds: float | None


class RecordingDetail(RecordingSummary):
    """A recording with its conversation and summary."""

    has_audio: bool
    can_process: bool
    separated: bool
    speakers_wanted: int
    turns: list[dict[str, Any]]
    speakers: dict[int, str]
    summary: dict[str, Any] | None
    summary_stale: bool


class RecordingList(BaseModel):
    """The caller's recordings and the limits of this server."""

    available: bool
    max_minutes: int
    max_bytes: int
    audio_retention_days: int
    items: list[RecordingSummary]


class UploadProgress(BaseModel):
    """Bytes received so far, which is where the next piece starts."""

    size: int


class ReportCreated(BaseModel):
    """The document to open in the documents workspace."""

    document_id: str
    title: str


def _summary(row: Recording) -> dict[str, Any]:
    return {name: getattr(row, name) for name in RecordingSummary.model_fields}


def _detail(row: Recording) -> RecordingDetail:
    speakers = sorted({int(turn["speaker"]) for turn in row.turns})
    path = audio_path(row)
    return RecordingDetail(
        **_summary(row),
        has_audio=path is not None and path.suffix == PLAYABLE,
        can_process=path is not None and row.status not in {"queued", "processing"},
        separated=row.separated,
        speakers_wanted=row.speakers_wanted,
        turns=row.turns,
        speakers={speaker: speaker_label(row.names, speaker) for speaker in speakers},
        summary=with_names(row.summary, row.names),
        summary_stale=row.summary_stale,
    )


async def _owned(
    recording_id: str,
    user_id: str = Depends(get_current_user_id),
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
) -> Recording:
    """The caller's recording, or 404."""
    return await RecordingStore.get(session, user_id, recording_id)


def get_report_writer() -> RecordingReportWriter:
    """Dependency seam for the report writer."""
    return RecordingReportWriter()


@router.get("", response_model=RecordingList)
async def list_recordings(
    user_id: str = Depends(get_current_user_id),
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
) -> RecordingList:
    """The caller's newest recordings."""
    limits = settings.recording
    return RecordingList(
        available=recordings_available(),
        max_minutes=limits.max_minutes,
        max_bytes=limits.max_bytes,
        audio_retention_days=limits.audio_retention_days,
        items=[
            RecordingSummary(**_summary(row))
            for row in await RecordingStore.list_for_user(session, user_id)
        ],
    )


@router.post("", response_model=RecordingDetail, status_code=status.HTTP_201_CREATED)
async def create_recording(
    body: CreateRequest,
    user_id: str = Depends(get_current_user_id),
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
) -> RecordingDetail:
    """Start a recording; its audio follows in pieces."""
    if not recordings_available():
        raise AppError(
            "Máy chủ chưa bật phần ghi âm.", code="RECORDINGS_UNAVAILABLE", status_code=503
        )
    recording = await RecordingStore.create(session, user_id, body.title, body.recorded_at)
    # Committed before answering: the first piece of audio follows at once.
    await session.commit()
    return _detail(recording)


@router.put("/{recording_id}/audio", response_model=UploadProgress)
async def append_audio(
    request: Request,
    offset: int = Query(ge=0),
    recording: Recording = Depends(_owned),  # noqa: B008
) -> UploadProgress:
    """Add the raw body to the audio at ``offset``; a live recording sends one every few seconds."""
    size = await RecordingStore.append_audio(recording, offset, request.stream())
    return UploadProgress(size=size)


@router.post("/{recording_id}/process", response_model=RecordingDetail)
async def process_recording(
    body: ProcessRequest,
    recording: Recording = Depends(_owned),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
) -> RecordingDetail:
    """Queue the recording; also tries again or splits again with another number of speakers."""
    await RecordingStore.enqueue(session, recording, body.speakers)
    await session.commit()
    return _detail(recording)


@router.get("/{recording_id}", response_model=RecordingDetail)
async def get_recording(
    recording: Recording = Depends(_owned),  # noqa: B008
) -> RecordingDetail:
    """One recording with its conversation and summary."""
    return _detail(recording)


@router.get("/{recording_id}/audio")
async def get_audio(recording: Recording = Depends(_owned)) -> FileResponse:  # noqa: B008
    """The audio, while it is kept."""
    path = audio_path(recording)
    if path is None or path.suffix != PLAYABLE:
        raise NotFoundError(NO_AUDIO)
    return FileResponse(path, media_type="audio/mp4", headers={"Cache-Control": "private"})


@router.patch("/{recording_id}", response_model=RecordingDetail)
async def update_recording(
    body: UpdateRequest,
    recording: Recording = Depends(_owned),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
) -> RecordingDetail:
    """Change the title, the date or the speakers' names."""
    await RecordingStore.rename(
        session, recording, title=body.title, recorded_at=body.recorded_at, names=body.names
    )
    await session.commit()
    return _detail(recording)


@router.patch("/{recording_id}/turns/{index}", response_model=RecordingDetail)
async def update_turn(
    index: int,
    body: TurnRequest,
    recording: Recording = Depends(_owned),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
) -> RecordingDetail:
    """Correct the words of a turn or who says it."""
    await RecordingStore.edit_turn(session, recording, index, text=body.text, speaker=body.speaker)
    await session.commit()
    return _detail(recording)


@router.post("/{recording_id}/merge", response_model=RecordingDetail)
async def merge_speakers(
    body: MergeRequest,
    recording: Recording = Depends(_owned),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
) -> RecordingDetail:
    """Join two speakers who are the same person."""
    await RecordingStore.merge_speakers(session, recording, body.source, body.into)
    await session.commit()
    return _detail(recording)


@router.post("/{recording_id}/summary", response_model=RecordingDetail)
async def summarise(
    recording: Recording = Depends(_owned),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
) -> RecordingDetail:
    """Write the summary again from the corrected conversation."""
    if recording.status != "done":
        raise AppError("Bản ghi chưa xử lý xong.", code="CONFLICT", status_code=409)
    summary = await write_summary(recording)
    if summary is None:
        raise ExternalServiceError("Chưa tóm tắt được. Hãy thử lại sau.", service_name="llm")
    recording.summary, recording.summary_stale = summary, False
    await session.commit()
    return _detail(recording)


@router.post("/{recording_id}/reports", response_model=ReportCreated)
async def write_report(
    body: ReportRequest,
    recording: Recording = Depends(_owned),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    writer: RecordingReportWriter = Depends(get_report_writer),  # noqa: B008
) -> ReportCreated:
    """Write a Word report from the conversation; it is kept in the documents workspace."""
    if recording.status != "done":
        raise AppError("Bản ghi chưa xử lý xong.", code="CONFLICT", status_code=409)
    row = await writer.write(session, recording, body.kind, body.wishes.strip())
    await session.commit()
    return ReportCreated(document_id=row.id, title=row.title)


@router.delete("/{recording_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_recording(
    recording: Recording = Depends(_owned),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
) -> None:
    """Delete the audio and the conversation for good; reports already written are kept."""
    await RecordingStore.delete(session, recording)
    await session.commit()
