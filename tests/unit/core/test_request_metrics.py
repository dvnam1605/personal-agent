"""Stage timings and model-call counts collected for one request."""

from __future__ import annotations

import asyncio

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
