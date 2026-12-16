"""Chat about a Drive file: read it, then keep answering follow-ups from the same file."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.agents.declarations import CALENDAR_AGENT_NAME, KNOWLEDGE_RESEARCH_AGENT_NAME
from app.domain.enums import Domain, RouteType
from app.domain.errors import AuthenticationError
from app.domain.models.google.drive import DriveDownloadResult, DriveFile, DriveFilePage
from app.domain.models.routing.route import RouteDecision
from app.infrastructure.db.base import Base
from app.infrastructure.db.models import Conversation, User
from app.services.drive_files import answer as answer_module
from app.services.drive_files.answer import NOT_IN_FILE
from app.services.routing.query import QueryOrchestrator
from app.services.routing.query.commands.drive_files import DriveFileMixin
from app.services.routing.query.conversation_memory import (
    CURRENT_MEMORY,
    DRIVE_FILE_KEY,
    MEMORY_KEY,
    ConversationMemory,
)

GOOGLE_DOC = "application/vnd.google-apps.document"
CV = DriveFile(
    id="cv-new",
    name="CV Nam",
    mime_type=GOOGLE_DOC,
    web_view_link="https://docs.google.com/document/d/cv-new",
)


class FakeDrive:
    def __init__(
        self, files: list[DriveFile], text: str = "CPA 3.15. ACME 09/2025-01/2026."
    ) -> None:
        self.files = files
        self.text = text
        self.queries: list[str] = []
        self.reads: list[str] = []

    async def search_files(self, query: str, page_size: int = 20) -> DriveFilePage:
        self.queries.append(query)
        return DriveFilePage(items=self.files)

    async def download_file(
        self, file_id: str, export_mime_type: str | None = None
    ) -> DriveDownloadResult:
        self.reads.append(file_id)
        return DriveDownloadResult(
            file_id=file_id,
            name="f",
            mime_type="text/plain",
            original_mime_type=GOOGLE_DOC,
            size_bytes=len(self.text),
            is_exported=True,
            text_content=self.text,
        )


@pytest.fixture
async def db_session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        session.add(User(id="user_a", email="a@x.vn"))
        session.add(Conversation(id="conv-1", user_id="user_a", title="t"))
        await session.flush()
        yield session
    await engine.dispose()


@pytest.fixture
def questions(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    asked: list[str] = []

    async def model(_system: str, user: str, **_kwargs: Any) -> str:
        asked.append(user)
        return "Trả lời từ file."

    monkeypatch.setattr(answer_module, "llm_text", model)
    return asked


def _orchestrator(drive: FakeDrive) -> QueryOrchestrator:
    async def drive_for_user(*_args: Any) -> FakeDrive:
        return drive

    return QueryOrchestrator(drive_for_user=drive_for_user)


async def test_a_file_is_read_then_a_follow_up_reads_it_again(
    db_session: AsyncSession, questions: list[str]
) -> None:
    drive = FakeDrive([CV])
    orchestrator = _orchestrator(drive)

    first = await orchestrator.handle(
        db_session, "user_a", "Tóm tắt file CV Nam trên Google Drive", conversation_id="conv-1"
    )
    assert first.status == "completed"
    assert first.message.startswith("Trả lời từ file.")
    assert "Nguồn: [CV Nam](https://docs.google.com/document/d/cv-new)" in first.message
    assert first.data[DRIVE_FILE_KEY]["id"] == "cv-new"
    assert drive.queries == ["name contains 'CV Nam'"]
    assert "CPA 3.15" in questions[0]

    conversation = await db_session.get(Conversation, "conv-1")
    assert conversation is not None
    stored = conversation.metadata_[MEMORY_KEY]
    assert stored["drive"]["id"] == "cv-new" and stored["items"] == []

    second = await orchestrator.handle(
        db_session, "user_a", "Trong file đó, CPA của tôi là bao nhiêu?", conversation_id="conv-1"
    )
    assert second.message.startswith("Trả lời từ file.")
    assert drive.queries == ["name contains 'CV Nam'"]
    assert drive.reads == ["cv-new", "cv-new"]
    assert "Câu hỏi: Trong file đó, CPA của tôi là bao nhiêu?" in questions[1]


async def test_same_named_files_read_the_newest_and_say_so(
    db_session: AsyncSession, questions: list[str]
) -> None:
    older = CV.model_copy(update={"id": "cv-old"})
    drive = FakeDrive([older, CV.model_copy(update={"modified_at": None})])
    drive.files = [
        older.model_copy(update={"modified_at": _time("2026-01-01")}),
        CV.model_copy(update={"modified_at": _time("2026-06-01")}),
    ]
    result = await _orchestrator(drive).handle(
        db_session, "user_a", "tóm tắt file cv nam trên drive"
    )
    assert drive.reads == ["cv-new"]
    assert "Có 2 file cùng tên" in result.message
    assert questions


async def test_unclear_or_missing_files_are_not_read(
    db_session: AsyncSession, questions: list[str]
) -> None:
    drive = FakeDrive(
        [
            DriveFile(id="a", name="Kế hoạch 2027 - nháp"),
            DriveFile(id="b", name="Kế hoạch 2027 - cuối"),
        ]
    )
    orchestrator = _orchestrator(drive)
    several = await orchestrator.handle(db_session, "user_a", "đọc file Kế hoạch 2027 trên drive")
    assert "Bạn nói rõ tên file" in several.message and "- Kế hoạch 2027 - cuối" in several.message
    drive.files = []
    missing = await orchestrator.handle(db_session, "user_a", "đọc file Kế hoạch 2027 trên drive")
    assert "Không thấy file nào" in missing.message
    assert drive.reads == [] and questions == []


async def test_a_file_without_text_is_named_but_not_answered(
    db_session: AsyncSession, questions: list[str]
) -> None:
    drive = FakeDrive([CV], text="")
    result = await _orchestrator(drive).handle(
        db_session, "user_a", "tóm tắt file CV Nam trên drive"
    )
    assert "không có nội dung dạng chữ" in result.message
    assert questions == []


def _time(day: str) -> Any:
    from datetime import UTC, datetime

    return datetime.fromisoformat(day).replace(tzinfo=UTC)


def _decision(domain: Domain, agent: str) -> RouteDecision:
    return RouteDecision(
        route_type=RouteType.DIRECT_SPECIALIST,
        target_agent=agent,
        domains=[domain],
        confidence=1.0,
        reasoning="test",
    )


def test_an_open_file_answers_only_turns_about_it_or_meant_for_the_knowledge_base() -> None:
    memory = ConversationMemory(drive_file={"id": "cv-new", "name": "CV Nam.pdf", "open": "1"})
    token = CURRENT_MEMORY.set(memory)
    try:
        knowledge = _decision(Domain.KNOWLEDGE_RESEARCH, KNOWLEDGE_RESEARCH_AGENT_NAME)
        calendar = _decision(Domain.CALENDAR, CALENDAR_AGENT_NAME)
        opened = DriveFileMixin._open_drive_file("kinh nghiệm làm việc?", knowledge)
        assert opened is not None and opened[0].id == "cv-new" and opened[1] is True
        assert DriveFileMixin._open_drive_file("lịch mai thế nào", calendar) is None
        pointed = DriveFileMixin._open_drive_file("trong file đó có gì", calendar)
        assert pointed is not None and pointed[1] is False
        memory.drive_file = {**(memory.drive_file or {}), "open": ""}
        assert DriveFileMixin._open_drive_file("kinh nghiệm làm việc?", knowledge) is None
        closed = DriveFileMixin._open_drive_file("trong file đó có gì", calendar)
        assert closed is not None and closed[1] is True
    finally:
        CURRENT_MEMORY.reset(token)
    assert DriveFileMixin._open_drive_file("trong file đó có gì", knowledge) is None


async def test_an_assumed_turn_the_file_cannot_answer_goes_on_to_normal_routing(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def not_in_file(*_args: Any, **_kwargs: Any) -> str:
        return NOT_IN_FILE

    monkeypatch.setattr(answer_module, "llm_text", not_in_file)
    drive = FakeDrive([CV])
    orchestrator = _orchestrator(drive)
    knowledge = _decision(Domain.KNOWLEDGE_RESEARCH, KNOWLEDGE_RESEARCH_AGENT_NAME)
    token = CURRENT_MEMORY.set(
        ConversationMemory(drive_file={"id": "cv-new", "name": "CV Nam", "open": "1"})
    )
    try:
        assumed = await orchestrator._maybe_handle_drive_file(
            db_session, "user_a", "quy định nghỉ phép thế nào?", "run-1", knowledge
        )
        pointed = await orchestrator._maybe_handle_drive_file(
            db_session, "user_a", "trong file đó có quy định nghỉ phép không?", "run-2", knowledge
        )
        drive.text = ""
        unreadable = await orchestrator._maybe_handle_drive_file(
            db_session, "user_a", "quy định nghỉ phép thế nào?", "run-3", knowledge
        )
    finally:
        CURRENT_MEMORY.reset(token)
    assert assumed is None and unreadable is None
    assert pointed is not None
    assert pointed.message.startswith("File “CV Nam” không đề cập tới điều bạn hỏi.")
    assert drive.reads == ["cv-new", "cv-new", "cv-new"]


async def test_a_named_file_without_the_answer_says_so(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def not_in_file(*_args: Any, **_kwargs: Any) -> str:
        return f"{NOT_IN_FILE}\n"

    monkeypatch.setattr(answer_module, "llm_text", not_in_file)
    result = await _orchestrator(FakeDrive([CV])).handle(
        db_session, "user_a", "trong file CV Nam trên drive có lương không?"
    )
    assert "không đề cập tới điều bạn hỏi" in result.message
    assert result.data[DRIVE_FILE_KEY]["id"] == "cv-new"


async def test_an_assumed_turn_goes_on_when_google_is_unavailable(
    db_session: AsyncSession,
) -> None:
    async def disconnected(*_args: Any) -> FakeDrive:
        raise AuthenticationError("Google is not connected.")

    orchestrator = QueryOrchestrator(drive_for_user=disconnected)
    knowledge = _decision(Domain.KNOWLEDGE_RESEARCH, KNOWLEDGE_RESEARCH_AGENT_NAME)
    token = CURRENT_MEMORY.set(
        ConversationMemory(drive_file={"id": "cv-new", "name": "CV Nam", "open": "1"})
    )
    try:
        assumed = await orchestrator._maybe_handle_drive_file(
            db_session, "user_a", "quy định nghỉ phép thế nào?", "run-1", knowledge
        )
        with pytest.raises(AuthenticationError):
            await orchestrator._maybe_handle_drive_file(
                db_session, "user_a", "trong file đó có gì?", "run-2", knowledge
            )
    finally:
        CURRENT_MEMORY.reset(token)
    assert assumed is None
