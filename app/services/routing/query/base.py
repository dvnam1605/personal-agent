"""State and run bookkeeping shared by every part of the query orchestrator.

The orchestrator is built as a chain — OrchestratorBase → FollowupMixin →
KnowledgeMixin → MemoryMixin → WebMixin → ClarificationMixin → TaskMixin →
GoalMixin → MinutesMixin → AnalysisMixin → DriveFileMixin → RoutineMixin →
SpecialistMixin → StreamMixin → QueryOrchestrator — so each part sees the attributes
and methods of the parts before it. The command mixins live in ``commands/``, ClarificationMixin in
``mail/``.
"""

from __future__ import annotations

import logging
import time
import uuid
from datetime import UTC, datetime
from typing import Any

import anyio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.enums import RunStatus
from app.infrastructure.db.models import User
from app.services.platform.run_persistence import RunPersistenceService
from app.services.routing.triage import FastTriage

from .models import (
    CalendarFactory,
    ClockFn,
    CommunicationFactory,
    RetrieveFn,
    RunIdFn,
    SummarizeEmailsFn,
)

# Records keep the orchestrator's logger name.
logger = logging.getLogger("app.services.routing.query.orchestrator")


class OrchestratorBase:
    """Injected services and the run lifecycle helpers.

    Every collaborator can be injected (tests and offline evaluation do) and otherwise
    is built lazily from settings: the Google service factories (calendar, mail, tasks,
    Drive), retrieval and its pipeline, the personal-memory factory, the web answerer,
    the draft critic (structural checks plus a model review when an LLM is configured),
    the email composer and the goal planner. ``phrase_structured`` lets one short LLM
    call reword SQL answers whose facts are already verified.
    """

    def __init__(
        self,
        *,
        triage: FastTriage | None = None,
        calendar_for_user: CalendarFactory | None = None,
        communication_for_user: CommunicationFactory | None = None,
        retrieve: RetrieveFn | None = None,
        oauth_service: Any | None = None,
        clock: ClockFn | None = None,
        new_run_id: RunIdFn | None = None,
        summarize_emails_fn: SummarizeEmailsFn | None = None,
        metadata_service: Any | None = None,
        relation_service: Any | None = None,
        phrase_structured: bool = True,
        pipeline: Any | None = None,
        memory_factory: Any | None = None,
        web_answer_service: Any | None = None,
        draft_critic: Any | None = None,
        tasks_for_user: Any | None = None,
        compose_email_fn: Any | None = None,
        goal_planner: Any | None = None,
        drive_for_user: Any | None = None,
        agentic_builder: Any | None = None,
    ) -> None:
        self._metadata_service = metadata_service
        self._relation_service = relation_service
        self._phrase_structured = phrase_structured
        self._document_service: Any | None = None
        self._triage = triage or FastTriage()
        self._calendar_for_user = calendar_for_user
        self._communication_for_user = communication_for_user
        self._retrieve = retrieve
        self._oauth_service = oauth_service
        self._clock = clock or (lambda: datetime.now(UTC))
        self._new_run_id = new_run_id or (lambda: str(uuid.uuid4()))
        self._summarize_emails_fn = summarize_emails_fn
        self._pipeline: Any | None = pipeline
        self._memory_factory = memory_factory
        self._web_answer_service = web_answer_service
        self._draft_critic = draft_critic
        self._tasks_for_user = tasks_for_user
        self._compose_email_fn = compose_email_fn
        self._goal_planner = goal_planner
        self._drive_for_user = drive_for_user
        self._agentic_builder = agentic_builder

    async def _calendar(self, session: AsyncSession, user_id: str) -> Any:
        if self._calendar_for_user is not None:
            return await self._calendar_for_user(session, user_id)
        from app.api.routes.google_auth import google_oauth_service
        from app.services.google.calendar import CalendarService

        oauth = self._oauth_service or google_oauth_service
        return await CalendarService.for_user(oauth, session, user_id)

    async def _communication(self, session: AsyncSession, user_id: str) -> Any:
        if self._communication_for_user is not None:
            return await self._communication_for_user(session, user_id)
        from app.api.routes.google_auth import google_oauth_service
        from app.integrations.google_gmail import GMAIL_MODIFY_SCOPE
        from app.services.google.communication import CommunicationService

        oauth = self._oauth_service or google_oauth_service
        client = await oauth.create_client(
            session,
            user_id,
            required_scopes=[GMAIL_MODIFY_SCOPE],
        )
        return CommunicationService.from_client(client)

    @staticmethod
    async def ensure_user(session: AsyncSession, user_id: str) -> None:
        """Create a placeholder user row for ``user_id`` when none exists yet.

        Runs reference the user by foreign key, so callers that persist a run for a
        user known only from a token make sure the row exists first.
        """
        if await session.get(User, user_id) is not None:
            return
        collision = await session.scalar(
            select(User.id).where(User.email == f"{user_id}@users.local")
        )
        email = (
            f"{user_id}@users.local"
            if collision is None
            else f"{user_id}-{uuid.uuid4().hex[:8]}@users.local"
        )
        session.add(User(id=user_id, email=email))
        await session.flush()

    @staticmethod
    async def _complete(
        session: AsyncSession,
        run_id: str,
        started: float,
        *,
        status: RunStatus,
        error_summary: str | None = None,
    ) -> None:
        latency_ms = (time.perf_counter() - started) * 1000.0
        await RunPersistenceService.complete_run(
            session, run_id, status, latency_ms, error_summary=error_summary
        )

    async def _record_unfinished(
        self,
        session: AsyncSession,
        run_fields: dict[str, Any],
        started: float,
        *,
        status: RunStatus,
        error_summary: str | None = None,
    ) -> None:
        """Record a run that failed or was cancelled, without its half-done work.

        The request's transaction is rolled back, so nothing it left half made (an
        approval, a note) survives; the run row is written again with its final status
        and committed, so the audit trail keeps exactly the requests that went wrong.
        Shielded from cancellation: a client that went away still gets its run recorded.
        """
        with anyio.CancelScope(shield=True):
            try:
                await session.rollback()
                await self.ensure_user(session, run_fields["user_id"])
                await RunPersistenceService.create_run(session, **run_fields)
                await self._complete(
                    session,
                    run_fields["run_id"],
                    started,
                    status=status,
                    error_summary=error_summary,
                )
                await session.commit()
            except Exception:  # noqa: BLE001 - recording a failure must not mask the failure
                logger.warning("run_unfinished_record_failed", exc_info=True)
