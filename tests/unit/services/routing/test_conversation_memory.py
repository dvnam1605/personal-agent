"""A conversation remembers what its answers brought up and where each thing came from."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.infrastructure.db.base import Base
from app.infrastructure.db.models import Conversation, User
from app.services.routing.query.conversation_memory import (
    CURRENT_MEMORY,
    MAX_ITEMS,
    MEMORY_KEY,
    ConversationMemory,
    load_memory,
    names_in,
    remember_turn,
)
from app.services.routing.query.turn_reading import read_turn

MAIL_ANSWER = """### Các vị trí tuyển dụng của VINFAST
1. Senior AI Engineer
4. AI Engineer - Foundation Models & Auto-Labeling for Autonomous Driving
5. Senior Data Engineer/ Data Scientist – Self-Driving
- **Địa điểm** — Hà Nội
Bạn có thể xem thêm tại [LinkedIn](https://www.linkedin.com/jobs/search/)."""
MAIL_DATA: dict[str, Any] = {
    "messages": [{"id": "m9", "from": "LinkedIn", "subject": "AI Engineer: VINFAST is hiring"}],
    "count": 1,
    "pages": [{"url": "https://www.linkedin.com/jobs/view/1/", "title": "36 jobs at VINFAST"}],
    "unread_links": [],
}
POSITION = "còn Senior Data Engineer/ Data Scientist – Self-Driving thì sao"


def _mail_memory() -> ConversationMemory:
    memory = ConversationMemory()
    memory.note("communication", MAIL_ANSWER, MAIL_DATA)
    return memory


def test_an_answer_names_its_bold_phrases_and_list_heads() -> None:
    names = names_in(MAIL_ANSWER)
    assert "Senior AI Engineer" in names
    assert "AI Engineer - Foundation Models & Auto-Labeling for Autonomous Driving" in names
    assert "Địa điểm" in names
    assert not any(name.startswith(("http://", "https://")) for name in names)
    assert names_in("Câu trả lời một dòng, không có danh sách.") == []


def test_a_mail_turn_is_noted_with_its_mail_pages_and_items() -> None:
    memory = _mail_memory()
    assert memory.mail == {
        "id": "m9",
        "from": "LinkedIn",
        "subject": "AI Engineer: VINFAST is hiring",
    }
    named = {item["name"]: item for item in memory.items}
    assert named["36 jobs at VINFAST"]["ref"] == "https://www.linkedin.com/jobs/view/1/"
    assert named["Senior AI Engineer"] == {
        "name": "Senior AI Engineer",
        "source": "communication",
        "ref": "m9",
    }
    assert "Thư đang nói tới: AI Engineer: VINFAST is hiring" in memory.digest()


def test_an_item_keeps_the_source_that_named_it_first_and_the_record_is_bounded() -> None:
    memory = _mail_memory()
    memory.note("knowledge_research", "- **Senior AI Engineer** — theo tài liệu [1]", None)
    sources = {item["source"] for item in memory.items if item["name"] == "Senior AI Engineer"}
    assert sources == {"communication"}
    memory.note("knowledge_research", "\n".join(f"- Quyết định số {n}" for n in range(15)), None)
    for round_ in range(5):
        memory.note("calendar", "\n".join(f"- Họp nhóm {round_}-{n}" for n in range(15)), None)
    assert len(memory.items) == MAX_ITEMS
    restored = ConversationMemory.from_metadata({MEMORY_KEY: memory.to_metadata()})
    assert restored.items == memory.items and restored.mail_id == "m9"
    assert ConversationMemory.from_metadata({MEMORY_KEY: "broken"}).items == []


def test_a_request_naming_a_remembered_item_recalls_it() -> None:
    memory = _mail_memory()
    recalled = memory.recall(POSITION)
    assert recalled is not None and recalled["source"] == "communication"
    assert memory.recall("mai tôi có lịch họp gì không") is None
    assert memory.recall("senior là gì") is None


async def test_a_turn_naming_a_remembered_item_follows_its_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prompts: list[str] = []

    async def llm_text(_system: str, user: str, **_kwargs: Any) -> str:
        prompts.append(user)
        return f"DOMAIN: knowledge_research\nFOLLOWUP: no\nQUESTION: {POSITION}"

    monkeypatch.setattr("app.core.llm.llm_text", llm_text)
    history = [
        {"role": "user", "content": "chi tiết vị trí khác"},
        {"role": "assistant", "source": "knowledge_research", "content": "Không có thông tin."},
    ]
    token = CURRENT_MEMORY.set(_mail_memory())
    try:
        reading = await read_turn(POSITION, history)
    finally:
        CURRENT_MEMORY.reset(token)
    assert reading is not None and reading.followup and reading.label == "communication"
    assert "Trí nhớ hội thoại" in prompts[0] and "Senior Data Engineer" in prompts[0]

    token = CURRENT_MEMORY.set(None)
    try:
        plain = await read_turn(POSITION, history)
    finally:
        CURRENT_MEMORY.reset(token)
    assert plain is not None and not plain.followup and "Trí nhớ hội thoại" not in prompts[1]


@pytest.fixture
async def db_session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        session.add_all([User(id="user_a", email="a@x.vn"), User(id="user_b", email="b@x.vn")])
        session.add(Conversation(id="conv-1", user_id="user_a", title="t", metadata_={"keep": 1}))
        await session.flush()
        yield session
    await engine.dispose()


async def test_a_turn_is_stored_on_its_conversation_and_read_back(
    db_session: AsyncSession,
) -> None:
    await remember_turn(
        db_session,
        "conv-1",
        "user_a",
        domains=["communication"],
        answer=MAIL_ANSWER,
        data=MAIL_DATA,
    )
    conversation = await db_session.get(Conversation, "conv-1")
    assert conversation is not None and conversation.metadata_["keep"] == 1
    memory = await load_memory(db_session, "conv-1", "user_a")
    assert memory is not None and memory.mail_id == "m9" and CURRENT_MEMORY.get() is memory
    assert memory.recall(POSITION) is not None


async def test_other_users_and_multi_domain_turns_leave_no_trace(
    db_session: AsyncSession,
) -> None:
    await remember_turn(
        db_session,
        "conv-1",
        "user_b",
        domains=["communication"],
        answer=MAIL_ANSWER,
        data=MAIL_DATA,
    )
    await remember_turn(
        db_session,
        "conv-1",
        "user_a",
        domains=["communication", "calendar"],
        answer=MAIL_ANSWER,
        data=MAIL_DATA,
    )
    conversation = await db_session.get(Conversation, "conv-1")
    assert conversation is not None and MEMORY_KEY not in conversation.metadata_
    assert await load_memory(db_session, "conv-1", "user_b") is None
    assert await load_memory(db_session, None, "user_a") is None and CURRENT_MEMORY.get() is None


def test_punctuation_around_a_name_does_not_hide_it() -> None:
    memory = ConversationMemory()
    memory.note("communication", "- **Senior Data Engineer**: tuyển tại Hà Nội", {})

    named = memory.recall('còn "Senior Data Engineer" thì sao?')

    assert named is not None and named["name"] == "Senior Data Engineer"
    assert memory.recall("vị trí Senior Data Engineer, lương bao nhiêu?") is not None


def test_the_words_of_an_ordinary_section_head_recall_nothing() -> None:
    memory = ConversationMemory()
    memory.note(
        "communication",
        "**Yêu cầu công việc**\n- Thông tin chi tiết\n- **Senior Backend Engineer SearchApi**",
        None,
    )

    assert memory.recall("yêu cầu công việc của vị trí kế toán theo quy chế là gì") is None
    assert memory.recall("thông tin chi tiết về nghỉ phép") is None
    named = memory.recall("kể thêm về senior backend engineer")
    assert named is not None and named["name"].startswith("Senior Backend")


async def test_a_drive_file_turn_opens_the_file_and_the_next_other_turn_closes_it(
    db_session: AsyncSession,
) -> None:
    opened = {"id": "f1", "name": "CV Nam.pdf", "link": "https://x/f1", "extra": "dropped"}
    await remember_turn(
        db_session,
        "conv-1",
        "user_a",
        domains=["knowledge_research"],
        answer="**CPA 3.15**",
        data={"drive_document": opened},
    )
    memory = await load_memory(db_session, "conv-1", "user_a")
    assert memory is not None and memory.drive_file is not None
    assert memory.drive_file["id"] == "f1" and "extra" not in memory.drive_file
    assert memory.drive_file["open"] == "1" and memory.items == []

    await remember_turn(
        db_session,
        "conv-1",
        "user_a",
        domains=["calendar", "communication"],
        answer="Lịch và thư.",
        data={},
    )
    closed = await load_memory(db_session, "conv-1", "user_a")
    assert closed is not None and closed.drive_file is not None
    assert closed.drive_file["id"] == "f1" and closed.drive_file["open"] == ""
    assert ConversationMemory.from_metadata({MEMORY_KEY: {"drive": {"id": "x"}}}).drive_file is None
