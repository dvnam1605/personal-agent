"""Unit tests for recordings: upload in pieces, corrections, the queue and retention."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.domain.errors import AppError, NotFoundError, ValidationError
from app.infrastructure.db.models import Notification, Recording
from app.services.proactive.events import InMemoryNotificationBus
from app.services.recordings import worker as worker_module
from app.services.recordings.spoken_numbers import spoken_values
from app.services.recordings.store import RecordingStore, audio_path
from app.services.recordings.transcript import conversation_text, speaker_labels, with_names
from app.services.recordings.worker import FAILED, TOO_SLOW, RecordingWorker

from .conftest import RECORDED, TURNS

OGG = b"OggS" + b"\x00" * 60
RESULT = '{"seconds": 90, "turns": [{"start": 0, "end": 2, "speaker": 0, "text": "Chào."}]}'


async def body(*pieces: bytes) -> AsyncIterator[bytes]:
    for piece in pieces:
        yield piece


async def test_audio_arrives_in_pieces_without_holes_or_repeats(session: AsyncSession) -> None:
    recording = await RecordingStore.create(session, "user_a", "Ghi thử", RECORDED)
    assert await RecordingStore.append_audio(recording, 0, body(OGG[:40], OGG[40:])) == 64
    assert await RecordingStore.append_audio(recording, 64, body(b"abc")) == 67
    for wrong in (0, 64, 80):
        with pytest.raises(AppError) as refused:
            await RecordingStore.append_audio(recording, wrong, body(b"abc"))
        assert refused.value.status_code == 409 and refused.value.details == {"size": 67}
    path = audio_path(recording)
    assert path is not None and path.read_bytes() == OGG + b"abc"
    await RecordingStore.enqueue(session, recording, 2)
    assert (recording.status, recording.speakers_wanted) == ("queued", 2)
    with pytest.raises(AppError, match="đã nhận đủ"):
        await RecordingStore.append_audio(recording, 67, body(b"x"))
    with pytest.raises(AppError, match="đang được xử lý"):
        await RecordingStore.enqueue(session, recording, 0)


async def test_wrong_or_oversized_audio_is_refused(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    recording = await RecordingStore.create(session, "user_a", "Ghi thử", RECORDED)
    with pytest.raises(ValidationError, match="không được hỗ trợ"):
        await RecordingStore.append_audio(recording, 0, body(b"#EXTM3U\nfile:///etc/passwd"))
    with pytest.raises(ValidationError, match="chưa có âm thanh"):
        await RecordingStore.enqueue(session, recording, 0)
    monkeypatch.setattr(settings.recording, "max_bytes", 50)
    with pytest.raises(ValidationError, match="quá lớn"):
        await RecordingStore.append_audio(recording, 0, body(OGG))


async def test_only_the_owner_reaches_a_recording(session: AsyncSession, done: Recording) -> None:
    assert (await RecordingStore.get(session, "user_a", "rec1")) is done
    for user, recording_id in (("user_b", "rec1"), ("user_a", "missing")):
        with pytest.raises(NotFoundError):
            await RecordingStore.get(session, user, recording_id)
    assert await RecordingStore.list_for_user(session, "user_b") == []


async def test_corrections_mark_the_summary_out_of_date(
    session: AsyncSession, done: Recording
) -> None:
    await RecordingStore.rename(session, done, names={1: "  Chị   Hoa ", 0: ""})
    assert done.names == {"1": "Chị Hoa"} and not done.summary_stale
    assert with_names(done.summary, done.names)["summary"] == "Chị Hoa gửi báo giá."
    await RecordingStore.rename(session, done, title="Họp quý", names={1: "Chị Hà"})
    assert done.title == "Họp quý" and done.summary_stale

    done.summary_stale = False
    await RecordingStore.edit_turn(session, done, 3, text=" Đồng ý nhé. ", speaker=0)
    assert done.turns[3] == {**TURNS[3], "text": "Đồng ý nhé.", "speaker": 0} and done.summary_stale
    with pytest.raises(NotFoundError):
        await RecordingStore.edit_turn(session, done, 9, text="x")

    done.speakers_wanted = 3
    await RecordingStore.merge_speakers(session, done, 1, 0)
    assert {turn["speaker"] for turn in done.turns} == {0} and done.names == {}
    assert done.speakers_wanted == 0
    with pytest.raises(ValidationError):
        await RecordingStore.merge_speakers(session, done, 1, 0)


async def test_old_audio_is_purged_and_deleting_removes_everything(
    session: AsyncSession, done: Recording, audio_folder: Path
) -> None:
    assert await RecordingStore.purge_audio(session) == 0
    later = datetime.now(UTC) + timedelta(days=settings.recording.audio_retention_days + 1)
    assert await RecordingStore.purge_audio(session, later) == 1
    await session.refresh(done)
    assert audio_path(done) is None and len(done.turns) == 4
    assert not list(audio_folder.iterdir())
    (audio_folder / "rec1.upload").write_bytes(b"x")
    await RecordingStore.delete(session, done)
    assert not list(audio_folder.iterdir())
    assert await session.scalar(select(Recording)) is None


def test_conversation_joins_neighbouring_turns_of_one_speaker() -> None:
    text = conversation_text(TURNS, {"1": "Hoa"})
    assert text.splitlines() == [
        "Người 1: Ngân sách quý một là năm trăm triệu.",
        "Hoa: Tôi gửi báo giá trước ngày hai mươi lăm. Anh Nam duyệt nhé.",
        "Người 3: Đồng ý.",
    ]
    assert speaker_labels(TURNS, {"1": "Hoa"}) == ["Người 1", "Hoa", "Người 3"]
    assert with_names(["Người 1 và Người 10"], {"0": "An"}) == ["An và Người 10"]


@pytest.mark.parametrize(
    ("said", "value"),
    [
        ("hai mươi lăm phần trăm", 25),
        ("hai lăm", 25),
        ("một triệu rưỡi", 1_500_000),
        ("một trăm linh năm", 105),
        ("một trăm hai", 120),
        ("hai nghìn không trăm hai mươi sáu", 2026),
        ("năm hai không hai sáu", 2026),
        ("hai tỷ ba trăm triệu", 2_300_000_000),
        ("từ ba mươi mốt đến bốn mươi", 31),
    ],
)
def test_spoken_numbers_are_understood(said: str, value: int) -> None:
    assert value in spoken_values(said)
    assert 77 not in spoken_values(said)


@pytest.fixture
def job(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """Replace the transcription module by a script; returns a function that sets its body."""
    monkeypatch.setattr(worker_module, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(worker_module, "JOB_MODULE", "fake_job")

    def write(code: str) -> None:
        (tmp_path / "fake_job.py").write_text(
            f"import json, sys, time\nfrom pathlib import Path\n{code}\n", encoding="utf-8"
        )

    return write


@pytest.fixture
async def queued(session: AsyncSession) -> Recording:
    recording = await RecordingStore.create(session, "user_a", "Họp [tuần](x)", RECORDED)
    await RecordingStore.append_audio(recording, 0, body(OGG))
    await RecordingStore.enqueue(session, recording, 3)
    await session.commit()
    return recording


WRITE_RESULT = (
    "print('native library says hi', flush=True)\n"
    'print(\'{"percent": 40, "step": "x"}\', flush=True)\n'
    f"Path(sys.argv[2]).write_text('''{RESULT}''', encoding='utf-8')\n"
)


async def test_worker_stores_the_conversation_summary_and_notification(
    sessions: async_sessionmaker[AsyncSession],
    session: AsyncSession,
    queued: Recording,
    job: Any,
    monkeypatch: pytest.MonkeyPatch,
    audio_folder: Path,
) -> None:
    job(
        "assert sys.argv[3:5] == ['--speakers', '3']\n"
        "Path(sys.argv[sys.argv.index('--playback') + 1]).write_bytes(b'copy')\n" + WRITE_RESULT
    )
    summary = {"summary": "Chào nhau.", "decisions": [], "action_items": []}

    async def summarise(recording: Recording) -> dict[str, Any]:
        assert recording.turns[0]["text"] == "Chào."
        return summary

    monkeypatch.setattr(worker_module, "write_summary", summarise)
    bus = InMemoryNotificationBus()
    async with bus.subscribe("user_a") as announced:
        worker = RecordingWorker(sessions, bus)
        assert await worker.run_once(asyncio.Event())
        assert not await worker.run_once(asyncio.Event())
        notification = await session.get(Notification, announced.get_nowait())
    await session.refresh(queued)
    assert (queued.status, queued.percent, queued.step) == ("done", 100, None)
    assert queued.summary == summary and queued.seconds == 90
    assert [p.name for p in audio_folder.iterdir()] == [f"{queued.id}.m4a"] == [queued.audio_file]
    assert notification is not None and notification.data == {"recording_id": queued.id}
    assert "Chào" not in notification.body and "2 phút, 1 người nói" in notification.body


@pytest.mark.parametrize(
    ("code", "message"),
    [
        ("print(json.dumps({'error': 'Không nghe rõ.'})); sys.exit(2)", "Không nghe rõ."),
        ("sys.exit(139)", FAILED),
        ("pass", FAILED),  # ended well but wrote nothing
        ("time.sleep(30)", TOO_SLOW),
    ],
)
async def test_worker_reports_a_failed_job_and_keeps_the_audio(
    sessions: async_sessionmaker[AsyncSession],
    session: AsyncSession,
    queued: Recording,
    job: Any,
    monkeypatch: pytest.MonkeyPatch,
    code: str,
    message: str,
) -> None:
    job(code)
    if message == TOO_SLOW:
        monkeypatch.setattr(settings.recording, "timeout_minutes", 0.01)
    await RecordingWorker(sessions, InMemoryNotificationBus()).run_once(asyncio.Event())
    await session.refresh(queued)
    assert (queued.status, queued.error) == ("failed", message)
    await RecordingStore.enqueue(session, queued, 0)  # the audio is still there to try again


async def test_a_failed_second_run_keeps_the_conversation(
    sessions: async_sessionmaker[AsyncSession], session: AsyncSession, done: Recording, job: Any
) -> None:
    await RecordingStore.enqueue(session, done, 2)
    await session.commit()
    job("sys.exit(1)")
    await RecordingWorker(sessions, InMemoryNotificationBus()).run_once(asyncio.Event())
    await session.refresh(done)
    assert (done.status, done.error, len(done.turns)) == ("done", FAILED, 4)


async def test_worker_leaves_no_files_when_the_recording_was_deleted_meanwhile(
    sessions: async_sessionmaker[AsyncSession], queued: Recording, job: Any, audio_folder: Path
) -> None:
    job(WRITE_RESULT)
    worker = RecordingWorker(sessions, InMemoryNotificationBus())
    claimed = await worker._claim()
    assert claimed is not None
    async with sessions() as other:
        await RecordingStore.delete(other, await RecordingStore.get(other, "user_a", claimed.id))
        (audio_folder / f"{claimed.id}.upload").write_bytes(OGG)  # still open in the process
        await other.commit()
    with pytest.raises(worker_module.JobError):
        await worker._transcribe(claimed, asyncio.Event())
    await worker._finish(claimed, worker_module.Dialogue.model_validate_json(RESULT))
    assert not list(audio_folder.iterdir())


async def test_worker_stops_at_once_and_resumes_after_a_restart(
    sessions: async_sessionmaker[AsyncSession],
    session: AsyncSession,
    queued: Recording,
    job: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job("time.sleep(30)")
    stop = asyncio.Event()
    running = asyncio.create_task(RecordingWorker(sessions, InMemoryNotificationBus()).run(stop))
    for _ in range(100):
        await asyncio.sleep(0.02)
        await session.refresh(queued)
        if queued.status == "processing":
            break
    stop.set()
    await asyncio.wait_for(running, timeout=10)
    await session.refresh(queued)
    assert queued.status == "processing"

    job(WRITE_RESULT)

    async def no_summary(_recording: Recording) -> None:
        stop.set()

    monkeypatch.setattr(worker_module, "write_summary", no_summary)
    stop.clear()
    await asyncio.wait_for(
        RecordingWorker(sessions, InMemoryNotificationBus()).run(stop), timeout=30
    )
    await session.refresh(queued)
    assert (queued.status, queued.summary) == ("done", None)


def test_available_needs_every_model(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(settings.speech, "model_dir", str(tmp_path))
    assert not worker_module.recordings_available()
    for name in worker_module.DIALOGUE_FILES:
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).touch()
    assert worker_module.recordings_available()
    monkeypatch.setattr(settings.recording, "enabled", False)
    assert not worker_module.recordings_available()
