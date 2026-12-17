"""Server-sent-event streaming of a query's answer.

The stream mirrors ``QueryOrchestrator.handle``: the run is persisted, the routed
specialist runs, and tokens, citations and a final ``done`` event (with timing
metrics) are emitted as SSE frames before the run status is finalised.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import AsyncGenerator, Callable, Coroutine
from typing import Any, TypeVar

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.declarations import COMMUNICATION_AGENT_NAME, KNOWLEDGE_RESEARCH_AGENT_NAME
from app.core.live_tokens import status_sink, token_sink
from app.core.request_metrics import stage, start_request_metrics
from app.core.warmup import is_warm
from app.domain.enums import RouteType, RunStatus
from app.domain.errors import (
    AuthenticationError,
    ExternalServiceError,
    PermissionDeniedError,
    ValidationError,
)
from app.services.platform.run_persistence import RunPersistenceService
from app.services.retrieval.answer.numbering import renumber
from app.services.routing.approval_safety import remember_user_words

from .conversation_memory import load_memory, remember_turn
from .mail.detail import FOLLOWUP_MAIL_DETAIL, answer_mail_detail_stream
from .mail.email_synthesis import summarize_emails_stream
from .models import QueryResult, route_info
from .parsing import (
    blocked_message,
    build_gmail_search_query,
    is_communication_draft,
    is_communication_mutation,
    load_gmail_details,
)
from .specialists import SpecialistMixin, fixed_reply

# Records keep the orchestrator's logger name.
logger = logging.getLogger("app.services.routing.query.orchestrator")

# Pacing of text that is already complete when it is streamed (canned replies,
# calendar lists, drafts, multi-domain answers): at most this many pieces over this long.
_PACED_PIECES_MAX = 60
_PACED_SECONDS = 1.0

_T = TypeVar("_T")


async def _with_status(
    work: Coroutine[Any, Any, _T],
    sse: Callable[[str, dict[str, Any]], str],
    out: list[_T],
) -> AsyncGenerator[str, None]:
    """Run ``work`` while the progress lines it emits stream out; its result lands in ``out``.

    Only ``emit_status`` is routed, not tokens: handlers run here finish their text
    before it is shown. The work shares the request's database session, so it is
    stopped before the caller goes on.
    """
    statuses: asyncio.Queue[str] = asyncio.Queue()
    with status_sink(statuses.put_nowait):
        task = asyncio.create_task(work)
    try:
        while not (task.done() and statuses.empty()):
            try:
                message = await asyncio.wait_for(statuses.get(), timeout=0.1)
            except TimeoutError:
                continue
            yield sse("status", {"message": message})
        out.append(await task)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def _final_answer(streamed: str, placed: str | None) -> dict[str, str]:
    """The answer the client should keep when it differs from what streamed.

    Images placed after streaming and the answer's own figure/equation
    numbers ("Hình 1", "(1)") only exist once the whole answer is known.
    """
    final = renumber(placed or streamed)
    return {"answer": final} if final != streamed else {}


class StreamMixin(SpecialistMixin):
    """The SSE path (``handle_stream``) of ``QueryOrchestrator``."""

    async def handle_stream(
        self,
        session: AsyncSession,
        user_id: str,
        query: str,
        *,
        correlation_id: str | None = None,
        conversation_id: str | None = None,
    ) -> AsyncGenerator[str, None]:
        """Triage a query, persist run, stream tokens via SSE, and finalize run status."""
        import json

        started = time.perf_counter()
        metrics = start_request_metrics()
        with stage("history"):
            resume = await self._resume_pending(session, conversation_id, user_id, query)
            resumed = resume.query != query
            query = resume.query
            history = await self._load_conversation_history(session, conversation_id, user_id)
            remember_user_words(query, history)
            await load_memory(session, conversation_id, user_id)
        effective_query, decision, anchor = await self._triage_in_context(
            query, None if resumed else history
        )
        await self._set_followup_scope(session, conversation_id, user_id, anchor)
        route = route_info(decision)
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

        stream_started_at = time.perf_counter()
        first_token_at: float | None = None
        last_token_at: float | None = None
        total_tokens: int = 0
        spoken: list[str] = []
        turn_data: dict[str, Any] | None = None

        def _sse(event: str, data: dict[str, Any]) -> str:
            return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

        async def _yield_token(delta: str) -> AsyncGenerator[str, None]:
            nonlocal first_token_at, last_token_at, total_tokens
            if not delta:
                return
            spoken.append(delta)
            now = time.perf_counter()
            if first_token_at is None:
                first_token_at = now
            last_token_at = now
            # Approximate tokens as whitespace-separated chunks.
            tok_count = max(1, len(re.findall(r"\S+", delta)))
            total_tokens += tok_count
            yield _sse("token", {"delta": delta})

        async def _stream_text(text: str) -> AsyncGenerator[str, None]:
            if not text:
                return
            chunks = re.findall(r"\S+|\s+", text)
            if not chunks:
                return
            # Typewriter pacing for short texts; a long one goes out in larger pieces,
            # so a finished answer never spends more than about a second on animation.
            step = -(-len(chunks) // _PACED_PIECES_MAX)
            pieces = ["".join(chunks[i : i + step]) for i in range(0, len(chunks), step)]
            delay = min(0.018, _PACED_SECONDS / len(pieces))
            for piece in pieces:
                async for sse_event in _yield_token(piece):
                    yield sse_event
                await asyncio.sleep(delay)

        def _emit_done(status: str, extra: dict[str, Any] | None = None) -> str:
            now = time.perf_counter()
            ttft = (
                (first_token_at - stream_started_at)
                if first_token_at is not None
                else (now - stream_started_at)
            )
            stream_duration = (
                (last_token_at - first_token_at)
                if (
                    first_token_at is not None
                    and last_token_at is not None
                    and last_token_at > first_token_at
                )
                else max(0.001, now - stream_started_at)
            )
            tok_per_sec = (total_tokens / max(0.001, stream_duration)) if total_tokens > 0 else 0.0

            route_name = getattr(route, "route_type", None)
            if route_name is not None and hasattr(route_name, "value"):
                route_name = route_name.value

            logger.info(
                "streaming_token_metrics",
                extra={
                    "run_id": run_id,
                    "route": str(route_name),
                    "ttft_seconds": round(ttft, 3),
                    "total_tokens": total_tokens,
                    "stream_duration_seconds": round(stream_duration, 3),
                    "tok_per_sec": round(tok_per_sec, 1),
                },
            )
            logger.info(
                "⚡ [STREAM PERF] run_id=%s | Route: %s | TTFT: %.3fs | Tokens: %d | Stream Time: %.2fs | Speed: %.1f tok/s",
                run_id,
                str(route_name),
                ttft,
                total_tokens,
                stream_duration,
                tok_per_sec,
            )
            measured = {
                "total_seconds": round(now - started, 3),
                "first_token_seconds": round(
                    (first_token_at if first_token_at is not None else now) - started, 3
                ),
                **metrics.snapshot(),
            }
            logger.info("request_metrics run_id=%s route=%s %s", run_id, route_name, measured)

            done_payload: dict[str, Any] = {
                "run_id": run_id,
                "status": status,
                "ttft": round(ttft, 3),
                "token_count": total_tokens,
                "duration": round(stream_duration, 3),
                "tok_per_sec": round(tok_per_sec, 1),
                "metrics": measured,
            }
            if extra:
                done_payload.update(extra)
            return _sse("done", done_payload)

        settled = False

        async def _finish(status: str, extra: dict[str, Any] | None = None) -> str:
            """Persist the turn and the run's final status, commit, then build ``done``.

            The client saves the turn and looks up approvals as soon as ``done`` arrives,
            in new requests: everything they read must be committed by then.
            """
            nonlocal settled
            if final_status == RunStatus.COMPLETED:
                await remember_turn(
                    session,
                    conversation_id,
                    user_id,
                    domains=[domain.value for domain in decision.domains],
                    answer="".join(spoken),
                    data=turn_data,
                )
            if final_status != RunStatus.WAITING_APPROVAL:
                await self._complete(
                    session, run_id, started, status=final_status, error_summary=final_error
                )
            await session.commit()
            settled = True
            return _emit_done(status, extra)

        async def _stream_result(result: QueryResult, shown: str = "") -> AsyncGenerator[str, None]:
            """Stream a finished result like the JSON path returns it: text, then its data.

            ``shown`` is what the handler already streamed live; a result that differs
            from it replaces it through the ``answer`` of the citations event.
            """
            if not shown:
                async for item in _stream_text(result.message):
                    yield item
            replaced = (
                {"answer": result.message} if shown and shown.strip() != result.message else {}
            )
            document = (result.data or {}).get("generated_document")
            if document is not None:
                yield _sse("document", document)
            elif result.data or result.approval_id or replaced:
                yield _sse(
                    "citations",
                    {"data": result.data, "approval_id": result.approval_id, **replaced},
                )

        # Anything that ends the stream before an explicit outcome (the client went away,
        # the task was cancelled) leaves the run CANCELLED, never COMPLETED.
        final_status = RunStatus.CANCELLED
        final_error: str | None = None

        try:
            yield _sse(
                "metadata",
                {"run_id": run_id, "status": "processing", "route": route.model_dump(mode="json")},
            )
            if resume.message is not None:
                async for item in _stream_text(resume.message):
                    yield item
                final_status = RunStatus.COMPLETED
                yield await _finish("completed")
                return

            commanded: list[QueryResult | None] = []
            with stage("commands"):
                async for item in _with_status(
                    self._handle_command(
                        session, user_id, query, effective_query, run_id, decision, conversation_id
                    ),
                    _sse,
                    commanded,
                ):
                    yield item
            result = commanded[0]
            if result is None:
                fixed = fixed_reply(decision.route_type)
                if fixed is not None:
                    status, msg = fixed
                    async for item in _stream_text(msg):
                        yield item
                    final_status = RunStatus.COMPLETED
                    yield await _finish(status)
                    return

            direct = result is None and decision.route_type is RouteType.DIRECT_SPECIALIST
            agent = decision.target_agent
            if direct and agent == KNOWLEDGE_RESEARCH_AGENT_NAME:
                streamed: list[str] = []
                outcome: dict[str, Any] = {}
                yield _sse(
                    "status",
                    {
                        "message": "Đang tìm trong tài liệu…"
                        if is_warm()
                        else "Hệ thống vừa khởi động, đang nạp mô hình tìm kiếm…"
                    },
                )
                async for event in self._run_retrieval_stream(
                    effective_query, user_id, conversation_history=history
                ):
                    ev_type = event.get("type")
                    if ev_type == "status":
                        yield _sse("status", {"message": event.get("message", "")})
                    elif ev_type == "token":
                        delta = event.get("delta", "")
                        if delta:
                            streamed.append(delta)
                            async for item in _yield_token(delta):
                                yield item
                    elif ev_type == "citations":
                        outcome = {
                            "sufficiency": event.get("status"),
                            "citations": event.get("citations"),
                        }
                        # The prompt-text snapshot is stored server-side, not streamed.
                        await self._record_evidence(
                            session,
                            run_id,
                            evidence=event.get("evidence"),
                            retrieval_trace_id=event.get("retrieval_trace_id"),
                            answer_status=event.get("status"),
                        )
                        yield _sse(
                            "citations",
                            {
                                "citations": event.get("citations", []),
                                "sufficiency": event.get("status"),
                                "unsupported_claims": event.get("unsupported_claims", []),
                                **_final_answer("".join(streamed), event.get("answer")),
                            },
                        )
                if self._wants_web_fallback(effective_query, outcome):
                    found: list[tuple[str, dict[str, Any]] | None] = []
                    with stage("web_fallback"):
                        async for item in _with_status(
                            self._web_fallback(effective_query), _sse, found
                        ):
                            yield item
                    if found[0] is not None:
                        text, web_data = found[0]
                        async for item in _stream_text(text):
                            yield item
                        if web_data:
                            turn_data = web_data
                            yield _sse("citations", {"data": web_data})
                final_status = RunStatus.COMPLETED
                yield await _finish("completed")
                return

            if (
                direct
                and agent == COMMUNICATION_AGENT_NAME
                and (
                    decision.reason_code == FOLLOWUP_MAIL_DETAIL
                    or not (
                        is_communication_draft(effective_query)
                        or is_communication_mutation(effective_query)
                    )
                )
            ):
                yield _sse("status", {"message": "Đang đọc hộp thư…"})
                detail = await self._mail_detail(
                    session, user_id, effective_query, decision.reason_code
                )
                if detail is not None:
                    async for delta in answer_mail_detail_stream(effective_query, detail):
                        async for item in _yield_token(delta):
                            yield item
                    turn_data = detail.data()
                    yield _sse("citations", {"data": turn_data})
                    final_status = RunStatus.COMPLETED
                    yield await _finish("completed")
                    return
                gmail_query, page_size = build_gmail_search_query(effective_query)
                service = await self._communication(session, user_id)
                page = await service.search_messages(gmail_query, page_size=page_size)
                messages = await load_gmail_details(service, list(getattr(page, "items", []) or []))
                if not messages:
                    async for item in _stream_text("Không có email nào khớp trong hộp thư đến."):
                        yield item
                else:
                    async for delta in summarize_emails_stream(
                        effective_query, messages, timeout_seconds=45.0
                    ):
                        async for item in _yield_token(delta):
                            yield item
                yield _sse("citations", {"data": {"query": gmail_query, "count": len(messages)}})
                final_status = RunStatus.COMPLETED
                yield await _finish("completed")
                return

            shown: list[str] = []
            if result is None:
                # The handler runs as a task so text and progress it writes live reach
                # the client while it is still working.
                live: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
                with stage("dispatch"):
                    with (
                        token_sink(lambda delta: live.put_nowait(("token", delta))),
                        status_sink(lambda message: live.put_nowait(("status", message))),
                    ):
                        work = asyncio.create_task(
                            self._dispatch_routed(
                                session, user_id, effective_query, run_id, decision, route
                            )
                        )
                    try:
                        while not (work.done() and live.empty()):
                            try:
                                kind, delta = await asyncio.wait_for(live.get(), timeout=0.1)
                            except TimeoutError:
                                continue
                            if kind == "status":
                                yield _sse("status", {"message": delta})
                                continue
                            shown.append(delta)
                            async for item in _yield_token(delta):
                                yield item
                        result = await work
                    finally:
                        if not work.done():
                            # The handler shares this request's database session; it
                            # must have stopped before the cleanup below uses it.
                            work.cancel()
                            await asyncio.gather(work, return_exceptions=True)
            await self._remember_pending(session, conversation_id, user_id, result)
            turn_data = result.data
            if result.approval_id:
                # The client fetches the approval as soon as its id is streamed.
                await session.commit()
            async for item in _stream_result(result, "".join(shown)):
                yield item
            final_status = (
                RunStatus.WAITING_APPROVAL
                if result.status == "needs_approval"
                else RunStatus.COMPLETED
            )
            yield await _finish(result.status)

        except (
            AuthenticationError,
            ExternalServiceError,
            PermissionDeniedError,
            ValidationError,
        ) as exc:
            final_status = RunStatus.COMPLETED
            async for item in _stream_text(blocked_message(exc)):
                yield item
            yield await _finish("blocked", {"error_code": exc.code})
        except Exception:
            final_status = RunStatus.FAILED
            final_error = "Query execution failed."
            logger.exception("stream_query_failed", extra={"run_id": run_id})
            yield _sse("error", {"message": "Đã xảy ra lỗi khi xử lý yêu cầu."})
            raise
        finally:
            if not settled:
                # Failed, cancelled (the client went away) or stopped before ``done``.
                await self._record_unfinished(
                    session,
                    run_fields,
                    started,
                    status=final_status
                    if final_status in (RunStatus.FAILED, RunStatus.CANCELLED)
                    else RunStatus.CANCELLED,
                    error_summary=final_error,
                )
