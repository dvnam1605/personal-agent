"""Unit tests for web search in the query orchestrator: asked for, or after a miss."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.domain.errors import ExternalServiceError
from app.domain.models.retrieval.sufficiency import SufficiencyStatus
from app.domain.models.retrieval.web import WebSearchPage, WebSearchResultItem
from app.infrastructure.db.base import Base
from app.infrastructure.db.models import User
from app.services.retrieval.answer.synthesis import SynthesisResult
from app.services.routing.query import QueryOrchestrator
from app.services.web import WebAnswerService
from app.services.web import answer as answer_module
from app.services.web import terms as terms_module
from app.tools.knowledge import MockWebSearchProvider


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


MISS = "Tôi không tìm thấy tài liệu nội bộ nào phù hợp để trả lời câu hỏi này."
TURING = "Tài liệu nói gì về giải Turing năm 2024?"


@pytest.fixture(autouse=True)
def no_keyword_model(monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_llm(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(terms_module, "llm_text", no_llm)


@pytest.fixture
def web_service(monkeypatch: pytest.MonkeyPatch) -> WebAnswerService:
    async def fake_llm(*_args: Any, **_kwargs: Any) -> str:
        return "Giá vàng hôm nay tăng [W1]."

    monkeypatch.setattr(answer_module, "llm_text", fake_llm)
    page = WebSearchPage(
        items=[WebSearchResultItem(url="https://a.vn/vang", title="Giá vàng", snippet="tăng")]
    )
    return WebAnswerService(MockWebSearchProvider(default=page))


async def test_explicit_web_request_is_answered_with_sources(
    db_session: AsyncSession, web_service: WebAnswerService
) -> None:
    orchestrator = QueryOrchestrator(web_answer_service=web_service)
    result = await orchestrator.handle(db_session, "user_a", "Tìm trên web về giá vàng hôm nay")

    assert result.status == "completed"
    assert result.message.startswith("Giá vàng hôm nay tăng [W1].")
    assert "[a.vn](https://a.vn/vang)" in result.message
    assert result.data["web_query"] == "giá vàng hôm nay"
    assert result.data["web_sources"][0]["url"] == "https://a.vn/vang"


async def test_web_is_unavailable_without_a_key(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings.web_search, "api_key", None)
    result = await QueryOrchestrator().handle(db_session, "user_a", "google: FastAPI SSE")
    assert result.status == "blocked"
    assert "WEB_SEARCH__API_KEY" in result.message


async def test_provider_failure_is_reported(db_session: AsyncSession) -> None:
    class Broken:
        async def answer(self, question: str, *, search_query: str | None = None) -> Any:
            raise ExternalServiceError("down")

    result = await QueryOrchestrator(web_answer_service=Broken()).handle(
        db_session, "user_a", "tra cứu trên mạng: luật đất đai"
    )
    assert result.status == "blocked"


async def test_stream_path_answers_web_requests(
    db_session: AsyncSession, web_service: WebAnswerService
) -> None:
    orchestrator = QueryOrchestrator(web_answer_service=web_service)
    chunks = [
        chunk
        async for chunk in orchestrator.handle_stream(db_session, "user_a", "Tin tức về giá vàng")
    ]
    text = "".join(
        json.loads(chunk.split("data: ", 1)[1])["delta"]
        for chunk in chunks
        if chunk.startswith("event: token")
    )
    assert text.startswith("Giá vàng hôm nay tăng")
    assert '"status": "completed"' in chunks[-1]


def _sse(chunks: list[str], event: str) -> list[dict[str, Any]]:
    return [
        json.loads(chunk.split("data: ", 1)[1])
        for chunk in chunks
        if chunk.startswith(f"event: {event}")
    ]


async def test_a_web_cue_anywhere_in_the_sentence_searches_the_web(
    db_session: AsyncSession, web_service: WebAnswerService
) -> None:
    orchestrator = QueryOrchestrator(web_answer_service=web_service)
    result = await orchestrator.handle(db_session, "user_a", "Giá vàng SJC hôm nay bao nhiêu?")
    assert result.data["web_query"] == "Giá vàng SJC hôm nay bao nhiêu?"
    assert result.message.startswith("Giá vàng hôm nay tăng")


async def test_an_internal_miss_adds_a_web_section(
    db_session: AsyncSession, web_service: WebAnswerService
) -> None:
    async def miss(_query: str, _user_id: str) -> SynthesisResult:
        return SynthesisResult(answer=MISS, status=SufficiencyStatus.INSUFFICIENT)

    orchestrator = QueryOrchestrator(retrieve=miss, web_answer_service=web_service)
    result = await orchestrator.handle(db_session, "user_a", TURING)

    assert result.route.target_agent == "KnowledgeResearchAgent"
    assert result.message.startswith(MISS)
    assert "**Kết quả trên web** — thông tin chung trên Internet" in result.message
    assert "(từ khóa: “Tài liệu nói gì về giải Turing" in result.message
    assert result.data["web_sources"][0]["url"] == "https://a.vn/vang"
    assert result.data["sufficiency"] == SufficiencyStatus.INSUFFICIENT.value


@pytest.mark.parametrize(
    ("answer", "status", "query", "fallback"),
    [
        ("Có [1].", SufficiencyStatus.SUFFICIENT, TURING, True),
        (MISS, SufficiencyStatus.INSUFFICIENT, "Tài liệu nội bộ nói gì về giải Turing?", True),
        (MISS, SufficiencyStatus.INSUFFICIENT, TURING, False),
    ],
)
async def test_the_web_is_not_tried_when_it_should_not_be(
    db_session: AsyncSession,
    web_service: WebAnswerService,
    monkeypatch: pytest.MonkeyPatch,
    answer: str,
    status: SufficiencyStatus,
    query: str,
    fallback: bool,
) -> None:
    async def retrieve(_query: str, _user_id: str) -> SynthesisResult:
        return SynthesisResult(answer=answer, status=status)

    monkeypatch.setattr(settings.web_search, "fallback_on_miss", fallback)
    orchestrator = QueryOrchestrator(retrieve=retrieve, web_answer_service=web_service)
    result = await orchestrator.handle(db_session, "user_a", query)
    assert result.message == answer
    assert "web_sources" not in result.data


async def test_a_failing_web_fallback_keeps_the_internal_answer(db_session: AsyncSession) -> None:
    async def miss(_query: str, _user_id: str) -> SynthesisResult:
        return SynthesisResult(answer=MISS, status=SufficiencyStatus.INSUFFICIENT)

    class Down:
        async def answer(self, question: str, *, search_query: str | None = None) -> Any:
            raise ExternalServiceError("down")

    class Crashing:
        async def answer(self, question: str, *, search_query: str | None = None) -> Any:
            raise RuntimeError("bug")

    down = QueryOrchestrator(retrieve=miss, web_answer_service=Down())
    result = await down.handle(db_session, "user_a", TURING)
    assert result.message.startswith(MISS) and "Không tìm được trên web" in result.message

    crashing = QueryOrchestrator(retrieve=miss, web_answer_service=Crashing())
    result = await crashing.handle(db_session, "user_a", TURING)
    assert result.message == MISS


async def test_stream_shows_the_keywords_then_adds_the_web_after_a_miss(
    db_session: AsyncSession, web_service: WebAnswerService
) -> None:
    orchestrator = QueryOrchestrator(web_answer_service=web_service)

    async def missed(*_args: Any, **_kwargs: Any) -> Any:
        yield {"type": "token", "delta": MISS}
        yield {"type": "citations", "citations": [], "status": "INSUFFICIENT"}

    orchestrator._run_retrieval_stream = missed  # type: ignore[method-assign]
    chunks = [chunk async for chunk in orchestrator.handle_stream(db_session, "user_a", TURING)]

    statuses = [frame["message"] for frame in _sse(chunks, "status")]
    assert statuses == ["Đang tìm trong tài liệu…", "Đang tìm kiếm: " + TURING]
    text = "".join(frame["delta"] for frame in _sse(chunks, "token"))
    assert text.startswith(MISS) and "**Kết quả trên web**" in text
    assert _sse(chunks, "citations")[-1]["data"]["web_query"] == TURING


async def test_stream_shows_the_keywords_of_an_explicit_web_request(
    db_session: AsyncSession, web_service: WebAnswerService
) -> None:
    orchestrator = QueryOrchestrator(web_answer_service=web_service)
    chunks = [
        chunk
        async for chunk in orchestrator.handle_stream(
            db_session, "user_a", "tìm trên web về giá vàng hôm nay"
        )
    ]
    assert [frame["message"] for frame in _sse(chunks, "status")] == [
        "Đang tìm kiếm: giá vàng hôm nay"
    ]


async def test_a_refusal_that_cites_what_it_checked_still_reaches_the_web(
    db_session: AsyncSession, web_service: WebAnswerService
) -> None:
    from app.domain.models.retrieval.citation import Citation

    refusal = "Các tài liệu không có thông tin về giải Turing năm 2024 [1]."

    async def cited_miss(_query: str, _user_id: str) -> SynthesisResult:
        return SynthesisResult(
            answer=refusal,
            status=SufficiencyStatus.INSUFFICIENT,
            citations=[Citation(evidence_id="e1", document_id="d1")],
        )

    orchestrator = QueryOrchestrator(retrieve=cited_miss, web_answer_service=web_service)
    result = await orchestrator.handle(db_session, "user_a", TURING)
    assert result.message.startswith(refusal)
    assert "**Kết quả trên web**" in result.message
