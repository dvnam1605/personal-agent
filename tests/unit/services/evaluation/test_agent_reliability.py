"""pass^k over repeated runs, and rejected approvals as candidate regression cases."""

from __future__ import annotations

from app.services.evaluation.agent_reliability import rejection_cases, reliability


def test_pass_hat_k_counts_only_scenarios_that_always_pass() -> None:
    card = reliability({"a": [True, True, True], "b": [True, False, True], "c": [False] * 3})
    assert card["k"] == 3 and card["scenarios"] == 3
    assert card["pass_at_1"] == round((1 + 2 / 3 + 0) / 3, 3)
    assert card["pass_hat_k"] == round(1 / 3, 3)
    assert card["flaky"] == ["b"]


def test_empty_runs() -> None:
    assert reliability({})["scenarios"] == 0


def test_rejections_become_reviewable_cases() -> None:
    cases = rejection_cases(
        [
            {
                "request": "Đặt lịch họp với Lan",
                "tool_name": "calendar.create_event",
                "parameters": {"summary": "Họp", "attendees": ["lan@example.com"]},
                "reason": "sai giờ",
            },
            {"request": "  ", "tool_name": "gmail.create_draft"},
        ]
    )
    assert len(cases) == 1
    assert cases[0]["turns"] == ["Đặt lịch họp với Lan"]
    assert cases[0]["rejected_proposal"]["reason"] == "sai giờ"
    assert cases[0]["rejected_proposal"]["parameter_names"] == ["attendees", "summary"]
    assert "lan@example.com" not in str(cases)
    assert cases[0]["expect"] == {"needs_review": True}
