"""Agentic supervisor bridge: graph outcomes become QueryResults, writes become approvals."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.services.routing import agentic_bridge
from app.services.routing.agentic_bridge import AgenticRunError, run_agentic_supervisor
from app.services.routing.query import QueryRouteInfo

ROUTE = QueryRouteInfo(route_type="supervisor", domains=["knowledge", "calendar"], confidence=0.9)
PLAN = SimpleNamespace(
    tasks=[
        SimpleNamespace(id="t1", name="Tra quy chế", assigned_agent="KnowledgeResearchAgent"),
        SimpleNamespace(
            id="t2", name="Soạn email", assigned_agent="CommunicationAgent", dependencies=["t1"]
        ),
    ]
)
LOOKUPS = SimpleNamespace(
    tasks=[
        SimpleNamespace(id="t1", name="Quyết định 80", assigned_agent="KnowledgeResearchAgent"),
        SimpleNamespace(id="t2", name="Quyết định 87", assigned_agent="KnowledgeResearchAgent"),
        SimpleNamespace(id="t3", name="Lịch hôm nay", assigned_agent="CalendarAgent"),
    ]
)


class _Graph:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state
        self.inputs: dict[str, Any] = {}

    async def ainvoke(self, channels: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
        self.inputs = channels
        return self.state


def _builder(state: dict[str, Any]) -> tuple[Any, _Graph]:
    graph = _Graph(state)
    return (lambda: SimpleNamespace(build=lambda: graph)), graph


async def _run(state: dict[str, Any], **kwargs: Any) -> Any:
    builder, _ = _builder(state)
    return await run_agentic_supervisor(
        session=SimpleNamespace(),  # type: ignore[arg-type]
        user_id="u1",
        query="Tra quy chế công tác phí rồi soạn email cho an@example.com",
        run_id="r1",
        route=ROUTE,
        builder=builder,
        **kwargs,
    )


async def test_completed_run_is_written_up_from_untrusted_outputs() -> None:
    seen: dict[str, str] = {}

    async def synthesize(query: str, evidence: str) -> str:
        seen["evidence"] = evidence
        return "Phụ cấp lưu trú là 200.000 đồng/ngày."

    result = await _run(
        {
            "status": "completed",
            "plan": PLAN,
            "task_results": {"t1": {"status": "completed", "output": "Mức 200.000 đồng/ngày"}},
        },
        synthesize=synthesize,
    )
    assert result.status == "completed"
    assert result.message == "Phụ cấp lưu trú là 200.000 đồng/ngày."
    assert "<untrusted_tool_result" in seen["evidence"]
    assert result.data["engine"] == "agentic"
    assert [t["status"] for t in result.data["plan"]] == ["completed", "pending"]


async def test_synthesis_failure_falls_back_to_the_raw_outputs() -> None:
    async def synthesize(query: str, evidence: str) -> None:
        return None

    result = await _run(
        {"status": "completed", "plan": PLAN, "task_results": {"t1": {"output": "Mức A"}}},
        synthesize=synthesize,
    )
    assert "Mức A" in result.message


async def test_independent_results_are_joined_without_a_rewrite_and_keep_citations() -> None:
    async def synthesize(query: str, evidence: str) -> str:
        raise AssertionError("independent results must not be rewritten")

    result = await _run(
        {
            "status": "partial_failure",
            "plan": LOOKUPS,
            "task_results": {
                "t1": {
                    "status": "completed",
                    "output": "Chấm dứt hợp đồng với bà Hương [1].",
                    "citations": [{"evidence_id": "a", "document_id": "d80"}],
                },
                "t2": {
                    "status": "completed",
                    "output": "Khen thưởng tập thể [1] và cá nhân [2].",
                    "citations": [
                        {"evidence_id": "b", "document_id": "d87"},
                        {"evidence_id": "c", "document_id": "d87"},
                    ],
                },
                "t3": {"status": "failed", "error": "calendar not connected"},
            },
        },
        synthesize=synthesize,
    )
    assert result.message == (
        "### Quyết định 80\nChấm dứt hợp đồng với bà Hương [1].\n\n"
        "### Quyết định 87\nKhen thưởng tập thể [2] và cá nhân [3].\n\n"
        "### Lịch hôm nay\nKhông thực hiện được bước này."
    )
    assert [c["evidence_id"] for c in result.data["citations"]] == ["a", "b", "c"]


async def test_a_single_independent_result_is_the_answer() -> None:
    plan = SimpleNamespace(tasks=[SimpleNamespace(id="t1", name="Tra cứu", assigned_agent="K")])
    result = await _run(
        {"status": "completed", "plan": plan, "task_results": {"t1": {"output": "Mức A"}}}
    )
    assert result.message == "Mức A"


@pytest.mark.parametrize("status", ["failed", "validation_failed", "no_progress_halted"])
async def test_unusable_runs_raise_so_the_caller_can_fall_back(status: str) -> None:
    with pytest.raises(AgenticRunError):
        await _run({"status": status, "plan": PLAN, "task_results": {}})


async def test_missing_context_asks_the_user() -> None:
    result = await _run(
        {"status": "needs_more_context", "missing_context": ["Gửi cho ai?", "Gửi cho ai?"]}
    )
    assert result.status == "clarification_needed"
    assert result.message.count("Gửi cho ai?") == 1


async def test_proposed_draft_becomes_an_approval_after_review(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[Any] = []

    async def prepare(query: str, subject: str, body: str, recipients: list[str], **kw: Any) -> Any:
        assert recipients == ["an@example.com"]
        assert "200.000" in kw["context"]
        draft = SimpleNamespace(
            subject=subject, body=body + "\n\nTrân trọng", recipients=recipients
        )
        return SimpleNamespace(needs_recipients=False, draft=draft)

    async def create_request(session: Any, run_id: str, proposal: Any) -> Any:
        created.append(proposal)
        return SimpleNamespace(id="ap1")

    monkeypatch.setattr(agentic_bridge, "prepare_draft", prepare)
    monkeypatch.setattr(agentic_bridge.ApprovalRequestService, "create_request", create_request)
    result = await _run(
        {
            "status": "needs_approval",
            "plan": PLAN,
            "task_results": {
                "t1": {"status": "completed", "output": "Mức 200.000 đồng/ngày"},
                "t2": {"status": "needs_approval", "output": "Cần duyệt bản nháp"},
            },
            "needs_approval": [
                {
                    "task_id": "t2",
                    "proposed_action": {
                        "tool_name": "gmail.create_draft",
                        "arguments": {
                            "to": "an@example.com",
                            "subject": "Báo cáo",
                            "body": "Nội dung",
                        },
                    },
                }
            ],
        }
    )
    assert result.status == "needs_approval" and result.approval_id == "ap1"
    assert created[0].tool_name == "gmail.create_draft"
    assert created[0].parameters["body_text"].endswith("Trân trọng")
    assert "Cần duyệt bản nháp" not in result.message


async def test_an_unsupported_proposal_is_refused() -> None:
    with pytest.raises(AgenticRunError):
        await _run(
            {
                "status": "needs_approval",
                "needs_approval": [
                    {"proposed_action": {"tool_name": "gmail.send_message", "arguments": {}}}
                ],
            }
        )


async def test_proposed_event_becomes_an_approval_with_the_other_findings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[Any] = []

    async def create_request(session: Any, run_id: str, proposal: Any) -> Any:
        created.append(proposal)
        return SimpleNamespace(id="ap2")

    monkeypatch.setattr(agentic_bridge.ApprovalRequestService, "create_request", create_request)
    result = await _run(
        {
            "status": "needs_approval",
            "plan": PLAN,
            "task_results": {
                "t1": {"status": "completed", "output": "Hạn nộp là 20/12."},
                "t2": {"status": "needs_approval", "output": "Cần duyệt lịch"},
            },
            "needs_approval": [
                {
                    "proposed_action": {
                        "tool_name": "calendar.create_event",
                        "arguments": {
                            "summary": "Nộp báo cáo",
                            "start": "2026-12-19T09:00:00+07:00",
                            "end": "2026-12-19T10:00:00+07:00",
                            "attendees": [{"email": "an@example.com"}],
                        },
                    }
                }
            ],
        }
    )
    assert result.status == "needs_approval" and result.approval_id == "ap2"
    assert created[0].tool_name == "calendar.create_event"
    assert created[0].parameters["attendees"] == ["an@example.com"]
    assert "Hạn nộp là 20/12." in result.message


async def test_an_incomplete_event_proposal_falls_back() -> None:
    with pytest.raises(AgenticRunError):
        await _run(
            {
                "status": "needs_approval",
                "needs_approval": [
                    {
                        "proposed_action": {
                            "tool_name": "calendar.create_event",
                            "arguments": {"summary": "Họp"},
                        }
                    }
                ],
            }
        )


async def test_final_answer_is_streamed_when_someone_is_listening(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.live_tokens import token_sink

    async def pieces(system: str, user: str, **_kwargs: Any) -> Any:
        for piece in ("Kết ", "quả"):
            yield piece

    async def broken(system: str, user: str, **_kwargs: Any) -> Any:
        yield "Kết "
        raise RuntimeError("gateway down")

    seen: list[str] = []
    monkeypatch.setattr(agentic_bridge, "llm_text_stream", pieces)
    with token_sink(seen.append):
        assert await agentic_bridge._synthesize("q", "evidence") == "Kết quả"
    assert seen == ["Kết ", "quả"]

    monkeypatch.setattr(agentic_bridge, "llm_text_stream", broken)
    with token_sink(seen.append):
        assert await agentic_bridge._synthesize("q", "evidence") is None


async def test_stop_notes_are_hidden_but_a_missing_connection_is_explained() -> None:
    from app.agents.specialist.report import ACCOUNT_NOT_CONNECTED_SUMMARY

    result = await _run(
        {
            "status": "partial_failure",
            "plan": LOOKUPS,
            "task_results": {
                "t1": {"status": "completed", "output": "Bà Hương."},
                "t2": {"status": "failed", "output": "No progress: repeated tool-call pattern."},
                "t3": {"status": "failed", "output": ACCOUNT_NOT_CONNECTED_SUMMARY},
            },
        }
    )
    assert "No progress" not in result.message
    assert "### Quyết định 87\nKhông thực hiện được bước này." in result.message
    assert f"### Lịch hôm nay\n{ACCOUNT_NOT_CONNECTED_SUMMARY}" in result.message


def test_every_run_gets_its_own_budget_clock_and_shares_the_tool_executor() -> None:
    """A budget kept for the process would time out every run after the first minutes."""
    first = agentic_bridge._default_builder()
    executor = agentic_bridge._executor
    second = agentic_bridge._default_builder()
    assert first._budget_manager is not second._budget_manager
    assert agentic_bridge._executor is executor


async def test_bracketed_numbers_that_are_not_citations_stay_as_written() -> None:
    result = await _run(
        {
            "status": "completed",
            "plan": LOOKUPS,
            "task_results": {
                "t1": {
                    "status": "completed",
                    "output": "Chấm dứt hợp đồng [1].",
                    "citations": [{"evidence_id": "a", "document_id": "d80"}],
                },
                "t2": {
                    "status": "completed",
                    "output": "Phần tử [0] và mục [7] của bảng, theo quyết định [1].",
                    "citations": [{"evidence_id": "b", "document_id": "d87"}],
                },
            },
        },
    )

    assert "Phần tử [0] và mục [7] của bảng, theo quyết định [2]." in result.message
