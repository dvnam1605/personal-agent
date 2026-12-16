"""Read-only calls of one ReAct turn run concurrently; order, budget and trace stay sequential."""

from __future__ import annotations

import asyncio
from typing import Any

from app.agents import AgentRegistry
from app.agents.specialist.react import SpecialistRunner
from app.domain.models import ExecutionBudget, SpecialistTask
from app.domain.models.platform.tool import ToolContext, ToolInput, ToolResult
from app.services.routing.capability_gate import CapabilityGate
from app.tools.registry import ToolRegistry
from tests.unit.agents import _fakes as fakes
from tests.unit.agents._fakes import ScriptedChat


class _OverlapExecutor:
    """Records how many calls are in flight at once."""

    def __init__(self, delay: float = 0.05) -> None:
        self.delay = delay
        self.in_flight = 0
        self.peak = 0
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def execute(self, tool_input: ToolInput, context: ToolContext) -> ToolResult:
        self.calls.append((tool_input.tool_name, dict(tool_input.arguments)))
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        await asyncio.sleep(self.delay)
        self.in_flight -= 1
        return fakes.ok_result(tool_input.tool_name, {"q": tool_input.arguments.get("q")})


def _run(chat: ScriptedChat, executor: _OverlapExecutor, tools: list, **task_kw: Any):
    registry = ToolRegistry(tools)
    agents = AgentRegistry([fakes.make_agent()])
    gate = CapabilityGate(registry, agents)
    runner = SpecialistRunner(chat, executor)
    task = SpecialistTask(agent_name="TestSpecialist", goal="g", **task_kw)
    return runner.run(
        task, fakes.make_agent(), gate.for_agent("TestSpecialist"), run_id="r", user_id="u"
    )


async def test_reads_in_one_turn_overlap_and_keep_order() -> None:
    chat = ScriptedChat(
        [
            fakes.calls_turn(("test.search", {"q": "a"}), ("test.lookup", {"q": "b"})),
            fakes.report_turn(summary="done"),
        ]
    )
    executor = _OverlapExecutor()
    outcome = await _run(
        chat, executor, [fakes.make_read_tool(), fakes.make_read_tool("test.lookup")]
    )
    assert executor.peak == 2
    assert [step.tool for step in outcome.trace.steps] == ["test.search", "test.lookup"]
    assert outcome.usage.tool_calls == 2


async def test_prefetch_never_exceeds_remaining_tool_budget() -> None:
    chat = ScriptedChat(
        [
            fakes.calls_turn(
                ("test.search", {"q": "a"}),
                ("test.search", {"q": "b"}),
                ("test.search", {"q": "c"}),
            ),
        ]
    )
    executor = _OverlapExecutor()
    outcome = await _run(
        chat,
        executor,
        [fakes.make_read_tool()],
        budget=ExecutionBudget(max_tool_calls=2, max_react_steps=5),
    )
    assert len(executor.calls) == 2
    assert outcome.trace.stop_reason.value == "max_tool_calls"


async def test_mutation_in_turn_is_not_started_early() -> None:
    chat = ScriptedChat(
        [
            fakes.calls_turn(
                ("test.search", {"q": "a"}), ("test.write", {"x": 1}), ("test.search", {"q": "b"})
            ),
        ]
    )
    executor = _OverlapExecutor()
    outcome = await _run(chat, executor, [fakes.make_read_tool(), fakes.make_mutation_tool()])
    assert ("test.write", {"x": 1}) not in executor.calls
    assert outcome.report.status.value in {"blocked", "needs_approval"}
