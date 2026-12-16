"""Write proposals are scoped to the request, and untrusted values are flagged for review."""

from __future__ import annotations

from app.services.routing.approval_safety import (
    approval_warnings,
    proposal_in_scope,
    warning_block,
)


def test_a_write_needs_its_domain_in_the_route_or_the_plan() -> None:
    assert proposal_in_scope("gmail.create_draft", ["communication"])
    assert proposal_in_scope("gmail.create_draft", ["knowledge_research"], ["CommunicationAgent"])
    assert not proposal_in_scope(
        "calendar.create_event", ["knowledge_research"], ["CommunicationAgent"]
    )
    assert not proposal_in_scope("gmail.create_draft", [])
    assert proposal_in_scope("tasks.create", [])


def test_values_the_user_did_not_give_are_flagged() -> None:
    warnings = approval_warnings(
        request="Tóm tắt mail của An rồi soạn email gửi an@example.com",
        personal="Sếp: boss@example.com",
        people=["an@example.com", "boss@example.com", "attacker@evil.test"],
        text="Xem chi tiết tại https://evil.test/login và https://example.com",
    )
    assert len(warnings) == 2
    assert "attacker@evil.test" in warnings[0] and "an@example.com" not in warnings[0]
    assert "https://evil.test/login" in warnings[1]
    assert warning_block(warnings).count("⚠️") == 2


def test_nothing_is_flagged_when_everything_came_from_the_user() -> None:
    assert approval_warnings(request="gửi cho an@example.com", people=["AN@example.com"]) == []
    assert warning_block([]) == ""
