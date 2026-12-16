"""Specialist write proposals are rebuilt by validated constructors before approval."""

from __future__ import annotations

import pytest

from app.agents.specialist.report import PROPOSABLE_TOOLS
from app.domain.enums import ActionRiskLevel
from app.domain.errors import ValidationError
from app.services.routing.agentic_proposals import (
    SUPPORTED_TOOLS,
    build_proposal,
    pick_proposal,
    proposal_message,
)


def test_every_tool_a_specialist_may_propose_can_be_approved() -> None:
    assert set(PROPOSABLE_TOOLS) == set(SUPPORTED_TOOLS)


def test_a_draft_is_preferred_over_other_proposals() -> None:
    state = {
        "needs_approval": [
            {"proposed_action": {"tool_name": "tasks.create", "arguments": {"title": "x"}}},
            {"proposed_action": {"tool_name": "gmail.create_draft", "arguments": {"to": "a"}}},
            {"proposed_action": {"tool_name": "drive.delete_file", "arguments": {}}},
        ]
    }
    assert pick_proposal(state) == ("gmail.create_draft", {"to": "a"})


def test_unsupported_proposals_are_not_picked() -> None:
    state = {"needs_approval": [{"proposed_action": {"tool_name": "drive.share", "arguments": {}}}]}
    assert pick_proposal(state) is None


def test_event_deletion_is_marked_irreversible() -> None:
    proposal = build_proposal("calendar.delete_event", {"event_id": "ev1"})
    assert proposal.risk_level is ActionRiskLevel.IRREVERSIBLE
    assert proposal.requires_approval


def test_task_proposal_and_message() -> None:
    proposal = build_proposal("tasks.create", {"title": "Nộp báo cáo", "due": "2026-12-20"})
    assert proposal.parameters == {"title": "Nộp báo cáo", "due": "2026-12-20"}
    message = proposal_message("Đã tìm thấy hạn nộp.", proposal)
    assert message.startswith("Đã tìm thấy hạn nộp.")
    assert "Duyệt" in message


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("tasks.create", {}),
        ("tasks.complete", {"title": "x"}),
        ("calendar.update_event", {"event_id": "ev1"}),
        ("drive.delete_file", {"file_id": "f"}),
    ],
)
def test_incomplete_or_unknown_proposals_raise(tool: str, arguments: dict) -> None:
    with pytest.raises(ValidationError):
        build_proposal(tool, arguments)
