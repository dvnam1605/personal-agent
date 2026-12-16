"""Natural-language query orchestration for the HTTP `/query` path.

FastTriage still chooses the route. Execution here uses live Calendar / Gmail /
retrieval services instead of the unwired default harness dispatcher.
Mutations never hit Google directly: they become approval requests.
The class is the last link of a mixin chain (see base.py): follow-ups,
knowledge, commands, specialists, streaming. Chat commands and routed requests run
through the same helpers as the SSE path (``_handle_command``, ``_dispatch_routed``).
"""

from __future__ import annotations

import logging
import time
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.declarations import KNOWLEDGE_RESEARCH_AGENT_NAME
from app.core.request_metrics import start_request_metrics
from app.core.tracing import traced
from app.domain.enums import RouteType, RunStatus
from app.domain.errors import (
    AuthenticationError,
    ExternalServiceError,
    PermissionDeniedError,
    ValidationError,
)
from app.domain.models.routing.route import RouteDecision
from app.services.platform.run_persistence import RunPersistenceService
from app.services.routing.approval_safety import remember_user_words

from .conversation_memory import load_memory, remember_turn
from .followup import (
    FOLLOWUP_PATTERNS,
    answer_anchor,
    condense_query_with_history,
    is_followup_query,
    standalone_followup,
)
from .mail.email_synthesis import (
    compose_email_draft,
    fallback_summarize_emails,
    summarize_emails,
)
from .models import (
    GOOGLE_CONNECT_HINT,
    QueryResult,
    QueryRouteInfo,
    route_info,
)
from .parsing import (
    blocked_message,
    build_gmail_search_query,
    calendar_mutation_kind,
    infer_calendar_window,
    infer_event_summary,
    infer_past_calendar_window,
    is_communication_draft,
    is_communication_mutation,
    parse_event_times,
    retrieval_requester_id,
)
from .specialists import fixed_reply
from .streaming import StreamMixin

logger = logging.getLogger(__name__)


class QueryOrchestrator(StreamMixin):
    """Triage a natural-language query and execute the matching live specialist."""

    @traced("query")
    async def handle(
        self,
        session: AsyncSession,
        user_id: str,
        query: str,
        *,
        correlation_id: str | None = None,
        conversation_id: str | None = None,
    ) -> QueryResult:
        """Persist a run, execute the routed specialist, and return a QueryResult."""
        started = time.perf_counter()
        metrics = start_request_metrics()
        try:
            return await self._handle_measured(
                session,
                user_id,
                query,
                started,
                correlation_id=correlation_id,
                conversation_id=conversation_id,
            )
        finally:
            measured = {
                "total_seconds": round(time.perf_counter() - started, 3),
                **metrics.snapshot(),
            }
            logger.info("request_metrics path=json %s", measured)

    async def _handle_measured(
        self,
        session: AsyncSession,
        user_id: str,
        query: str,
        started: float,
        *,
        correlation_id: str | None,
        conversation_id: str | None,
    ) -> QueryResult:
        """The body of ``handle``; ``started`` is when the request arrived."""
        resume = await self._resume_pending(session, conversation_id, user_id, query)
        resumed = resume.query != query
        query = resume.query
        history = await self._load_conversation_history(session, conversation_id, user_id)
        remember_user_words(query, history)
        await load_memory(session, conversation_id, user_id)
        # A resumed request is complete on its own; it must not be re-read as a follow-up.
        effective_query, decision, anchor = await self._triage_in_context(
            query, None if resumed else history
        )
        await self._set_followup_scope(session, conversation_id, user_id, anchor)
        await self.ensure_user(session, user_id)
        run_id = self._new_run_id()
        run_fields: dict[str, Any] = {
            "run_id": run_id,
            "user_id": user_id,
            "request": query,
            "route_type": decision.route_type.value,
            "domains": [domain.value for domain in decision.domains],
            "complexity": decision.complexity.value,
            "correlation_id": correlation_id or run_id,
            "workflow_name": decision.target_workflow_id,
            "active_skill": decision.target_agent,
            "goal": query,
        }
        await RunPersistenceService.create_run(session, **run_fields)
        if resume.message is not None:
            await self._complete(session, run_id, started, status=RunStatus.COMPLETED)
            return QueryResult(
                run_id=run_id,
                status="completed",
                message=resume.message,
                route=route_info(decision),
            )

        try:
            result = await self._handle_command(
                session, user_id, query, effective_query, run_id, decision, conversation_id
            )
            if result is None:
                result = await self._dispatch(
                    session,
                    user_id,
                    effective_query,
                    run_id,
                    decision,
                    conversation_history=history,
                )
        except (
            AuthenticationError,
            ExternalServiceError,
            PermissionDeniedError,
            ValidationError,
        ) as exc:
            await self._complete(session, run_id, started, status=RunStatus.COMPLETED)
            return QueryResult(
                run_id=run_id,
                status="blocked",
                message=blocked_message(exc),
                route=route_info(decision),
                data={"error_code": exc.code},
            )
        except Exception:  # noqa: BLE001 - record FAILED then let FastAPI's 500 handler run
            await self._record_unfinished(
                session,
                run_fields,
                started,
                status=RunStatus.FAILED,
                error_summary="Query execution failed.",
            )
            raise

        await self._remember_pending(session, conversation_id, user_id, result)
        if result.status == "completed":
            await remember_turn(
                session,
                conversation_id,
                user_id,
                domains=[domain.value for domain in decision.domains],
                answer=result.message or "",
                data=result.data,
            )
        if result.status != "needs_approval":
            await self._complete(session, run_id, started, status=RunStatus.COMPLETED)
        return result

    async def _dispatch(
        self,
        session: AsyncSession,
        user_id: str,
        query: str,
        run_id: str,
        decision: RouteDecision,
        conversation_history: list[dict[str, str]] | None = None,
    ) -> QueryResult:
        """Answer a routed request: canned replies, knowledge (web on a miss), then the rest."""
        route = route_info(decision)
        fixed = fixed_reply(decision.route_type)
        if fixed is not None:
            status, message = fixed
            return QueryResult(run_id=run_id, status=status, message=message, route=route)
        if (
            decision.route_type is RouteType.DIRECT_SPECIALIST
            and decision.target_agent == KNOWLEDGE_RESEARCH_AGENT_NAME
        ):
            answer = await self._handle_knowledge(
                user_id,
                query,
                run_id,
                route,
                conversation_history=conversation_history,
                session=session,
            )
            return await self._with_web_fallback(query, answer)
        return await self._dispatch_routed(session, user_id, query, run_id, decision, route)


__all__ = [
    "FOLLOWUP_PATTERNS",
    "GOOGLE_CONNECT_HINT",
    "QueryOrchestrator",
    "QueryResult",
    "QueryRouteInfo",
    "answer_anchor",
    "build_gmail_search_query",
    "calendar_mutation_kind",
    "compose_email_draft",
    "condense_query_with_history",
    "fallback_summarize_emails",
    "infer_calendar_window",
    "infer_event_summary",
    "infer_past_calendar_window",
    "is_communication_draft",
    "is_communication_mutation",
    "is_followup_query",
    "parse_event_times",
    "retrieval_requester_id",
    "route_info",
    "standalone_followup",
    "summarize_emails",
]
