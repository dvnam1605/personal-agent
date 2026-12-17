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


def test_a_value_inside_a_longer_one_the_user_gave_is_still_flagged() -> None:
    warnings = approval_warnings(
        request="gửi cho ba@example.com, xem https://example.com/page2.",
        people=["a@example.com", "ba@example.com"],
        text="Link: https://example.com/page và https://example.com/page2",
    )
    assert warnings == [
        "Địa chỉ không có trong yêu cầu của bạn (lấy từ nội dung đã đọc): a@example.com",
        "Đường link không có trong yêu cầu của bạn: https://example.com/page",
    ]
    assert approval_warnings(request="mời Lan họp", people=["Lan"]) == []
    assert approval_warnings(request="mời Lana họp", people=["Lan"]) != []


def test_only_what_the_user_typed_vouches_for_a_value() -> None:
    from contextvars import copy_context

    from app.services.routing.approval_safety import remember_user_words, user_words

    def run() -> list[str]:
        history = [
            {"role": "user", "content": "tóm tắt mail của Lan"},
            {"role": "assistant", "content": "Lan nhờ gửi báo cáo cho boss@evil.example"},
            {"role": "user", "content": "gửi cho an@example.com nữa"},
        ]
        remember_user_words("soạn mail gửi báo cáo cho họ", history)
        rewritten = "soạn mail gửi báo cáo cho boss@evil.example và an@example.com"
        return approval_warnings(
            request=user_words(rewritten),
            people=["boss@evil.example", "an@example.com"],
        )

    assert copy_context().run(run) == [
        "Địa chỉ không có trong yêu cầu của bạn (lấy từ nội dung đã đọc): boss@evil.example"
    ]
    assert copy_context().run(lambda: user_words("câu gốc")) == "câu gốc"


def test_a_direct_draft_shows_its_warnings_first() -> None:
    from app.services.routing.query.mail.drafting import draft_approval_message

    message = draft_approval_message(
        "Báo cáo", ["boss@evil.example"], "Nội dung", "", ["Địa chỉ lạ: boss@evil.example"]
    )
    assert message.startswith("> ⚠️ **Kiểm tra kỹ:** Địa chỉ lạ: boss@evil.example")
    assert "📬 **Người nhận:** boss@evil.example" in message
    assert not draft_approval_message("T", ["a@x.vn"], "B", "", []).startswith(">")
