"""Shared fixtures: an in-memory database with two users and a private audio folder."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.infrastructure.db.base import Base
from app.infrastructure.db.models import Recording, User

RECORDED = datetime(2026, 12, 30, 2, 0, tzinfo=UTC)
TURNS: list[dict[str, Any]] = [
    {"start": 0.0, "end": 4.0, "speaker": 0, "text": "Ngân sách quý một là năm trăm triệu."},
    {"start": 4.2, "end": 6.0, "speaker": 1, "text": "Tôi gửi báo giá trước ngày hai mươi lăm."},
    {"start": 6.1, "end": 8.0, "speaker": 1, "text": "Anh Nam duyệt nhé."},
    {"start": 8.2, "end": 9.0, "speaker": 2, "text": "Đồng ý."},
]


@pytest.fixture(autouse=True)
def audio_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    folder = tmp_path / "recordings"
    monkeypatch.setattr(settings.recording, "folder", str(folder))
    monkeypatch.setenv("GENERATED_DOCS_DIR", str(tmp_path / "generated"))
    return folder


@pytest.fixture
async def sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    # One shared connection, so every session sees the same in-memory database.
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        session.add_all([User(id="user_a", email="a@x.vn"), User(id="user_b", email="b@x.vn")])
        await session.commit()
    yield factory
    await engine.dispose()


@pytest.fixture
async def session(sessions: async_sessionmaker[AsyncSession]) -> AsyncIterator[AsyncSession]:
    async with sessions() as opened:
        yield opened


@pytest.fixture
async def done(session: AsyncSession, audio_folder: Path) -> Recording:
    """A finished recording of three speakers, with its audio on disk."""
    recording = Recording(
        id="rec1",
        user_id="user_a",
        title="Họp ngân sách",
        recorded_at=RECORDED,
        status="done",
        audio_file="rec1.m4a",
        seconds=9.0,
        turns=[dict(turn) for turn in TURNS],
        names={},
        summary={"summary": "Người 2 gửi báo giá.", "decisions": [], "action_items": []},
    )
    session.add(recording)
    await session.commit()
    audio_folder.mkdir(exist_ok=True)
    (audio_folder / "rec1.m4a").write_bytes(b"\x00\x00\x00\x20ftypM4A ")
    return recording
