"""Unit tests for the recordings endpoints: the whole life of one recording, and ownership."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.api.routes.documents as documents_module
import app.api.routes.recordings as recordings_module
from app.api.dependencies import get_current_user_id
from app.core.config import settings
from app.domain.errors import AppError
from app.infrastructure.db.base import Base
from app.infrastructure.db.models import GeneratedDocument, Recording, User
from app.infrastructure.db.session import get_db_session

OGG = b"OggS" + b"\x00" * 60
NEW = {"title": "Họp tuần", "recorded_at": "2026-12-30T09:00:00+07:00"}


async def _app_error(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, AppError)
    return JSONResponse(status_code=exc.status_code, content=exc.to_dict())


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as opened:
        opened.add_all([User(id="user_a", email="a@x.vn"), User(id="user_b", email="b@x.vn")])
        await opened.commit()
        yield opened
    await engine.dispose()


@pytest.fixture
async def client(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> AsyncIterator[AsyncClient]:
    monkeypatch.setattr(settings.recording, "folder", str(tmp_path))
    monkeypatch.setattr(recordings_module, "recordings_available", lambda: True)
    app = FastAPI()
    app.include_router(recordings_module.router)
    app.include_router(documents_module.router)
    app.add_exception_handler(AppError, _app_error)
    app.dependency_overrides[get_db_session] = lambda: session
    app.dependency_overrides[get_current_user_id] = lambda: client_user["id"]
    client_user = {"id": "user_a"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as opened:
        opened.headers["x-test"] = "1"
        opened.event_hooks["request"].append(
            lambda request: _switch(client_user, request.headers.get("x-as"))
        )
        yield opened


async def _switch(user: dict[str, str], wanted: str | None) -> None:
    user["id"] = wanted or "user_a"


async def _finished(session: AsyncSession, recording_id: str, folder: Path) -> Recording:
    """Put the recording in the state the worker leaves it in."""
    row = await session.get(Recording, recording_id)
    assert row is not None
    (folder / f"{row.id}.m4a").write_bytes(b"audio")
    row.status, row.audio_file, row.seconds = "done", f"{row.id}.m4a", 5.0
    row.turns = [
        {"start": 0, "end": 2, "speaker": 0, "text": "Xin chào."},
        {"start": 2, "end": 5, "speaker": 1, "text": "Chào anh."},
    ]
    row.summary = {"summary": "Người 1 chào.", "decisions": [], "action_items": []}
    await session.commit()
    return row


async def test_a_recording_from_upload_to_report(
    client: AsyncClient, session: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    created = await client.post("/recordings", json=NEW)
    assert created.status_code == 201 and created.json()["status"] == "uploading"
    url = f"/recordings/{created.json()['id']}"
    assert (await client.put(f"{url}/audio?offset=0", content=OGG)).json() == {"size": 64}
    repeated = await client.put(f"{url}/audio?offset=0", content=OGG)
    assert repeated.status_code == 409 and repeated.json()["error"]["details"] == {"size": 64}
    assert (await client.get(f"{url}/audio")).status_code == 404  # not playable yet
    queued = (await client.post(f"{url}/process", json={"speakers": 2})).json()
    assert (queued["status"], queued["can_process"]) == ("queued", False)
    assert (
        await client.post(f"{url}/reports", json={"kind": "meeting_minutes"})
    ).status_code == 409
    assert (await client.post(f"{url}/summary")).status_code == 409

    await _finished(session, created.json()["id"], tmp_path)
    listed = (await client.get("/recordings")).json()
    assert listed["available"] and [item["status"] for item in listed["items"]] == ["done"]
    assert (await client.get(f"{url}/audio")).content == b"audio"

    named = (await client.patch(url, json={"names": {"0": "Nam"}, "title": "Họp"})).json()
    assert named["speakers"] == {"0": "Nam", "1": "Người 2"} and named["title"] == "Họp"
    assert named["summary"]["summary"] == "Nam chào." and not named["summary_stale"]
    edited = (await client.patch(f"{url}/turns/1", json={"text": "Chào Nam."})).json()
    assert edited["turns"][1]["text"] == "Chào Nam." and edited["summary_stale"]

    async def summary(_recording: Recording) -> dict[str, Any]:
        return {"summary": "Mới.", "decisions": [], "action_items": []}

    monkeypatch.setattr(recordings_module, "write_summary", summary)
    again = (await client.post(f"{url}/summary")).json()
    assert again["summary"]["summary"] == "Mới." and not again["summary_stale"]
    merged = (await client.post(f"{url}/merge", json={"source": 1, "into": 0})).json()
    assert merged["speakers"] == {"0": "Nam"}

    class Writer:
        async def write(self, _s: Any, _r: Any, kind: str, wishes: str) -> Any:
            return SimpleNamespace(id="doc1", title=f"{kind}:{wishes}")

    app: Any = client._transport.app  # type: ignore[attr-defined]
    app.dependency_overrides[recordings_module.get_report_writer] = Writer
    report = await client.post(
        f"{url}/reports", json={"kind": "conversation_report", "wishes": " ngắn "}
    )
    assert report.json() == {"document_id": "doc1", "title": "conversation_report:ngắn"}
    assert (await client.delete(url)).status_code == 204
    assert (await client.get(url)).status_code == 404 and not list(tmp_path.iterdir())


async def test_another_user_reaches_nothing(
    client: AsyncClient, session: AsyncSession, tmp_path: Path
) -> None:
    recording_id = (await client.post("/recordings", json=NEW)).json()["id"]
    await _finished(session, recording_id, tmp_path)
    url, other = f"/recordings/{recording_id}", {"x-as": "user_b"}
    calls: list[tuple[str, str, dict[str, Any]]] = [
        ("GET", url, {}),
        ("GET", f"{url}/audio", {}),
        ("PUT", f"{url}/audio?offset=0", {"content": OGG}),
        ("POST", f"{url}/process", {"json": {}}),
        ("PATCH", url, {"json": {"title": "x"}}),
        ("PATCH", f"{url}/turns/0", {"json": {"text": "x"}}),
        ("POST", f"{url}/merge", {"json": {"source": 0, "into": 1}}),
        ("POST", f"{url}/summary", {}),
        ("POST", f"{url}/reports", {"json": {"kind": "meeting_minutes"}}),
        ("DELETE", url, {}),
    ]
    for method, path, extra in calls:
        reply = await client.request(method, path, headers=other, **extra)
        assert reply.status_code == 404, (method, path)
    assert (await client.get("/recordings", headers=other)).json()["items"] == []
    assert (await client.get(url)).json()["title"] == "Họp tuần"


@pytest.mark.parametrize(
    "body",
    [
        {"title": " ", "recorded_at": NEW["recorded_at"]},
        {"title": "x", "recorded_at": "2026-12-30T09:00:00"},
        {**NEW, "status": "done"},
    ],
)
async def test_bad_requests_are_refused(client: AsyncClient, body: dict[str, Any]) -> None:
    assert (await client.post("/recordings", json=body)).status_code == 422


async def test_creating_needs_the_models(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(recordings_module, "recordings_available", lambda: False)
    assert (await client.post("/recordings", json=NEW)).status_code == 503


async def test_rewriting_a_report_section_goes_back_to_the_recording(
    client: AsyncClient, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = GeneratedDocument(
        id="doc1",
        user_id="user_a",
        template_key="conversation_report",
        title="Báo cáo",
        request="x",
        outline={"recording_id": "rec1"},
        sections=[{"heading": "I", "text": "cũ", "status": "ok"}],
        status="done",
    )
    session.add(row)
    await session.commit()

    async def rewrite(_self: Any, _session: Any, owned: Any, index: int, feedback: str) -> Any:
        if index:
            raise IndexError(index)
        owned.sections = [{"heading": "I", "text": feedback, "status": "ok"}]
        return owned

    monkeypatch.setattr(documents_module.RecordingReportWriter, "rewrite_section", rewrite)
    reply = await client.post("/documents/doc1/sections/0/rewrite", json={"feedback": "ngắn hơn"})
    assert reply.json()["sections"][0]["text"] == "ngắn hơn"
    missing = await client.post("/documents/doc1/sections/5/rewrite", json={"feedback": "ngắn hơn"})
    assert missing.status_code == 404
