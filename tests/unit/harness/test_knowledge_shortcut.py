"""Independent knowledge tasks are answered by the knowledge route, else by the specialist."""

from __future__ import annotations

from typing import Any

from app.domain.models.platform.tool import (
    ToolContext,
    ToolExecutionMetadata,
    ToolInput,
    ToolResult,
)
from app.harness.supervisor.knowledge_shortcut import SYNTHESIZE_TOOL, knowledge_first_executor

AGENT = "KnowledgeResearchAgent"


def _payload(**overrides: Any) -> Any:
    return {
        "task_id": "t1",
        "task_name": "Tra cứu",
        "assigned_agent": AGENT,
        "description": "Quyết định 80/QĐ-TNVN chấm dứt hợp đồng với ai?",
        "input_data": {},
        "query": "câu hỏi gốc",
        "user_id": "u1",
        "run_id": "r1",
        "depth": 1,
        "tool_restriction": None,
        "context_data": {},
        **overrides,
    }


class _Tool:
    def __init__(self, output: dict[str, Any] | None, *, fail: bool = False) -> None:
        self.output = output
        self.fail = fail
        self.calls: list[tuple[ToolInput, ToolContext]] = []

    async def __call__(self, tool_input: ToolInput, context: ToolContext) -> ToolResult:
        self.calls.append((tool_input, context))
        if self.fail:
            raise RuntimeError("database down")
        return ToolResult(
            tool_name=tool_input.tool_name,
            success=self.output is not None,
            output=self.output,
            metadata=ToolExecutionMetadata(tool_name=tool_input.tool_name, latency_ms=1.0),
        )


async def _specialist(payload: Any) -> dict[str, Any]:
    return {"task_results": {payload["task_id"]: {"output": "specialist", "status": "completed"}}}


async def test_independent_knowledge_task_is_answered_with_citations() -> None:
    tool = _Tool(
        {"answer": "Bà Hương [1].", "status": "SUFFICIENT", "citations": [{"evidence_id": "a"}]}
    )
    out = await knowledge_first_executor(_specialist, tool, agent_name=AGENT)(_payload())
    result = out["task_results"]["t1"]
    assert result["output"] == "Bà Hương [1]."
    assert result["status"] == "completed"
    assert result["citations"] == [{"evidence_id": "a"}]
    assert out["completed_task_ids"] == ["t1"]
    tool_input, context = tool.calls[0]
    assert tool_input.tool_name == SYNTHESIZE_TOOL
    assert tool_input.arguments == {"query": _payload()["description"], "internal_only": True}
    assert (context.user_id, context.run_id) == ("u1", "r1")


async def test_the_specialist_runs_when_the_route_cannot_answer() -> None:
    for tool in (
        _Tool({"answer": "Không đủ bằng chứng.", "status": "INSUFFICIENT", "citations": []}),
        _Tool({"answer": "", "status": "SUFFICIENT", "citations": []}),
        _Tool(None),
        _Tool(None, fail=True),
    ):
        out = await knowledge_first_executor(_specialist, tool, agent_name=AGENT)(_payload())
        assert out["task_results"]["t1"]["output"] == "specialist"
        assert len(tool.calls) == 1


async def test_other_agents_and_dependent_tasks_go_straight_to_the_specialist() -> None:
    tool = _Tool({"answer": "x", "status": "SUFFICIENT", "citations": []})
    execute = knowledge_first_executor(_specialist, tool, agent_name=AGENT)
    for payload in (
        _payload(assigned_agent="CalendarAgent"),
        _payload(context_data={"t0": {"output": "kết quả trước"}}),
    ):
        out = await execute(payload)
        assert out["task_results"]["t1"]["output"] == "specialist"
    assert tool.calls == []


async def test_an_uncited_answer_or_a_model_outage_note_goes_to_the_specialist() -> None:
    from app.services.retrieval.answer.synthesis import LLM_DOWN_NOTE

    for tool in (
        _Tool({"answer": "Có lẽ là bà Hương.", "status": "PARTIAL", "citations": []}),
        _Tool({"answer": LLM_DOWN_NOTE, "status": "PARTIAL", "citations": [{"evidence_id": "a"}]}),
    ):
        out = await knowledge_first_executor(_specialist, tool, agent_name=AGENT)(_payload())
        assert out["task_results"]["t1"]["output"] == "specialist"
