"""Small parts of the specialist loop: run state, mode choice, observations, stop texts.

Kept apart from ``react`` so that module holds the loop itself; ``react`` re-exports
the public names.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from app.domain.enums import ExecutionMode, StopReason
from app.domain.models.platform.agent import AgentDefinition
from app.domain.models.platform.budget import BudgetUsage
from app.domain.models.supervisor.specialist import (
    AssistantTurn,
    ChatMessage,
    ReActTraceStep,
    SpecialistTask,
    ToolCallRequest,
)

# One turn signature: per-call (tool, canonical args, success) tuples.
TurnSignature = tuple[tuple[str, str, bool], ...]


@dataclass
class _RunState:
    """Mutable per-activation progress, owned by run() (timeout-safe)."""

    usage: BudgetUsage = field(default_factory=BudgetUsage)
    steps: list[ReActTraceStep] = field(default_factory=list)
    escalated: bool = False
    circuit_broken: bool = False
    turn_signature_counts: dict[TurnSignature, int] = field(default_factory=dict)


class ModeSelector:
    """Resolve DIRECT vs BOUNDED_REACT (spec P11-06)."""

    @staticmethod
    def select(task: SpecialistTask, agent: AgentDefinition) -> ExecutionMode:
        """Explicit task mode wins; otherwise the agent declaration default applies."""
        if task.mode is not None:
            return task.mode
        return agent.default_execution_mode


PREPARED_OBSERVATION_KEY = "observation"


def _summarize_output(output: object, *, limit: int, prepared_limit: int | None = None) -> str:
    """Render a tool output as a bounded observation string.

    A tool whose result is long text (retrieved evidence) puts the text the model
    should read under ``observation`` and bounds it itself; that text is used as is,
    up to ``prepared_limit``. Cutting the JSON of such a result at ``limit`` kept
    only the first item's metadata and none of the evidence.
    """
    if output is None:
        return ""
    if isinstance(output, dict) and isinstance(output.get(PREPARED_OBSERVATION_KEY), str):
        text = output[PREPARED_OBSERVATION_KEY].strip()
        cap = prepared_limit or limit
        return text if len(text) <= cap else text[:cap] + "…"
    if isinstance(output, str):
        text = output
    else:
        try:
            text = json.dumps(output, ensure_ascii=False, sort_keys=True, default=str)
        except (TypeError, ValueError):
            text = str(output)
    text = text.strip()
    if len(text) > limit:
        return text[:limit] + "…"
    return text


def _with_call_ids(turn: AssistantTurn, iteration: int) -> AssistantTurn:
    """Give every tool call an id so its result can be paired with it in the transcript."""
    if all(call.call_id for call in turn.tool_calls):
        return turn
    calls = [
        call if call.call_id else call.model_copy(update={"call_id": f"call_{iteration}_{index}"})
        for index, call in enumerate(turn.tool_calls)
    ]
    return turn.model_copy(update={"tool_calls": calls})


def _tool_message(call: ToolCallRequest, observation: str) -> ChatMessage:
    """The tool result answering ``call``, linked by its call id."""
    return ChatMessage(role="tool", content=observation, tool_call_id=call.call_id)


STOP_SUMMARIES = {
    StopReason.MAX_STEPS: "ReAct step budget exhausted.",
    StopReason.MAX_TOOL_CALLS: "Tool call budget exhausted.",
    StopReason.BUDGET: "Execution budget exhausted.",
    StopReason.TIMEOUT: "Specialist execution timed out.",
    StopReason.NO_PROGRESS: "No progress detected.",
    StopReason.POLICY: "Stopped by execution policy.",
    StopReason.SUCCESS: "Completed.",
}
