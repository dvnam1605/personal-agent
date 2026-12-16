"""An agentic run's graph state survives in the checkpointer, keyed by its run id."""

from __future__ import annotations

from typing import Any

import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.domain.models.supervisor import CapabilityCatalog
from app.domain.models.supervisor.plan import ExecutionPlan, ExecutionTask
from app.harness.supervisor.channels import TaskDispatchChannel
from app.harness.supervisor.graph import SupervisorGraphBuilder
from app.services.routing import agentic_bridge
from app.services.supervisor.planner import SupervisorPlanner


@pytest.mark.asyncio
async def test_run_state_is_checkpointed_and_readable(default_catalog: CapabilityCatalog) -> None:
    plan = ExecutionPlan(
        tasks=[
            ExecutionTask(
                id="t1",
                name="Lịch",
                assigned_agent="CalendarAgent",
                description="Xem lịch",
                dependencies=[],
            )
        ],
        goal="Xem lịch",
    )

    async def executor(payload: TaskDispatchChannel) -> dict[str, Any]:
        tid = payload["task_id"]
        return {
            "task_results": {tid: {"status": "completed", "output": "Không có lịch"}},
            "completed_task_ids": [tid],
        }

    saver = MemorySaver()
    graph = SupervisorGraphBuilder(
        planner=SupervisorPlanner(), catalog=default_catalog, task_executor=executor
    ).build(checkpointer=saver)
    config = {"configurable": {"thread_id": "run-42"}}
    final = await graph.ainvoke(
        {"query": "Xem lịch", "plan": plan, "replan_count": 0, "status": "pending"},
        config=config,
    )
    stored = await graph.aget_state(config)
    assert final["status"] == "completed"
    assert stored.values["status"] == "completed"
    assert stored.values["task_results"]["t1"]["output"] == "Không có lịch"


def test_checkpointing_is_off_unless_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agentic_bridge.settings.agentic, "checkpoint_runs", False)
    assert agentic_bridge._run_checkpointer() is None
    monkeypatch.setattr(agentic_bridge.settings.agentic, "checkpoint_runs", True)
    assert agentic_bridge._run_checkpointer() is not None
