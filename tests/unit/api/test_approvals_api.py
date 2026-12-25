"""Unit tests for approvals REST API endpoints (spec P18-04)."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from starlette.types import Message, Receive, Scope, Send

from app.api.dependencies import get_current_user_id
from app.api.routes.approvals import get_approval_execution_service
from app.api.routes.approvals import router as approvals_router
from app.domain.enums import ActionRiskLevel
from app.domain.models import ProposedAction, ToolExecutionMetadata, ToolInput, ToolResult
from app.infrastructure.db import session as db_session_module
from app.infrastructure.db.base import Base
from app.infrastructure.db.models import User
from app.infrastructure.db.session import get_db_session
from app.services.approvals import ApprovalRequestService
from app.services.approvals.execution import ApprovalExecutionService
from app.services.platform.run_persistence import RunPersistenceService


@pytest.fixture
async def db_engine():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest.fixture
async def db_session(db_engine) -> AsyncIterator[AsyncSession]:
    session_factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with session_factory() as session:
        yield session


@pytest.fixture
def app(db_session: AsyncSession) -> FastAPI:
    app = FastAPI()
    app.include_router(approvals_router)

    app.dependency_overrides[get_db_session] = lambda: db_session
    app.dependency_overrides[get_current_user_id] = lambda: "test-user-123"
    return app


@pytest.mark.asyncio
async def test_list_pending_approvals_api(app: FastAPI, db_session: AsyncSession) -> None:
    user = User(id="test-user-123", email="approver@example.com")
    db_session.add(user)
    await db_session.flush()

    run = await RunPersistenceService.create_run(
        db_session,
        run_id="run_api_1",
        user_id=user.id,
        request="Test request",
        route_type="direct_specialist",
        domains=["communication"],
        complexity="direct",
        correlation_id="corr_api_1",
    )

    action = ProposedAction(
        action_type="send_email",
        description="Send message to customer",
        target="customer@example.com",
        tool_name="gmail.send",
        parameters={"to": "customer@example.com", "subject": "Hi"},
        risk_level=ActionRiskLevel.HIGH_IMPACT_WRITE,
        requires_approval=True,
    )

    req = await ApprovalRequestService.create_request(db_session, run.id, action)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/approvals/pending")
        assert response.status_code == 200
        data = response.json()
        assert len(data) >= 1
        assert any(item["id"] == req.id for item in data)


@pytest.mark.asyncio
async def test_approve_mutation_api(app: FastAPI, db_session: AsyncSession) -> None:
    user = User(id="test-user-123", email="approver@example.com")
    db_session.add(user)
    await db_session.flush()

    run = await RunPersistenceService.create_run(
        db_session,
        run_id="run_api_2",
        user_id=user.id,
        request="Test request",
        route_type="direct_specialist",
        domains=["communication"],
        complexity="direct",
        correlation_id="corr_api_2",
    )

    action = ProposedAction(
        action_type="send_email",
        description="Send email",
        tool_name="gmail.send",
        parameters={"to": "client@example.com"},
        risk_level=ActionRiskLevel.HIGH_IMPACT_WRITE,
        requires_approval=True,
    )
    req = await ApprovalRequestService.create_request(db_session, run.id, action)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            f"/approvals/{req.id}/approve",
            json={"reason": "Verified recipient"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["approval_id"] == req.id
        assert data["status"] == "approved"
        assert data["approved"] is True
        assert data["token"] is not None
        assert data["token"].startswith("appr_")


@pytest.mark.asyncio
async def test_deny_mutation_api(app: FastAPI, db_session: AsyncSession) -> None:
    user = User(id="test-user-123", email="approver@example.com")
    db_session.add(user)
    await db_session.flush()

    run = await RunPersistenceService.create_run(
        db_session,
        run_id="run_api_3",
        user_id=user.id,
        request="Test request",
        route_type="direct_specialist",
        domains=["communication"],
        complexity="direct",
        correlation_id="corr_api_3",
    )

    action = ProposedAction(
        action_type="delete_event",
        description="Delete important event",
        tool_name="calendar.delete_event",
        risk_level=ActionRiskLevel.IRREVERSIBLE,
        requires_approval=True,
    )
    req = await ApprovalRequestService.create_request(db_session, run.id, action)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            f"/approvals/{req.id}/deny",
            json={"reason": "Do not delete", "outcome": "rejected"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["approval_id"] == req.id
        assert data["status"] == "rejected"
        assert data["approved"] is False
        assert data["reason"] == "Do not delete"


@pytest.mark.asyncio
async def test_cross_user_approval_is_not_found(app: FastAPI, db_session: AsyncSession) -> None:
    """Another user's approval answers 404, like a missing one, so ids cannot be probed."""
    user = User(id="other-user-999", email="other@example.com")
    db_session.add(user)
    await db_session.flush()

    run = await RunPersistenceService.create_run(
        db_session,
        run_id="run_other_user",
        user_id=user.id,
        request="Other request",
        route_type="direct_specialist",
        domains=["communication"],
        complexity="direct",
        correlation_id="corr_other_user",
    )

    action = ProposedAction(
        action_type="delete_event",
        description="Delete event",
        tool_name="calendar.delete_event",
        risk_level=ActionRiskLevel.IRREVERSIBLE,
        requires_approval=True,
    )
    req = await ApprovalRequestService.create_request(db_session, run.id, action)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # app has user_id="test-user-123", but approval belongs to "other-user-999"
        res_approve = await client.post(f"/approvals/{req.id}/approve")
        assert res_approve.status_code == 404

        res_deny = await client.post(f"/approvals/{req.id}/deny")
        assert res_deny.status_code == 404

        res_missing = await client.post("/approvals/does-not-exist/deny")
        assert res_missing.status_code == 404
        assert res_missing.json()["detail"] == res_deny.json()["detail"]

        res_long = await client.post(f"/approvals/{req.id}/deny", json={"reason": "x" * 2001})
        assert res_long.status_code == 422


@pytest.mark.asyncio
async def test_approve_idempotent_does_not_remint(app: FastAPI, db_session: AsyncSession) -> None:
    """Repeated approve requests do not issue a second execution token (N4)."""
    user = User(id="test-user-123", email="approver@example.com")
    db_session.add(user)
    await db_session.flush()

    run = await RunPersistenceService.create_run(
        db_session,
        run_id="run_idemp_token",
        user_id=user.id,
        request="Test token persistence",
        route_type="direct_specialist",
        domains=["communication"],
        complexity="direct",
        correlation_id="corr_idemp_token",
    )

    action = ProposedAction(
        action_type="send_email",
        description="Send message",
        tool_name="gmail.send",
        parameters={"to": "client@example.com", "body": "Hi"},
        risk_level=ActionRiskLevel.HIGH_IMPACT_WRITE,
        requires_approval=True,
    )
    req = await ApprovalRequestService.create_request(db_session, run.id, action)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res1 = await client.post(f"/approvals/{req.id}/approve")
        assert res1.status_code == 200
        token1 = res1.json()["token"]
        assert token1 is not None

        res2 = await client.post(f"/approvals/{req.id}/approve")
        assert res2.status_code == 409
        assert "đã được cấp" in res2.json()["detail"]


@pytest.mark.asyncio
async def test_list_pending_approvals_is_scoped_to_current_user(
    app: FastAPI, db_session: AsyncSession
) -> None:
    """GET /approvals/pending must not leak another user's requests (M4)."""
    mine = User(id="test-user-123", email="me@example.com")
    other = User(id="other-user-999", email="other@example.com")
    db_session.add_all([mine, other])
    await db_session.flush()

    my_run = await RunPersistenceService.create_run(
        db_session,
        run_id="run_list_mine",
        user_id=mine.id,
        request="Mine",
        route_type="direct_specialist",
        domains=["communication"],
        complexity="direct",
        correlation_id="corr_list_mine",
    )
    other_run = await RunPersistenceService.create_run(
        db_session,
        run_id="run_list_other",
        user_id=other.id,
        request="Other",
        route_type="direct_specialist",
        domains=["communication"],
        complexity="direct",
        correlation_id="corr_list_other",
    )

    action = ProposedAction(
        action_type="send_email",
        description="Send",
        tool_name="gmail.send",
        risk_level=ActionRiskLevel.HIGH_IMPACT_WRITE,
        requires_approval=True,
    )
    mine_req = await ApprovalRequestService.create_request(db_session, my_run.id, action)
    other_req = await ApprovalRequestService.create_request(db_session, other_run.id, action)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/approvals/pending")
        assert response.status_code == 200
        ids = {item["id"] for item in response.json()}
        assert mine_req.id in ids
        assert other_req.id not in ids


def _calendar_create_action() -> ProposedAction:
    return ProposedAction(
        action_type="create_event",
        description="Create calendar event",
        tool_name="calendar.create_event",
        parameters={
            "summary": "Họp",
            "start": "2026-09-11T10:00:00+07:00",
            "end": "2026-09-11T11:00:00+07:00",
            "timezone": "Asia/Ho_Chi_Minh",
            "attendees": [],
        },
        risk_level=ActionRiskLevel.HIGH_IMPACT_WRITE,
        requires_approval=True,
    )


async def _seed_calendar_approval(db_session: AsyncSession, run_id: str):
    user = User(id="test-user-123", email="approver@example.com")
    db_session.add(user)
    await db_session.flush()
    await RunPersistenceService.create_run(
        db_session,
        run_id=run_id,
        user_id=user.id,
        request="Tạo lịch họp lúc 10h sáng mai",
        route_type="direct_specialist",
        domains=["calendar"],
        complexity="direct",
        correlation_id=f"corr-{run_id}",
    )
    req = await ApprovalRequestService.create_request(db_session, run_id, _calendar_create_action())
    return req


@pytest.mark.asyncio
async def test_approve_with_execute_runs_calendar_and_hides_token(
    app: FastAPI, db_session: AsyncSession
) -> None:
    req = await _seed_calendar_approval(db_session, "run_exec_once")
    captured: list[ToolInput] = []

    async def calendar_execute(tool_input: ToolInput, context) -> ToolResult:
        captured.append(tool_input)
        assert context.approval_token is not None
        assert context.approval_token.startswith("appr_")
        return ToolResult(
            tool_name=tool_input.tool_name,
            success=True,
            output={"id": "evt-live", "summary": "Họp"},
            metadata=ToolExecutionMetadata(tool_name=tool_input.tool_name, latency_ms=1.0),
        )

    app.dependency_overrides[get_approval_execution_service] = lambda: ApprovalExecutionService(
        calendar_execute=calendar_execute
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            f"/approvals/{req.id}/approve",
            json={"execute": True},
        )
    assert response.status_code == 200
    data = response.json()
    assert data["approved"] is True
    assert data["token"] is None
    assert data["executed"] is True
    assert data["execution"]["id"] == "evt-live"
    assert captured == [
        ToolInput(
            tool_name="calendar.create_event",
            arguments={
                "summary": "Họp",
                "start": "2026-09-11T10:00:00+07:00",
                "end": "2026-09-11T11:00:00+07:00",
                "timezone": "Asia/Ho_Chi_Minh",
                "attendees": [],
            },
        )
    ]
    run = await RunPersistenceService.get_run(db_session, "run_exec_once")
    assert run is not None
    assert run.status == "completed"


@pytest.mark.asyncio
async def test_approve_then_execute_endpoint(app: FastAPI, db_session: AsyncSession) -> None:
    req = await _seed_calendar_approval(db_session, "run_exec_two_step")
    captured: list[str] = []

    async def calendar_execute(tool_input: ToolInput, context) -> ToolResult:
        captured.append(tool_input.tool_name)
        assert "timezone" in tool_input.arguments
        assert "time_zone" not in tool_input.arguments
        return ToolResult(
            tool_name=tool_input.tool_name,
            success=True,
            output={"id": "evt-2", "summary": "Họp"},
            metadata=ToolExecutionMetadata(tool_name=tool_input.tool_name, latency_ms=1.0),
        )

    app.dependency_overrides[get_approval_execution_service] = lambda: ApprovalExecutionService(
        calendar_execute=calendar_execute
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        approved = await client.post(f"/approvals/{req.id}/approve")
        assert approved.status_code == 200
        token = approved.json()["token"]
        assert token is not None
        assert approved.json()["executed"] is False

        executed = await client.post(
            f"/approvals/{req.id}/execute",
            json={"token": token},
        )
    assert executed.status_code == 200
    body = executed.json()
    assert body["token"] is None
    assert body["executed"] is True
    assert captured == ["calendar.create_event"]
    run = await RunPersistenceService.get_run(db_session, "run_exec_two_step")
    assert run is not None
    assert run.status == "completed"


@pytest.mark.asyncio
async def test_lost_response_after_execute_never_repeats_the_write(
    app: FastAPI, db_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the real session dependency, a response that cannot be sent keeps the decision."""
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    monkeypatch.setattr(db_session_module, "get_session_factory", lambda: factory)
    del app.dependency_overrides[get_db_session]
    async with factory() as session:
        approval_id = (await _seed_calendar_approval(session, "run_lost_response")).id
        await session.commit()
    writes: list[str] = []

    async def calendar_execute(tool_input: ToolInput, context) -> ToolResult:
        writes.append(tool_input.tool_name)
        return ToolResult(
            tool_name=tool_input.tool_name,
            success=True,
            output={"id": "evt-3", "summary": "Họp"},
            metadata=ToolExecutionMetadata(tool_name=tool_input.tool_name, latency_ms=1.0),
        )

    app.dependency_overrides[get_approval_execution_service] = lambda: ApprovalExecutionService(
        calendar_execute=calendar_execute
    )

    async def lossy_app(scope: Scope, receive: Receive, send: Send) -> None:
        async def broken_send(message: Message) -> None:
            raise OSError("connection lost")

        await app(scope, receive, broken_send)

    url = f"/approvals/{approval_id}/approve"
    async with AsyncClient(transport=ASGITransport(app=lossy_app), base_url="http://test") as lossy:
        with pytest.raises(OSError, match="connection lost"):
            await lossy.post(url, json={"execute": True})
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        retry = await client.post(url, json={"execute": True})
    assert retry.status_code == 409
    assert writes == ["calendar.create_event"]
