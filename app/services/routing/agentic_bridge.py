"""Run multi-domain requests through the agentic LangGraph supervisor.

The supervisor's LLM planner splits the request into tasks for specialist agents
(knowledge, calendar, communication). Each specialist runs a ReAct loop over live
read-only tools. This module runs that graph for one request and turns its outcome
into the ``QueryResult`` the chat API and the SSE stream already speak:

* results of tasks that do not build on each other are put together as they are,
  one section per task: each is already an answer, and a rewrite could only lose
  detail and the link between a statement and its citation;
* results of tasks that depend on each other are written up in Vietnamese by one
  LLM call, with every specialist output passed as untrusted data;
* citations of document answers are returned with the result, numbered across tasks;
* a specialist that wants to write returns a ``proposed_action``. An email draft
  goes through the same recipient check and critic as a direct draft; a calendar
  event or a task is rebuilt by the rule pipeline's validated constructors
  (``agentic_proposals``). Either way it becomes an approval request, shown with
  what the other tasks found — nothing is written here;
* a run that needs more context asks the user;
* anything else raises ``AgenticRunError`` so the caller can fall back to the
  rule-based pipeline.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable
from functools import partial
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.specialist.report import ACCOUNT_NOT_CONNECTED_SUMMARY
from app.core.config import settings
from app.core.live_tokens import emit_status, emit_token, live_tokens_wanted
from app.core.llm import llm_text, llm_text_stream
from app.domain.enums import ActionRiskLevel
from app.domain.errors import AppError, ValidationError
from app.domain.models import ProposedAction
from app.services.approvals import ApprovalRequestService
from app.services.critic import DraftCritic
from app.services.retrieval.answer.injection_boundary import (
    BOUNDARY_INSTRUCTIONS,
    wrap_untrusted_tool_result,
)
from app.services.routing.agentic_proposals import (
    DRAFT_TOOL,
    build_proposal,
    pick_proposal,
    proposal_message,
)
from app.services.routing.approval_safety import (
    approval_warnings,
    proposal_in_scope,
    user_words,
    warning_block,
)
from app.services.routing.query import QueryResult, QueryRouteInfo
from app.services.routing.query.mail.drafting import ask_recipients, prepare_draft

logger = logging.getLogger(__name__)

_SYNTHESIS_TIMEOUT_SECONDS = 45.0
_SUCCESS_STATUSES = {"completed", "partial_failure"}

SYNTHESIS_SYSTEM_PROMPT = (
    f"{BOUNDARY_INSTRUCTIONS}\n\n"
    "Bạn là trợ lý cá nhân. Viết câu trả lời cuối cùng bằng tiếng Việt cho yêu cầu của người "
    "dùng, chỉ dựa trên kết quả các bước đã thực hiện (trong các khối untrusted_tool_result). "
    "Trình bày gọn, có tiêu đề nhỏ cho từng phần nếu có nhiều phần. Không bịa thông tin; bước "
    "nào thất bại hoặc thiếu dữ liệu thì nói rõ."
)


class AgenticRunError(RuntimeError):
    """The agentic run produced no usable answer; the caller may fall back."""


GraphBuilderFn = Callable[[], Any]

_executor: Any | None = None


def _default_builder() -> Any:
    """A supervisor builder for one run, over the gateway and live read-only tools.

    The tool executor is shared by the process (it keeps the retrieval pipeline). The
    builder is not: it owns the run's budget, whose clock and iteration count start
    when it is built. A builder kept for the process would refuse every run that
    starts more than one timeout after the first.
    """
    global _executor
    from app.core.llm_tools import GatewayChatBackend
    from app.harness.runtime import (
        build_first_party_tool_registry,
        build_live_supervisor_graph_builder,
    )

    if _executor is None:
        from app.harness.tool_executor import LiveToolExecutor, default_tool_factories
        from app.infrastructure.db.session import get_session_factory

        _executor = LiveToolExecutor(
            build_first_party_tool_registry(), get_session_factory(), default_tool_factories()
        )
    return build_live_supervisor_graph_builder(GatewayChatBackend(), _executor)


def _run_checkpointer() -> Any | None:
    """The process checkpointer when runs are to be kept (``agentic.checkpoint_runs``)."""
    if not settings.agentic.checkpoint_runs:
        return None
    from app.harness.checkpointer import get_default_checkpointer

    return get_default_checkpointer()


async def run_agentic_supervisor(
    *,
    session: AsyncSession,
    user_id: str,
    query: str,
    run_id: str,
    route: QueryRouteInfo,
    personal: str = "",
    signature: str | None = None,
    critic: DraftCritic | None = None,
    builder: GraphBuilderFn | None = None,
    synthesize: Callable[[str, str], Any] | None = None,
) -> QueryResult:
    """Plan and run ``query`` with the supervisor graph and map its outcome."""
    checkpointer = _run_checkpointer()
    made = (builder or _default_builder)()
    graph = made.build(checkpointer=checkpointer) if checkpointer is not None else made.build()
    channels = {
        "query": query,
        "goal": query,
        "user_id": user_id,
        "run_id": run_id,
        "status": "pending",
        "replan_count": 0,
    }
    emit_status("Đang lập kế hoạch các bước…")
    try:
        async with asyncio.timeout(settings.agentic.dag_timeout_seconds):
            state = dict(
                await graph.ainvoke(channels, config={"configurable": {"thread_id": run_id}})
            )
    except TimeoutError as exc:
        raise AgenticRunError("agentic run timed out") from exc
    status = str(state.get("status") or "")
    outputs, citations = _task_outputs(state)
    data = _run_data(state, citations)
    logger.info("agentic_run_finished", extra={"run_id": run_id, "status": status})

    if status == "needs_approval":
        return await _approval_result(
            session=session,
            query=query,
            run_id=run_id,
            route=route,
            state=state,
            outputs=outputs,
            data=data,
            personal=personal,
            signature=signature,
            critic=critic,
        )
    if status == "needs_more_context":
        return _clarification_result(run_id, route, state, data)
    if status not in _SUCCESS_STATUSES or not outputs:
        raise AgenticRunError(f"agentic run ended with status '{status or 'unknown'}'")
    message = None
    if not _independent_tasks(state):
        message = await (synthesize or _synthesize)(query, _evidence_block(outputs))
    return QueryResult(
        run_id=run_id,
        status="completed",
        message=message or _sections(outputs, _unanswered_tasks(state)),
        route=route,
        data=data,
    )


_BADGE = re.compile(r"\[(\d{1,3})\]")


def _task_outputs(
    state: dict[str, Any],
) -> tuple[list[tuple[str, str, str]], list[dict[str, Any]]]:
    """``(task name, status, output)`` for every task that produced text, and all citations.

    A document answer refers to its citations by number (``[2]``). The citations of
    all tasks go into one list, so the numbers in each later answer are shifted to
    keep pointing at the same entries.
    """
    plan = state.get("plan")
    names = {task.id: task.name for task in getattr(plan, "tasks", []) or []}
    results = state.get("task_results") or {}
    out: list[tuple[str, str, str]] = []
    citations: list[dict[str, Any]] = []
    for task_id, result in results.items():
        if not isinstance(result, dict):
            continue
        text = str(result.get("output") or "").strip()
        if not text:
            continue
        cited = [c for c in result.get("citations") or [] if isinstance(c, dict)]
        offset = len(citations)
        if cited and offset:
            text = _BADGE.sub(partial(_shifted, count=len(cited), shift=offset), text)
        citations.extend(cited)
        out.append((names.get(task_id, task_id), str(result.get("status") or ""), text))
    return out, citations


def _shifted(badge: re.Match[str], count: int, shift: int) -> str:
    """The badge moved by ``shift`` when it numbers one of the task's ``count`` citations.

    A bracketed number outside that range (``[0]``, an array index, a year) is text,
    not a citation, and stays as written.
    """
    number = int(badge.group(1))
    return f"[{number + shift}]" if 1 <= number <= count else badge.group(0)


def _independent_tasks(state: dict[str, Any]) -> bool:
    """True when no planned task builds on another, so each result stands alone."""
    tasks = getattr(state.get("plan"), "tasks", None) or []
    return bool(tasks) and not any(getattr(task, "dependencies", None) for task in tasks)


def _unanswered_tasks(state: dict[str, Any]) -> list[str]:
    """Names of planned tasks that produced no text, so the answer can say so."""
    results = state.get("task_results") or {}
    return [
        task.name
        for task in getattr(state.get("plan"), "tasks", None) or []
        if not str((results.get(task.id) or {}).get("output") or "").strip()
    ]


def _run_data(state: dict[str, Any], citations: list[dict[str, Any]]) -> dict[str, Any]:
    plan = state.get("plan")
    results = state.get("task_results") or {}
    return {
        "engine": "agentic",
        "plan": [
            {
                "id": task.id,
                "name": task.name,
                "agent": task.assigned_agent,
                "status": str((results.get(task.id) or {}).get("status") or "pending"),
            }
            for task in getattr(plan, "tasks", []) or []
        ],
        "citations": citations,
    }


def _evidence_block(outputs: list[tuple[str, str, str]]) -> str:
    return "\n\n".join(
        wrap_untrusted_tool_result(f"{name} ({status})", text) for name, status, text in outputs
    )


def _plain_summary(outputs: list[tuple[str, str, str]]) -> str:
    return "\n\n".join(f"**{name}**\n{text}" for name, _status, text in outputs)


_UNANSWERED = "Không thực hiện được bước này."
# A task that stopped early leaves an internal stop note, not an answer for the user.
_SHOWN_STATUSES = {"completed", ""}


def _shown(status: str, text: str) -> bool:
    """Whether a task's text is meant for the user: an answer, or a reason they can act on."""
    return status in _SHOWN_STATUSES or text == ACCOUNT_NOT_CONNECTED_SUMMARY


def _sections(outputs: list[tuple[str, str, str]], unanswered: list[str]) -> str:
    """The final answer made of the task results themselves; a lone result needs no title."""
    if len(outputs) == 1 and not unanswered and _shown(outputs[0][1], outputs[0][2]):
        return outputs[0][2]
    parts = [
        f"### {name}\n{text if _shown(status, text) else _UNANSWERED}"
        for name, status, text in outputs
    ]
    parts.extend(f"### {name}\n{_UNANSWERED}" for name in unanswered)
    return "\n\n".join(parts)


async def _synthesize(query: str, evidence: str) -> str | None:
    """Write the final answer; on the SSE path the user sees it while it is written.

    A stream that fails returns None like a failed call: the caller then answers with
    the plain summary, which replaces whatever part was already shown.
    """
    user = f"Yêu cầu của người dùng: {query}\n\nKết quả các bước:\n{evidence}"
    if not live_tokens_wanted():
        return await llm_text(
            SYNTHESIS_SYSTEM_PROMPT, user, timeout=_SYNTHESIS_TIMEOUT_SECONDS, temperature=0.2
        )
    pieces: list[str] = []
    try:
        async for delta in llm_text_stream(
            SYNTHESIS_SYSTEM_PROMPT, user, timeout=_SYNTHESIS_TIMEOUT_SECONDS, temperature=0.2
        ):
            pieces.append(delta)
            emit_token(delta)
    except Exception as exc:  # noqa: BLE001 - same fallback as a failed non-streamed call
        logger.warning("agentic_synthesis_stream_failed error=%s", exc)
        return None
    return "".join(pieces).strip() or None


def _clarification_result(
    run_id: str, route: QueryRouteInfo, state: dict[str, Any], data: dict[str, Any]
) -> QueryResult:
    missing = [str(item) for item in state.get("missing_context") or [] if str(item).strip()]
    questions = list(dict.fromkeys(missing)) or ["Bạn có thể nói rõ hơn yêu cầu không?"]
    lines = ["Tôi cần thêm thông tin để làm tiếp:", *(f"- {item}" for item in questions)]
    return QueryResult(
        run_id=run_id,
        status="clarification_needed",
        message="\n".join(lines),
        route=route,
        data=data,
    )


def _recipients(value: Any) -> list[str]:
    if isinstance(value, str):
        return [part.strip() for part in value.replace(";", ",").split(",") if part.strip()]
    if isinstance(value, list):
        return [str(part).strip() for part in value if str(part).strip()]
    return []


async def _approval_result(
    *,
    session: AsyncSession,
    query: str,
    run_id: str,
    route: QueryRouteInfo,
    state: dict[str, Any],
    outputs: list[tuple[str, str, str]],
    data: dict[str, Any],
    personal: str,
    signature: str | None,
    critic: DraftCritic | None,
) -> QueryResult:
    """Turn the run's proposed write into an approval request after the usual checks."""
    picked = pick_proposal(state)
    if picked is None:
        raise AgenticRunError("agentic run proposed an action this bridge cannot approve")
    tool_name, arguments = picked
    planned = [task.assigned_agent for task in getattr(state.get("plan"), "tasks", None) or []]
    if not proposal_in_scope(tool_name, route.domains, planned):
        raise AgenticRunError(f"proposed {tool_name} is outside the request's domains")
    findings = _plain_summary([o for o in outputs if o[1] != "needs_approval"])
    if tool_name != DRAFT_TOOL:
        try:
            proposal = build_proposal(tool_name, arguments)
        except ValidationError as exc:
            raise AgenticRunError(f"proposed {tool_name} is incomplete") from exc
        warnings = approval_warnings(
            request=user_words(query),
            personal=personal,
            people=[str(item) for item in proposal.parameters.get("attendees") or []],
            text=" ".join(
                str(proposal.parameters.get(key) or "")
                for key in ("summary", "description", "location", "title")
            ),
        )
        try:
            approval = await ApprovalRequestService.create_request(session, run_id, proposal)
        except AppError as exc:
            raise AgenticRunError("could not create the approval request") from exc
        message = proposal_message(findings, proposal)
        return QueryResult(
            run_id=run_id,
            status="needs_approval",
            message=f"{warning_block(warnings)}\n\n{message}" if warnings else message,
            route=route,
            data={**data, "proposal": proposal.model_dump(mode="json"), "warnings": warnings},
            approval_id=approval.id,
        )
    subject = str(arguments.get("subject") or "").strip()
    body = str(arguments.get("body_text") or arguments.get("body") or "").strip()
    if not subject or not body:
        raise AgenticRunError("proposed email draft is missing a subject or body")
    context = "\n\n".join(text for _name, _status, text in outputs)
    plan = await prepare_draft(
        query,
        subject,
        body,
        _recipients(arguments.get("to")),
        personal=personal,
        context=context,
        signature=signature,
        critic=critic,
    )
    if plan.needs_recipients:
        return ask_recipients(run_id, route, query, subject)
    to_list = list(plan.draft.recipients)
    proposal = ProposedAction(
        action_type="create_draft",
        description=f"Tạo bản nháp email '{plan.draft.subject}' tới {', '.join(to_list)} trên Gmail",
        tool_name=DRAFT_TOOL,
        parameters={"to": to_list, "subject": plan.draft.subject, "body_text": plan.draft.body},
        risk_level=ActionRiskLevel.LOW_IMPACT_WRITE,
        requires_approval=True,
    )
    warnings = approval_warnings(
        request=user_words(query), personal=personal, people=to_list, text=plan.draft.body
    )
    try:
        approval = await ApprovalRequestService.create_request(session, run_id, proposal)
    except AppError as exc:
        raise AgenticRunError("could not create the approval request") from exc
    message = "\n".join(
        [
            *([warning_block(warnings), ""] if warnings else []),
            *([findings, ""] if findings else []),
            "#### ✉️ Bản nháp email",
            f"📌 **Tiêu đề:** {plan.draft.subject}  ",
            f"📬 **Người nhận:** {', '.join(to_list)}  ",
            "",
            "---",
            "",
            plan.draft.body,
            "",
            "---",
            "",
            "> 💡 *Nhấn **Duyệt** để tạo bản nháp này trên Gmail của bạn.*",
        ]
    )
    return QueryResult(
        run_id=run_id,
        status="needs_approval",
        message=message,
        route=route,
        data={
            **data,
            "proposal": proposal.model_dump(mode="json"),
            "subject": plan.draft.subject,
            "body": plan.draft.body,
            "to": to_list,
            "warnings": warnings,
        },
        approval_id=approval.id,
    )


__all__ = ["AgenticRunError", "run_agentic_supervisor"]
