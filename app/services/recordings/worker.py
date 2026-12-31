"""Background worker: transcribe queued recordings one at a time, then summarise them."""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.core.settings.paths import PROJECT_ROOT, resolve_project_path
from app.infrastructure.db.models import Notification, Recording
from app.services.proactive.events import NotificationBus, get_notification_bus
from app.services.proactive.formatting import plain
from app.services.proactive.notifications import NotificationService
from app.services.recordings.store import PLAYABLE, RecordingStore, audio_path, recordings_dir
from app.services.recordings.summary import write_summary
from app.services.speech.dialogue import DIALOGUE_FILES, Dialogue

logger = structlog.get_logger(__name__)

READY_KIND = "recording_ready"
POLL_SECONDS = 3.0
PURGE_INTERVAL = timedelta(days=1)
JOB_MODULE = "app.services.speech.job"
FAILED = "Không xử lý được bản ghi này. Hãy thử lại."
TOO_SLOW = "Xử lý bản ghi quá lâu nên đã dừng. Hãy thử lại."


class JobError(RuntimeError):
    """The transcription process failed; the message is safe to show to the user."""


def recordings_available() -> bool:
    """Whether the feature is on and every model file is in place."""
    folder = resolve_project_path(settings.speech.model_dir)
    return settings.recording.enabled and all((folder / name).is_file() for name in DIALOGUE_FILES)


class RecordingWorker:
    """Take the oldest queued recording, run it in its own process and store the result.

    A recording left in "processing" by a restart is queued again. The transcript is saved
    before the summary is asked for, so a failing model gateway never costs the transcript.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        bus: NotificationBus | None = None,
    ) -> None:
        self._sessions = session_factory
        self._bus = bus
        self._last_purge: datetime | None = None

    async def run(self, stop_event: asyncio.Event) -> None:
        """Work through the queue until ``stop_event`` is set."""
        await self._guarded(self._requeue_interrupted())
        while not stop_event.is_set():
            worked = await self._guarded(self.run_once(stop_event))
            await self._guarded(self._purge_if_due())
            if worked:
                continue
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=POLL_SECONDS)
            except TimeoutError:
                continue

    async def run_once(self, stop_event: asyncio.Event) -> bool:
        """Process one queued recording; False when there is none."""
        recording = await self._claim()
        if recording is None:
            return False
        try:
            dialogue = await self._transcribe(recording, stop_event)
            if dialogue is not None:  # None when stopping: the next start queues it again
                await self._finish(recording, dialogue)
        except JobError as exc:
            await self._fail(recording, str(exc))
        except Exception:  # noqa: BLE001 - the user must see a failure instead of an endless wait
            logger.exception("recording_failed", recording_id=recording.id)
            await self._fail(recording, FAILED)
        return True

    async def _fail(self, recording: Recording, reason: str) -> None:
        """Tell why it failed; a conversation from an earlier run stays usable."""
        status = "done" if recording.turns else "failed"
        await self._update(recording.id, status=status, error=reason, step=None)

    async def _guarded(self, step: Any) -> Any:
        """Await one step; a failure is logged and never ends the loop."""
        try:
            return await step
        except Exception:  # noqa: BLE001 - one bad recording or a database outage must not stop the worker
            logger.exception("recording_worker_step_failed")
            await asyncio.sleep(POLL_SECONDS)
            return None

    async def _claim(self) -> Recording | None:
        async with self._sessions() as session:
            recording = await session.scalar(
                select(Recording)
                .where(Recording.status == "queued")
                .order_by(Recording.updated_at)
                .limit(1)
            )
            if recording is None:
                return None
            claimed = await session.execute(
                update(Recording)
                .where(Recording.id == recording.id, Recording.status == "queued")
                .values(status="processing")
                .returning(Recording.id)
            )
            won = claimed.scalar_one_or_none() is not None
            await session.commit()
            return recording if won else None

    async def _transcribe(self, recording: Recording, stop_event: asyncio.Event) -> Dialogue | None:
        """Run the transcription process and follow its progress; None when stopping."""
        source = audio_path(recording)
        if source is None:
            raise JobError("Không còn tệp âm thanh của bản ghi này.")
        folder = recordings_dir()
        result, copy = folder / f"{recording.id}.json", folder / f"{recording.id}.copy{PLAYABLE}"
        arguments = [str(source), str(result), "--speakers", str(recording.speakers_wanted)]
        if source.suffix != PLAYABLE:
            arguments += ["--playback", str(copy)]
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            JOB_MODULE,
            *arguments,
            cwd=PROJECT_ROOT,
            stdout=asyncio.subprocess.PIPE,
        )
        follow = asyncio.create_task(self._follow(recording.id, process))
        stopping = asyncio.create_task(stop_event.wait())
        try:
            await asyncio.wait(
                {follow, stopping},
                timeout=settings.recording.timeout_minutes * 60,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if stop_event.is_set():
                return None
            if not follow.done():
                raise JobError(TOO_SLOW)
            error = follow.result()
            if process.returncode != 0:
                logger.warning(
                    "recording_job_failed", recording_id=recording.id, code=process.returncode
                )
                raise JobError(error or FAILED)
            dialogue = Dialogue.model_validate_json(result.read_text(encoding="utf-8"))
            if copy.is_file():
                copy.replace(folder / f"{recording.id}{PLAYABLE}")
            return dialogue
        finally:
            stopping.cancel()
            if process.returncode is None:
                process.kill()
            await asyncio.gather(follow, stopping, return_exceptions=True)
            result.unlink(missing_ok=True)
            copy.unlink(missing_ok=True)

    async def _follow(self, recording_id: str, process: asyncio.subprocess.Process) -> str | None:
        """Store each progress line; returns the reason when the recording was rejected."""
        assert process.stdout is not None
        error, shown = None, -1
        async for line in process.stdout:
            try:
                update_line = json.loads(line)
            except ValueError:
                # A log line of the pipeline or of a native library; never the transcript.
                logger.info("recording_job_output", line=line.decode("utf-8", "replace")[:300])
                continue
            if not isinstance(update_line, dict):
                continue
            error = update_line.get("error") or error
            percent = update_line.get("percent")
            if isinstance(percent, int) and percent > shown:
                shown = percent
                step = update_line.get("step")
                if not await self._update(recording_id, percent=percent, step=step):
                    process.kill()  # the user deleted the recording
        await process.wait()
        return error

    async def _finish(self, recording: Recording, dialogue: Dialogue) -> None:
        """Store the conversation, then its summary, then tell the user."""
        speakers = {turn.speaker for turn in dialogue.turns}
        recording.turns = [turn.model_dump() for turn in dialogue.turns]
        recording.names = {}
        values: dict[str, Any] = {
            "turns": recording.turns,
            "names": {},
            "seconds": dialogue.seconds,
            "separated": dialogue.separated,
            "summary": None,
            "summary_stale": False,
            "percent": 97,
            "step": "Đang tóm tắt",
        }
        playable = recordings_dir() / f"{recording.id}{PLAYABLE}"
        if playable.is_file():
            values["audio_file"] = playable.name
        if not await self._update(recording.id, **values):
            for path in recordings_dir().glob(f"{recording.id}.*"):
                path.unlink(missing_ok=True)
            return  # deleted meanwhile
        if playable.is_file():  # only now does the row point to the playable copy
            (recordings_dir() / f"{recording.id}.upload").unlink(missing_ok=True)
        summary = await write_summary(recording)
        await self._update(recording.id, status="done", percent=100, step=None, summary=summary)
        minutes = max(1, round(dialogue.seconds / 60))
        await self._notify(
            recording,
            f"Bản ghi dài {minutes} phút, {len(speakers)} người nói. "
            "Mở tab Ghi âm để xem lời thoại và bản tóm tắt.",
        )

    async def _update(self, recording_id: str, **values: Any) -> bool:
        """Write columns of one recording; False when it no longer exists."""
        async with self._sessions() as session:
            result = await session.execute(
                update(Recording)
                .where(Recording.id == recording_id)
                .values(**values, updated_at=datetime.now(UTC))
                .returning(Recording.id)
            )
            found = result.scalar_one_or_none() is not None
            await session.commit()
            return found

    async def _notify(self, recording: Recording, body: str) -> None:
        """Announce the result without quoting the conversation."""
        async with self._sessions() as session:
            notification: Notification | None = await NotificationService.create(
                session,
                user_id=recording.user_id,
                kind=READY_KIND,
                title=f"Đã chép xong: {plain(recording.title)}",
                body=body,
                dedup_key=f"recording:{recording.id}:{datetime.now(UTC).isoformat()}",
                data={"recording_id": recording.id},
            )
            await session.commit()
        if notification is not None:
            await (self._bus or get_notification_bus()).publish(recording.user_id, notification.id)

    async def _requeue_interrupted(self) -> None:
        async with self._sessions() as session:
            await session.execute(
                update(Recording).where(Recording.status == "processing").values(status="queued")
            )
            await session.commit()

    async def _purge_if_due(self) -> None:
        now = datetime.now(UTC)
        if self._last_purge is not None and now - self._last_purge < PURGE_INTERVAL:
            return
        self._last_purge = now
        async with self._sessions() as session:
            purged = await RecordingStore.purge_audio(session, now)
            await session.commit()
        if purged:
            logger.info("recording_audio_purged", count=purged)
