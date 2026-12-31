"""Owner-bound storage of recordings: the row in the database and the audio on disk."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.settings.paths import resolve_project_path
from app.domain.errors import AppError, NotFoundError, ValidationError
from app.infrastructure.db.models import Recording
from app.services.speech.audio import HEAD_BYTES, container_format

NOT_FOUND = "Không tìm thấy bản ghi."
BUSY = "Bản ghi đang được xử lý, hãy đợi xong rồi thử lại."
NO_AUDIO = "Tệp âm thanh của bản ghi này đã bị xóa."
# One upload request; larger files are sent in several pieces.
MAX_PIECE_BYTES = 16_000_000
MAX_NAME_CHARS = 60
MAX_TURN_CHARS = 5_000
MAX_LISTED = 100
PLAYABLE = ".m4a"


def _conflict(message: str) -> AppError:
    return AppError(message, code="CONFLICT", status_code=409)


def recordings_dir() -> Path:
    """The folder holding the audio, created on first use."""
    folder = resolve_project_path(settings.recording.folder)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def audio_path(recording: Recording) -> Path | None:
    """The audio on disk, or None once it was deleted."""
    if not recording.audio_file:
        return None
    path = recordings_dir() / recording.audio_file
    return path if path.is_file() else None


def _delete_files(recording_id: str) -> None:
    for path in recordings_dir().glob(f"{recording_id}.*"):
        path.unlink(missing_ok=True)


class RecordingStore:
    """Create, read, correct and delete recordings; every call is scoped to the owner."""

    @staticmethod
    async def create(
        session: AsyncSession, user_id: str, title: str, recorded_at: datetime
    ) -> Recording:
        """Start a recording that has no audio yet."""
        recording = Recording(user_id=user_id, title=title, recorded_at=recorded_at)
        session.add(recording)
        await session.flush()
        recording.audio_file = f"{recording.id}.upload"
        await session.flush()
        return recording

    @staticmethod
    async def get(session: AsyncSession, user_id: str, recording_id: str) -> Recording:
        """The caller's recording; another user's id is reported as missing."""
        recording = await session.get(Recording, recording_id)
        if recording is None or recording.user_id != user_id:
            raise NotFoundError(NOT_FOUND)
        return recording

    @staticmethod
    async def list_for_user(session: AsyncSession, user_id: str) -> list[Recording]:
        """The caller's newest recordings."""
        rows = await session.scalars(
            select(Recording)
            .where(Recording.user_id == user_id)
            .order_by(Recording.created_at.desc())
            .limit(MAX_LISTED)
        )
        return list(rows)

    @staticmethod
    async def append_audio(recording: Recording, offset: int, body: AsyncIterator[bytes]) -> int:
        """Add one piece of audio at ``offset`` and return the size received so far.

        A piece that does not start where the file ends is refused with that position, so a
        lost or repeated request can never leave a hole or a duplicate in the audio.
        """
        if recording.status != "uploading":
            raise _conflict("Bản ghi này đã nhận đủ âm thanh.")
        path = recordings_dir() / f"{recording.id}.upload"
        size = path.stat().st_size if path.exists() else 0
        if offset != size:
            raise AppError(
                "Phần âm thanh gửi lên không khớp với phần đã nhận.",
                code="UPLOAD_OFFSET",
                status_code=409,
                details={"size": size},
            )
        piece = bytearray()
        async for chunk in body:
            piece += chunk
            if len(piece) > MAX_PIECE_BYTES or size + len(piece) > settings.recording.max_bytes:
                raise ValidationError("Tệp âm thanh quá lớn.")
        if offset == 0 and piece and container_format(bytes(piece[:HEAD_BYTES])) is None:
            raise ValidationError("Định dạng âm thanh không được hỗ trợ.")

        def write() -> None:
            with path.open("ab") as handle:
                handle.write(piece)

        await asyncio.to_thread(write)
        return size + len(piece)

    @staticmethod
    async def enqueue(session: AsyncSession, recording: Recording, speakers: int) -> None:
        """Queue the recording for transcription; also used to try again or split again."""
        if recording.status in {"queued", "processing"}:
            raise _conflict(BUSY)
        path = audio_path(recording)
        if path is None or path.stat().st_size == 0:
            raise ValidationError(NO_AUDIO if recording.turns else "Bản ghi chưa có âm thanh.")
        recording.status, recording.speakers_wanted = "queued", speakers
        recording.percent, recording.step, recording.error = 0, None, None
        await session.flush()

    @staticmethod
    async def edit_turn(
        session: AsyncSession,
        recording: Recording,
        index: int,
        *,
        text: str | None = None,
        speaker: int | None = None,
    ) -> None:
        """Correct the words of one turn or give it to another speaker."""
        turns = _editable(recording)
        if not 0 <= index < len(turns):
            raise NotFoundError("Không tìm thấy câu này trong bản ghi.")
        changes: dict[str, Any] = {}
        if text is not None:
            changes["text"] = text.strip()[:MAX_TURN_CHARS]
        if speaker is not None:
            changes["speaker"] = speaker
        turns[index] = {**turns[index], **changes}
        recording.turns = turns
        recording.summary_stale = recording.summary is not None
        await session.flush()

    @staticmethod
    async def merge_speakers(
        session: AsyncSession, recording: Recording, source: int, into: int
    ) -> None:
        """Give everything ``source`` says to ``into``: they are the same person."""
        turns = _editable(recording)
        if source == into or not {source, into} <= {turn["speaker"] for turn in turns}:
            raise ValidationError("Chọn hai người nói khác nhau để gộp.")
        recording.turns = [
            {**turn, "speaker": into} if turn["speaker"] == source else turn for turn in turns
        ]
        recording.names = {k: v for k, v in recording.names.items() if k != str(source)}
        recording.speakers_wanted = 0  # the user now decides who is who, not the number given
        recording.summary_stale = recording.summary is not None
        await session.flush()

    @staticmethod
    async def rename(
        session: AsyncSession,
        recording: Recording,
        *,
        title: str | None = None,
        recorded_at: datetime | None = None,
        names: dict[int, str] | None = None,
    ) -> None:
        """Change the title, the date or the names of speakers (an empty name clears it).

        A first name needs no new summary: "Người N" is replaced when the summary is shown.
        """
        if title is not None:
            recording.title = title
        if recorded_at is not None:
            recording.recorded_at = recorded_at
        if names:
            updated = dict(recording.names)
            for speaker, name in names.items():
                before = updated.pop(str(speaker), None)
                cleaned = " ".join(name.split())[:MAX_NAME_CHARS]
                if cleaned:
                    updated[str(speaker)] = cleaned
                if before and before != cleaned and recording.summary is not None:
                    recording.summary_stale = True
            recording.names = updated
        await session.flush()

    @staticmethod
    async def delete(session: AsyncSession, recording: Recording) -> None:
        """Delete the transcript and the audio for good."""
        recording_id = recording.id
        await session.delete(recording)
        await session.flush()
        await asyncio.to_thread(_delete_files, recording_id)

    @staticmethod
    async def purge_audio(session: AsyncSession, now: datetime | None = None) -> int:
        """Delete audio older than the retention time; transcripts are kept."""
        cutoff = (now or datetime.now(UTC)) - timedelta(
            days=settings.recording.audio_retention_days
        )
        expired = list(
            await session.scalars(
                select(Recording.id).where(
                    Recording.created_at < cutoff,
                    Recording.audio_file.is_not(None),
                    Recording.status.not_in(("queued", "processing")),
                )
            )
        )
        if expired:
            await session.execute(
                update(Recording).where(Recording.id.in_(expired)).values(audio_file=None)
            )
        for recording_id in expired:
            await asyncio.to_thread(_delete_files, recording_id)
        return len(expired)


def _editable(recording: Recording) -> list[dict[str, Any]]:
    if recording.status != "done":
        raise _conflict(BUSY if recording.status in {"queued", "processing"} else NOT_FOUND)
    return list(recording.turns)
