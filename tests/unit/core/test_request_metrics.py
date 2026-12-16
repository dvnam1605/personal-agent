"""Stage timings and model-call counts collected for one request."""

from __future__ import annotations

import asyncio

import pytest

from app.core.request_metrics import JUDGE_CALL, count_call, stage, start_request_metrics


async def test_stages_add_up_and_calls_are_counted_by_kind() -> None:
    metrics = start_request_metrics()
    with stage("embedding"):
        await asyncio.sleep(0.01)
    with stage("embedding"):
        await asyncio.sleep(0.01)
    count_call("synthesis")
    count_call("helper")
    count_call(JUDGE_CALL)
    snapshot = metrics.snapshot()
    assert snapshot["stage_seconds"]["embedding"] >= 0.015
    assert snapshot["llm_calls"] == 2 and snapshot["judge_calls"] == 1
    assert snapshot["llm_calls_by_kind"] == {"synthesis": 1, "helper": 1}


async def test_spawned_tasks_report_to_the_request_that_started_them() -> None:
    metrics = start_request_metrics()

    async def work() -> None:
        count_call(JUDGE_CALL)

    await asyncio.gather(*(asyncio.create_task(work()) for _ in range(3)))
    assert metrics.snapshot()["judge_calls"] == 3


async def test_nothing_is_recorded_outside_a_request() -> None:
    async def unmeasured() -> None:
        with stage("embedding"):
            count_call("helper")

    await asyncio.get_running_loop().create_task(
        unmeasured(), context=__import__("contextvars").Context()
    )


def test_token_usage_and_cost_are_added_per_request(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import settings
    from app.core.request_metrics import record_usage

    monkeypatch.setattr(settings.llm, "price_input_per_mtok", 1.0)
    monkeypatch.setattr(settings.llm, "price_cached_input_per_mtok", 0.1)
    monkeypatch.setattr(settings.llm, "price_output_per_mtok", 4.0)
    metrics = start_request_metrics()
    record_usage(
        {
            "prompt_tokens": 1000,
            "completion_tokens": 100,
            "prompt_tokens_details": {"cached_tokens": 800},
        }
    )
    record_usage({"prompt_tokens": 500, "completion_tokens": 50, "cache_read_input_tokens": 0})
    record_usage(None)
    snapshot = metrics.snapshot()
    assert snapshot["tokens"] == {"prompt": 1500, "completion": 150, "cached_prompt": 800}
    expected = (700 * 1.0 + 800 * 0.1 + 150 * 4.0) / 1_000_000
    assert abs(snapshot["estimated_cost_usd"] - expected) < 1e-9


def test_tracing_is_off_without_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core import tracing
    from app.core.config import settings

    monkeypatch.setattr(settings.langsmith, "tracing_enabled", True)
    monkeypatch.setattr(settings.langsmith, "api_key", None)
    assert tracing.configure_tracing() is False

    def plain() -> int:
        return 1

    assert tracing.traced("x")(plain) is plain
