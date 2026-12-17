"""The SSE path finalises runs honestly and mirrors the JSON path's handlers and data."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.agents.declarations import CALENDAR_AGENT_NAME
from app.domain.enums import Complexity, Domain, RouteType, RunStatus
from app.domain.models.routing.route import RouteDecision
from app.infrastructure.db.base import Base
from app.infrastructure.db.models import AssistantRun, User
from app.integrations.google_tasks import TaskItem
from app.services.routing.query import QueryOrchestrator, QueryResult, QueryRouteInfo

NOW = datetime(2026, 10, 27, 2, 0, tzinfo=UTC)


class FakeTasks:
    async def list_tasks(self, **_kwargs: Any) -> list[TaskItem]:
        return [TaskItem(id="t1", title="Gọi anh Nam", due=date(2026, 10, 25))]


@pytest.fixture
async def db_session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        session.add(User(id="user_a", email="a@x.vn"))
        await session.flush()
        yield session
    await engine.dispose()


def _orchestrator() -> QueryOrchestrator:
    async def tasks_for_user(_session: AsyncSession, _user_id: str) -> FakeTasks:
        return FakeTasks()

    return QueryOrchestrator(tasks_for_user=tasks_for_user, clock=lambda: NOW)


def _calendar_decision() -> RouteDecision:
    return RouteDecision(
        route_type=RouteType.DIRECT_SPECIALIST,
        target_agent=CALENDAR_AGENT_NAME,
        confidence=0.9,
        domains=[Domain.CALENDAR],
        complexity=Complexity.DIRECT,
    )


async def _only_run(session: AsyncSession) -> AssistantRun:
    runs = (await session.execute(AssistantRun.__table__.select())).all()
    assert len(runs) == 1
    run = await session.get(AssistantRun, runs[0].id)
    assert run is not None
    return run


async def test_client_disconnect_records_the_run_cancelled(db_session: AsyncSession) -> None:
    stream = _orchestrator().handle_stream(db_session, "user_a", "việc cần làm hôm nay?")
    first = await anext(stream)
    assert first.startswith("event: metadata")
    await stream.aclose()
    assert (await _only_run(db_session)).status == RunStatus.CANCELLED.value


async def test_failure_stores_a_generic_summary_and_logs(
    db_session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    orchestrator = _orchestrator()

    async def boom(*_args: Any, **_kwargs: Any) -> QueryResult | None:
        raise RuntimeError("secret connection string leaked")

    orchestrator._handle_command = boom  # type: ignore[method-assign]
    caplog.set_level(logging.ERROR)
    with pytest.raises(RuntimeError):
        async for _ in orchestrator.handle_stream(db_session, "user_a", "xin chào"):
            pass
    run = await _only_run(db_session)
    assert run.status == RunStatus.FAILED.value
    assert run.error_summary == "Query execution failed."
    assert "stream_query_failed" in caplog.text


async def test_command_results_send_their_data_like_the_json_path(
    db_session: AsyncSession,
) -> None:
    orchestrator = _orchestrator()
    json_result = await orchestrator.handle(db_session, "user_a", "việc cần làm hôm nay?")
    assert json_result.data
    chunks = [
        chunk
        async for chunk in orchestrator.handle_stream(db_session, "user_a", "việc cần làm hôm nay?")
    ]
    assert any(chunk.startswith("event: citations") and '"data"' in chunk for chunk in chunks)
    assert '"status": "completed"' in chunks[-1]


@pytest.mark.parametrize("streaming", [False, True])
async def test_routed_handlers_get_the_rewritten_follow_up(
    db_session: AsyncSession, streaming: bool
) -> None:
    orchestrator = _orchestrator()
    seen: list[str] = []

    async def triage(query: str, _history: Any) -> tuple[str, RouteDecision, None]:
        return "lịch họp ngày mai", _calendar_decision(), None

    async def calendar(
        _session: AsyncSession, _user: str, query: str, run_id: str, route: QueryRouteInfo
    ) -> QueryResult:
        seen.append(query)
        return QueryResult(run_id=run_id, status="completed", message="ok", route=route)

    orchestrator._triage_in_context = triage  # type: ignore[method-assign]
    orchestrator._handle_calendar = calendar  # type: ignore[method-assign]
    if streaming:
        async for _ in orchestrator.handle_stream(db_session, "user_a", "còn ngày mai?"):
            pass
    else:
        await orchestrator.handle(db_session, "user_a", "còn ngày mai?")
    assert seen == ["lịch họp ngày mai"]


async def test_ensure_user_creates_a_placeholder_once(db_session: AsyncSession) -> None:
    await QueryOrchestrator.ensure_user(db_session, "user_b")
    await QueryOrchestrator.ensure_user(db_session, "user_b")
    user = await db_session.get(User, "user_b")
    assert user is not None and user.email == "user_b@users.local"


async def test_finished_text_is_paced_in_a_bounded_number_of_pieces(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.routing.query import streaming
    from app.services.routing.query.models import route_info

    slept: list[float] = []

    async def record(delay: float) -> None:
        slept.append(delay)

    monkeypatch.setattr(streaming.asyncio, "sleep", record)
    orchestrator = _orchestrator()
    long_text = " ".join(f"từ{i}" for i in range(900))

    async def reply(*_args: Any, **_kwargs: Any) -> QueryResult:
        return QueryResult(
            run_id="r",
            status="completed",
            message=long_text,
            route=route_info(_calendar_decision()),
        )

    orchestrator._handle_command = reply  # type: ignore[method-assign]
    chunks = [c async for c in orchestrator.handle_stream(db_session, "user_a", "xin chào")]
    tokens = [c for c in chunks if c.startswith("event: token")]
    assert len(tokens) <= streaming._PACED_PIECES_MAX
    assert sum(slept) <= streaming._PACED_SECONDS + 1e-6
    assert "từ0 " in tokens[0] and "từ899" in tokens[-1]


async def test_done_event_reports_stage_timings_and_model_calls(db_session: AsyncSession) -> None:
    import json

    chunks = [
        c
        async for c in _orchestrator().handle_stream(db_session, "user_a", "việc cần làm hôm nay?")
    ]
    measured = json.loads(chunks[-1].split("data: ", 1)[1])["metrics"]
    assert {"history", "triage"} <= measured["stage_seconds"].keys()
    assert measured["llm_calls"] == sum(measured["llm_calls_by_kind"].values())
    assert measured["judge_calls"] == 0
    assert measured["total_seconds"] >= measured["first_token_seconds"] >= 0


@pytest.mark.parametrize("final", ["Xin chào bạn", "Bản tóm tắt thay thế"])
async def test_text_a_handler_writes_live_is_streamed_once(
    db_session: AsyncSession, final: str
) -> None:
    """Live pieces reach the client as written; a different final text replaces them."""
    import json

    from app.core.live_tokens import emit_token

    orchestrator = _orchestrator()

    async def triage(query: str, _history: Any) -> tuple[str, RouteDecision, None]:
        return query, _calendar_decision(), None

    async def calendar(
        _session: AsyncSession, _user: str, _query: str, run_id: str, route: QueryRouteInfo
    ) -> QueryResult:
        emit_token("Xin chào ")
        emit_token("bạn")
        return QueryResult(run_id=run_id, status="completed", message=final, route=route)

    orchestrator._triage_in_context = triage  # type: ignore[method-assign]
    orchestrator._handle_calendar = calendar  # type: ignore[method-assign]
    chunks = [c async for c in orchestrator.handle_stream(db_session, "user_a", "lịch mai?")]
    tokens = [json.loads(c.split("data: ", 1)[1])["delta"] for c in chunks if "event: token" in c]
    assert tokens == ["Xin chào ", "bạn"]
    replaced = [json.loads(c.split("data: ", 1)[1]) for c in chunks if "event: citations" in c]
    assert [r.get("answer") for r in replaced] == ([] if final == "Xin chào bạn" else [final])


async def test_progress_a_handler_reports_is_sent_as_status_events(
    db_session: AsyncSession,
) -> None:
    """Status lines arrive before the answer and are not part of its text."""
    import json

    from app.core.live_tokens import emit_status

    orchestrator = _orchestrator()

    async def triage(query: str, _history: Any) -> tuple[str, RouteDecision, None]:
        return query, _calendar_decision(), None

    async def calendar(
        _session: AsyncSession, _user: str, _query: str, run_id: str, route: QueryRouteInfo
    ) -> QueryResult:
        emit_status("Đang lập kế hoạch các bước…")
        emit_status("Đang thực hiện: Xem lịch")
        return QueryResult(run_id=run_id, status="completed", message="Không có lịch.", route=route)

    orchestrator._triage_in_context = triage  # type: ignore[method-assign]
    orchestrator._handle_calendar = calendar  # type: ignore[method-assign]
    chunks = [c async for c in orchestrator.handle_stream(db_session, "user_a", "lịch mai?")]
    events = [c.split("\n", 1)[0].removeprefix("event: ") for c in chunks]
    statuses = [
        json.loads(c.split("data: ", 1)[1])["message"] for c in chunks if "event: status" in c
    ]
    assert statuses == ["Đang lập kế hoạch các bước…", "Đang thực hiện: Xem lịch"]
    assert events.index("status") < events.index("token")
    text = "".join(
        json.loads(c.split("data: ", 1)[1])["delta"] for c in chunks if "event: token" in c
    )
    assert text == "Không có lịch."


def _record_commits(session: AsyncSession, events: list[str]) -> None:
    commit = session.commit

    async def recording_commit() -> None:
        events.append("commit")
        await commit()

    session.commit = recording_commit  # type: ignore[method-assign]


async def test_the_turn_and_run_are_committed_before_done(db_session: AsyncSession) -> None:
    events: list[str] = []
    _record_commits(db_session, events)
    async for chunk in _orchestrator().handle_stream(db_session, "user_a", "việc cần làm hôm nay?"):
        if chunk.startswith("event: done"):
            events.append("done")
            assert (await _only_run(db_session)).status == RunStatus.COMPLETED.value
    assert "commit" in events and events.index("commit") < events.index("done")


async def test_an_approval_is_committed_before_its_id_is_streamed(
    db_session: AsyncSession,
) -> None:
    orchestrator = _orchestrator()
    route = QueryRouteInfo(route_type=RouteType.DIRECT_SPECIALIST, confidence=1.0, domains=[])

    async def approval(*_args: Any, **_kwargs: Any) -> QueryResult | None:
        return QueryResult(
            run_id="r", status="needs_approval", message="Cần duyệt", route=route, approval_id="ap1"
        )

    orchestrator._handle_command = approval  # type: ignore[method-assign]
    events: list[str] = []
    _record_commits(db_session, events)
    async for chunk in orchestrator.handle_stream(db_session, "user_a", "gửi mail cho Lan"):
        if chunk.startswith("event: citations") and "ap1" in chunk:
            events.append("approval_id")
    assert events.index("commit") < events.index("approval_id")


async def test_a_failed_run_is_recorded_without_its_half_done_work(
    db_session: AsyncSession,
) -> None:
    orchestrator = _orchestrator()

    async def half_done(session: AsyncSession, *_args: Any, **_kwargs: Any) -> QueryResult | None:
        session.add(User(id="ghost", email="ghost@x.vn"))
        await session.flush()
        raise RuntimeError("boom")

    orchestrator._handle_command = half_done  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        async for _ in orchestrator.handle_stream(db_session, "user_a", "xin chào"):
            pass
    await db_session.rollback()
    assert (await _only_run(db_session)).status == RunStatus.FAILED.value
    assert await db_session.get(User, "ghost") is None


async def test_a_knowledge_answer_reports_its_steps_and_times_the_commands(
    db_session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    orchestrator = QueryOrchestrator()

    async def answered(*_args: Any, **_kwargs: Any) -> Any:
        yield {"type": "status", "message": "Đang soạn câu trả lời…"}
        yield {"type": "token", "delta": "Có [1]."}
        yield {"type": "citations", "citations": [], "status": "SUFFICIENT"}

    orchestrator._run_retrieval_stream = answered  # type: ignore[method-assign]
    caplog.set_level(logging.INFO)
    statuses = [
        chunk
        async for chunk in orchestrator.handle_stream(
            db_session, "user_a", "Tài liệu nói gì về quy chế làm việc?"
        )
        if chunk.startswith("event: status")
    ]
    assert ["Đang tìm trong tài liệu…" in statuses[0], "Đang soạn câu trả lời…" in statuses[1]] == [
        True,
        True,
    ]
    assert "'commands'" in caplog.text


async def test_a_question_during_warmup_says_the_models_are_loading(
    db_session: AsyncSession,
) -> None:
    from app.core import warmup

    orchestrator = QueryOrchestrator()

    async def answered(*_args: Any, **_kwargs: Any) -> Any:
        yield {"type": "citations", "citations": [], "status": "SUFFICIENT"}

    orchestrator._run_retrieval_stream = answered  # type: ignore[method-assign]
    warmup.begin_warmup()
    try:
        chunks = [
            chunk
            async for chunk in orchestrator.handle_stream(
                db_session, "user_a", "Tài liệu nói gì về quy chế làm việc?"
            )
        ]
    finally:
        warmup.mark_warm()
    assert any("đang nạp mô hình" in chunk for chunk in chunks if chunk.startswith("event: status"))
