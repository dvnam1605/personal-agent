"""Tool execution for one ReAct turn: each call runs once, plain reads run together.

A model often asks for several independent reads in one turn (a calendar listing
and a mail search). Those calls are started together with ``asyncio.gather``
before the runner walks the turn in order, so the transcript, the repeat guard,
the budget and the trace come out exactly as if the calls had run one after
another. Only calls that are certainly plain reads start early: tools the model
was offered and that are not mutations, and never more of them than the
tool-call budget has left. Everything else (report, proposals, unknown tools,
mutations) keeps the sequential path.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Collection, Sequence
from dataclasses import dataclass

from app.agents.specialist.protocols import ToolExecutor
from app.domain.models.platform.tool import ToolContext, ToolInput, ToolResult
from app.domain.models.supervisor.specialist import ToolCallRequest


@dataclass(frozen=True, slots=True)
class ToolExecution:
    """What one executor call produced: a result, or the error text that replaced it."""

    result: ToolResult | None
    error: str
    elapsed_ms: float


async def execute_tool(
    executor: ToolExecutor, call: ToolCallRequest, context: ToolContext
) -> ToolExecution:
    """Run one call; an executor exception becomes an error the model can read."""
    started = time.perf_counter()
    try:
        result = await executor.execute(
            ToolInput(tool_name=call.tool_name, arguments=call.arguments), context
        )
    except Exception as exc:  # noqa: BLE001 - executor failures become observations
        return ToolExecution(
            result=None,
            error=f"Tool executor error for '{call.tool_name}': {exc}",
            elapsed_ms=(time.perf_counter() - started) * 1000.0,
        )
    return ToolExecution(
        result=result, error="", elapsed_ms=(time.perf_counter() - started) * 1000.0
    )


async def prefetch_reads(
    executor: ToolExecutor,
    calls: Sequence[ToolCallRequest],
    context: ToolContext,
    *,
    read_tool_names: Collection[str],
    remaining_budget: int,
) -> dict[int, ToolExecution]:
    """Run the turn's read-only calls concurrently, keyed by their position in the turn.

    Returns nothing when fewer than two calls qualify, since one call gains
    nothing from running early.
    """
    eligible = [
        (index, call) for index, call in enumerate(calls) if call.tool_name in read_tool_names
    ][: max(remaining_budget, 0)]
    if len(eligible) < 2:
        return {}
    executions = await asyncio.gather(
        *(execute_tool(executor, call, context) for _, call in eligible)
    )
    return {index: execution for (index, _), execution in zip(eligible, executions, strict=True)}
