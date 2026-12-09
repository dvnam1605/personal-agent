"""Answer a planned document lookup without a specialist's ReAct loop.

A knowledge task that depends on no earlier task is one question about the user's
documents. The chat knowledge route already answers such a question in a single model
call, checks that the evidence is sufficient and returns citations; a ReAct specialist
spends two calls (pick the tool, then write) and loses the citations. So the task is
first put to that route through the read-only ``retrieval.synthesize`` tool, and the
specialist runs only when the route cannot answer: no internal evidence
(the task may need the web or Drive), an answer without citations, a failed tool or
model call, or a task that builds on earlier results.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any

from app.domain.models.platform.tool import ToolContext, ToolInput, ToolResult
from app.domain.models.retrieval.sufficiency import SufficiencyStatus
from app.harness.supervisor.channels import TaskDispatchChannel
from app.services.retrieval.answer.synthesis import LLM_DOWN_NOTE

logger = logging.getLogger(__name__)

SYNTHESIZE_TOOL = "retrieval.synthesize"

TaskExecutor = Callable[[TaskDispatchChannel], Coroutine[Any, Any, dict[str, Any]]]
ToolExecuteFn = Callable[[ToolInput, ToolContext], Awaitable[ToolResult]]


def knowledge_first_executor(
    inner: TaskExecutor, execute_tool: ToolExecuteFn, *, agent_name: str
) -> TaskExecutor:
    """Wrap ``inner`` so independent tasks of ``agent_name`` try the knowledge route first."""

    async def _execute(payload: TaskDispatchChannel) -> dict[str, Any]:
        answered = None
        if payload["assigned_agent"] == agent_name and not payload.get("context_data"):
            answered = await _direct_answer(payload, execute_tool, agent_name)
        return answered if answered is not None else await inner(payload)

    return _execute


async def _direct_answer(
    payload: TaskDispatchChannel, execute_tool: ToolExecuteFn, agent_name: str
) -> dict[str, Any] | None:
    """The task result built from the knowledge route, or None to run the specialist."""
    task_id = payload["task_id"]
    question = (payload.get("description") or payload.get("query") or "").strip()
    user_id = str(payload.get("user_id") or "")
    run_id = str(payload.get("run_id") or "")
    if not question or not user_id or not run_id:
        return None
    try:
        result = await execute_tool(
            ToolInput(
                tool_name=SYNTHESIZE_TOOL, arguments={"query": question, "internal_only": True}
            ),
            ToolContext(run_id=run_id, user_id=user_id, agent_name=agent_name, read_only_view=True),
        )
    except Exception:  # noqa: BLE001 - the specialist is the fallback for any failure here
        logger.exception("knowledge_shortcut_failed", extra={"task_id": task_id})
        return None
    output = result.output if result.success and isinstance(result.output, dict) else {}
    answer = str(output.get("answer") or "").strip()
    citations = list(output.get("citations") or [])
    if not answer or output.get("status") == SufficiencyStatus.INSUFFICIENT.value:
        return None
    if not citations or answer.startswith(LLM_DOWN_NOTE):
        return None
    return {
        "task_results": {
            task_id: {
                "output": answer,
                "status": "completed",
                "success": True,
                "missing_context": [],
                "citations": citations,
                "grounded": True,
            }
        },
        "completed_task_ids": [task_id],
    }


__all__ = ["SYNTHESIZE_TOOL", "knowledge_first_executor"]
