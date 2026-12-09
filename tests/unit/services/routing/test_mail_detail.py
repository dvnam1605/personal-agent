"""Questions about one email are answered from its full text and the pages it links to."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.settings.web import WebPageSettings
from app.infrastructure.db.base import Base
from app.infrastructure.db.models import User
from app.integrations.web_page import PageReadError, WebPage
from app.services.routing.query import QueryOrchestrator
from app.services.routing.query.conversation_memory import CURRENT_MEMORY, ConversationMemory
from app.services.routing.query.mail import detail as mail_detail
from app.services.routing.query.mail.detail import (
    anonymous_link,
    choose_links,
    gather_mail_detail,
    mail_links,
    pick_message,
    wants_mail_detail,
)

JOB_URL = "https://jobs.searchapi.example/ai-loop-engineer"
BODY_HTML = f"""
<p>SearchApi đang tuyển Kỹ sư AI Loop (từ xa).</p>
<a href="{JOB_URL}">Xem mô tả công việc</a>
<a href="https://searchapi.example/unsubscribe?u=1">Hủy đăng ký</a>
<a href="https://searchapi.example/account/confirm?t=abc">Xác nhận</a>
<a href="https://cdn.searchapi.example/logo.png">logo</a>
<a href="mailto:hr@searchapi.example">Liên hệ</a>
<a href="{JOB_URL}">Ứng tuyển ngay</a>
"""


def _mail(identifier: str, sender: str, subject: str, snippet: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=identifier,
        thread_id=f"t-{identifier}",
        subject=subject,
        sender=SimpleNamespace(display_name=sender, email=f"{sender.lower()}@x.example"),
        internal_date=datetime(2026, 12, 8, 1, 0, tzinfo=UTC),
        label_ids=["INBOX"],
        snippet=snippet,
        body_text="SearchApi đang tuyển Kỹ sư AI Loop (từ xa). Xem mô tả công việc.",
        body_html=BODY_HTML,
    )


INBOX = [
    _mail("m1", "Shopee", "Ưu đãi cuối năm", "Giảm giá 50% hôm nay"),
    _mail("m2", "SearchApi", "We are hiring", "Kỹ sư AI Loop, làm việc từ xa"),
]


class FakeMail:
    def __init__(self) -> None:
        self.full: list[str] = []

    async def search_messages(self, query: str, *, page_size: int) -> Any:
        return SimpleNamespace(items=INBOX[:page_size])

    async def get_message(self, identifier: str, *, format: str = "full") -> Any:
        if format == "full":
            self.full.append(identifier)
        return next(m for m in INBOX if m.id == identifier)


class FakeReader:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.urls: list[str] = []

    async def read(self, url: str) -> WebPage:
        self.urls.append(url)
        if self.fail:
            raise PageReadError("Host is not on the public internet.")
        return WebPage(url=url, final_url=url, title="AI Loop Engineer", text="Lương 3000 USD")


def test_detail_requests_are_told_from_inbox_listings() -> None:
    assert wants_mail_detail("đọc chi tiết email tuyển dụng của SearchApi")
    assert wants_mail_detail("mở link trong mail của Shopee")
    assert not wants_mail_detail("Tóm tắt 3 email mới nhất của tôi")
    assert not wants_mail_detail("tôi có email nào chưa đọc không")


def test_the_message_named_by_sender_or_subject_is_picked() -> None:
    listed = [
        {"id": "m1", "from": "Shopee <s@x>", "subject": "Ưu đãi cuối năm", "snippet": "Giảm giá"},
        {"id": "m2", "from": "SearchApi <h@x>", "subject": "We are hiring", "snippet": "Kỹ sư AI"},
    ]
    picked = pick_message("thông tin chi tiết về nội dung tuyển dụng của searchApi đi", listed)
    assert picked is not None and picked["id"] == "m2"
    assert pick_message("chi tiết email của ngân hàng", listed) is None
    assert pick_message("xem chi tiết đi", listed) is None


def test_only_readable_pages_are_kept_from_a_message() -> None:
    links = mail_links(BODY_HTML, "Bản đầy đủ: https://blog.searchapi.example/post.")
    assert [url for _text, url in links] == [JOB_URL, "https://blog.searchapi.example/post"]
    ordered = choose_links("bài viết trên blog", links, 1)
    assert ordered == [("", "https://blog.searchapi.example/post")]


async def test_the_message_is_read_in_full_with_its_linked_pages() -> None:
    mail, reader = FakeMail(), FakeReader()
    found = await gather_mail_detail(
        mail, "chi tiết tuyển dụng của SearchApi", reader, WebPageSettings()
    )
    assert found is not None
    assert mail.full == ["m2"]
    assert reader.urls == [JOB_URL]
    assert found.pages[0].text == "Lương 3000 USD"
    assert found.data()["pages"] == [{"url": JOB_URL, "title": "AI Loop Engineer"}]


async def test_pages_that_cannot_be_opened_are_reported_not_guessed() -> None:
    found = await gather_mail_detail(
        FakeMail(), "chi tiết tuyển dụng của SearchApi", FakeReader(fail=True), WebPageSettings()
    )
    assert found is not None
    assert found.pages == [] and found.unread_links == [JOB_URL]
    assert JOB_URL in mail_detail._evidence(found)


async def test_links_stay_closed_when_the_feature_is_off_and_nothing_matches_is_none() -> None:
    reader = FakeReader()
    off = await gather_mail_detail(
        FakeMail(), "chi tiết tuyển dụng của SearchApi", reader, WebPageSettings(enabled=False)
    )
    assert off is not None and reader.urls == [] and "Kỹ sư AI Loop" in off.body
    assert (
        await gather_mail_detail(
            FakeMail(), "chi tiết thư của Vietcombank", reader, WebPageSettings()
        )
        is None
    )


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


def _orchestrator(mail: FakeMail, reader: FakeReader) -> QueryOrchestrator:
    async def communication_for_user(_session: AsyncSession, _user_id: str) -> FakeMail:
        return mail

    orchestrator = QueryOrchestrator(communication_for_user=communication_for_user)
    orchestrator._page_reader = reader
    return orchestrator


async def test_a_detail_request_streams_an_answer_built_from_mail_and_pages(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: list[str] = []

    async def stream(_system: str, user: str, **_kwargs: Any) -> Any:
        prompts.append(user)
        yield "Lương 3000 USD, "
        yield "làm từ xa."

    monkeypatch.setattr(mail_detail, "llm_text_stream", stream)
    mail, reader = FakeMail(), FakeReader()
    query = "đọc chi tiết email tuyển dụng của SearchApi"
    chunks = [
        c async for c in _orchestrator(mail, reader).handle_stream(db_session, "user_a", query)
    ]
    text = "".join(
        json.loads(c.split("data: ", 1)[1])["delta"] for c in chunks if "event: token" in c
    )
    assert text == "Lương 3000 USD, làm từ xa."
    assert "Lương 3000 USD" in prompts[0] and "<untrusted_tool_result" in prompts[0]
    data = next(json.loads(c.split("data: ", 1)[1]) for c in chunks if "event: citations" in c)
    assert data["data"]["pages"][0]["url"] == JOB_URL

    result = await _orchestrator(mail, reader).handle(db_session, "user_a", query)
    assert result.message == "Lương 3000 USD, làm từ xa."
    assert result.data["count"] == 1


async def test_an_inbox_listing_still_uses_the_summary(db_session: AsyncSession) -> None:
    mail, reader = FakeMail(), FakeReader()

    async def summarize(_query: str, messages: list[dict[str, Any]]) -> str:
        return f"{len(messages)} email"

    orchestrator = _orchestrator(mail, reader)
    orchestrator._summarize_emails_fn = summarize
    result = await orchestrator.handle(db_session, "user_a", "Tóm tắt email mới nhất của tôi")
    assert result.message == "2 email"
    assert mail.full == [] and reader.urls == []


def test_links_are_opened_as_an_anonymous_visitor() -> None:
    signed = (
        "https://www.linkedin.com/comm/jobs/view/4498928472/?trackingId=Xi%3D%3D&refId=FP"
        "&midToken=AQF3&midSig=0m_q&trk=eml-jobs&otpToken=Y2YzNDUyOThiOTY5&eid=m5y3#apply"
    )
    assert anonymous_link(signed) == "https://www.linkedin.com/jobs/view/4498928472/"
    search = "https://www.linkedin.com/comm/jobs/search-results/?keywords=AI+Engineer&utm_source=x"
    assert anonymous_link(search) == (
        "https://www.linkedin.com/jobs/search-results/?keywords=AI+Engineer"
    )
    assert anonymous_link("https://blog.example.com/post?id=7&page=2") == (
        "https://blog.example.com/post?id=7&page=2"
    )
    links = mail_links(f'<a href="{signed}">Xem</a><a href="{signed}&x=1">Xem lại</a>', "")
    assert [url for _text, url in links][0] == "https://www.linkedin.com/jobs/view/4498928472/"


@pytest.fixture(autouse=True)
def _no_retry_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mail_detail, "_RETRY_PAUSE_SECONDS", 0.0)


async def test_a_page_refused_once_is_tried_again() -> None:
    class Flaky(FakeReader):
        async def read(self, url: str) -> WebPage:
            self.fail = not self.urls
            return await super().read(url)

    reader = Flaky()
    found = await gather_mail_detail(
        FakeMail(), "chi tiết tuyển dụng của SearchApi", reader, WebPageSettings()
    )
    assert found is not None
    assert reader.urls == [JOB_URL, JOB_URL]
    assert len(found.pages) == 1 and found.unread_links == []


LISTING_URL = "https://jobs.searchapi.example/ai-loop-engineer"
LISTING_LINKS = (
    ("Senior AI Engineer", "https://jobs.searchapi.example/view/1?trk=public_jobs"),
    ("Speech AI Engineer", "https://jobs.searchapi.example/view/2"),
    ("Sign in", "https://jobs.searchapi.example/login"),
    ("AI Engineer at another site", "https://elsewhere.example/view/9"),
    ("", "https://jobs.searchapi.example/view/3"),
)


class ListingReader(FakeReader):
    """The linked page is a listing; its items are one click further."""

    async def read(self, url: str) -> WebPage:
        await super().read(url)
        if url != LISTING_URL:
            return WebPage(url=url, final_url=url, title="Job", text=f"Chi tiết {url}")
        return WebPage(
            url=url,
            final_url=url,
            title="36 AI Engineer jobs",
            text="Danh sách",
            links=LISTING_LINKS,
        )


async def test_detail_pages_behind_a_listing_are_opened_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    offered: list[str] = []

    async def choose(_system: str, user: str, **_kwargs: Any) -> str:
        offered.append(user)
        return "2, 1, 7"

    monkeypatch.setattr(mail_detail, "llm_text", choose)
    reader = ListingReader()
    found = await gather_mail_detail(
        FakeMail(), "chi tiết tuyển dụng của SearchApi", reader, WebPageSettings()
    )
    assert found is not None
    first, second = "https://jobs.searchapi.example/view/1", "https://jobs.searchapi.example/view/2"
    assert reader.urls == [LISTING_URL, second, first]
    assert [page.final_url for page in found.pages] == [LISTING_URL, second, first]
    assert "36 AI Engineer jobs" in offered[0]
    assert "login" not in offered[0] and "elsewhere" not in offered[0] and "trk=" not in offered[0]


async def test_no_page_is_followed_when_the_model_names_none_or_following_is_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    async def none(_system: str, user: str, **_kwargs: Any) -> str:
        calls.append(user)
        return "NONE"

    monkeypatch.setattr(mail_detail, "llm_text", none)
    reader = ListingReader()
    await gather_mail_detail(
        FakeMail(), "chi tiết tuyển dụng của SearchApi", reader, WebPageSettings()
    )
    assert reader.urls == [LISTING_URL] and len(calls) == 1

    off = ListingReader()
    await gather_mail_detail(
        FakeMail(),
        "chi tiết tuyển dụng của SearchApi",
        off,
        WebPageSettings(max_followed_pages=0),
    )
    assert off.urls == [LISTING_URL] and len(calls) == 1


def test_a_follow_up_stays_with_the_message_the_conversation_is_about() -> None:
    listed = [
        {"id": "m1", "from": "LinkedIn", "subject": "AI Engineer job at TechX", "snippet": ""},
        {
            "id": "m2",
            "from": "LinkedIn",
            "subject": "AI Engineer: VINFAST is hiring",
            "snippet": "",
        },
        {"id": "m3", "from": "SearchApi", "subject": "We are hiring", "snippet": ""},
    ]
    position = "chi tiết vị trí AI Engineer - Foundation Models đi"
    assert pick_message(position, listed)["id"] == "m1"  # type: ignore[index]
    assert pick_message(position, listed, "m2")["id"] == "m2"  # type: ignore[index]
    assert pick_message("còn yêu cầu gì nữa không", listed, "m2")["id"] == "m2"  # type: ignore[index]
    assert pick_message("còn thư của SearchApi thì sao", listed, "m2")["id"] == "m3"  # type: ignore[index]
    assert pick_message(position, listed, "gone")["id"] == "m1"  # type: ignore[index]


async def test_the_mail_a_conversation_is_about_comes_from_its_memory() -> None:
    mail = FakeMail()
    memory = ConversationMemory(mail={"id": "m2", "from": "SearchApi", "subject": "We are hiring"})
    token = CURRENT_MEMORY.set(memory)
    try:
        again = await gather_mail_detail(mail, "còn gì nữa không", None, WebPageSettings())
        assert again is not None and again.message["id"] == "m2"
        CURRENT_MEMORY.set(None)
        assert await gather_mail_detail(mail, "còn gì nữa không", None, WebPageSettings()) is None
    finally:
        CURRENT_MEMORY.reset(token)


JOB_ALERT_LINKS = [
    ("", "https://www.linkedin.example/feed/"),
    ("", "https://www.linkedin.example/messaging/"),
    ("", "https://www.linkedin.example/jobs/view/4492555495/"),
    ("", "https://www.linkedin.example/jobs/view/4496834741/"),
    ("Help", "https://www.linkedin.example/help/answer/4788"),
]


def test_item_pages_are_opened_before_the_senders_menu() -> None:
    chosen = choose_links("tin CMC tuyển dụng", JOB_ALERT_LINKS, 2)

    assert [url for _text, url in chosen] == [
        "https://www.linkedin.example/jobs/view/4492555495/",
        "https://www.linkedin.example/jobs/view/4496834741/",
    ]


class SignInReader(FakeReader):
    """A site that sends the visitor of one page to its sign-in page."""

    async def read(self, url: str) -> WebPage:
        self.urls.append(url)
        if url.endswith("/private"):
            final = "https://jobs.searchapi.example/uas/login?session_redirect=x"
            return WebPage(url=url, final_url=final, title="Sign in", text="Sign in to continue")
        return WebPage(url=url, final_url=url, title="Job", text="Mô tả công việc đầy đủ.")


@pytest.mark.asyncio
async def test_a_sign_in_page_is_not_read_and_the_next_link_is_tried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    private = "https://jobs.searchapi.example/jobs/12345/private"
    monkeypatch.setattr(
        mail_detail,
        "mail_links",
        lambda _html, _text: [("AI Loop", private), ("AI Loop", JOB_URL)],
    )
    reader = SignInReader()

    detail = await gather_mail_detail(
        FakeMail(),
        "chi tiết email SearchApi",
        reader,
        WebPageSettings(max_pages=1, max_followed_pages=0),
    )

    assert detail is not None
    assert [page.final_url for page in detail.pages] == [JOB_URL]
    assert detail.unread_links == [private]


def test_links_quoted_from_the_mail_carry_no_tracking() -> None:
    body = "Xem tin: https://www.linkedin.com/comm/jobs/view/42/?trackingId=abc%3D%3D&refId=xyz"
    detail = mail_detail.MailDetail(message={"from": "LinkedIn", "subject": "Job"}, body=body)

    evidence = mail_detail._evidence(detail)

    assert "https://www.linkedin.com/jobs/view/42/" in evidence
    assert "trackingId" not in evidence and "/comm/" not in evidence


def test_a_link_keeps_the_title_given_by_a_later_anchor() -> None:
    html = (
        '<a href="https://jobs.example/view/1234567"><img src="logo.png"></a>'
        '<a href="https://jobs.example/view/1234567">AI Engineer – LLM</a>'
    )

    assert mail_links(html, "") == [("AI Engineer – LLM", "https://jobs.example/view/1234567")]


def test_pages_and_unread_links_are_named_by_their_mail_link() -> None:
    read = "https://jobs.example/view/2222222"
    unread = "https://jobs.example/view/1111111"
    followed = "https://jobs.example/view/3333333"
    detail = mail_detail.MailDetail(
        message={"from": "Jobs", "subject": "CMC is hiring"},
        body="CMC is hiring an AI Engineer.",
        pages=[
            WebPage(url=read, final_url=read, title="ML Engineer at FPT", text="FPT job"),
            WebPage(url=followed, final_url=followed, title="Data Scientist", text="Other job"),
        ],
        unread_links=[unread],
        link_names={read: "ML Engineer", unread: "AI Engineer – LLM"},
    )

    evidence = mail_detail._evidence(detail)

    assert 'Trang của liên kết "ML Engineer" trong email.' in evidence
    assert "email không dẫn thẳng tới trang này" in evidence
    assert f'- "AI Engineer – LLM": {unread}' in evidence
    assert "KHÔNG MỞ ĐƯỢC" in evidence


def test_the_answer_closes_with_the_named_pages_that_could_not_be_opened() -> None:
    unread = "https://jobs.example/view/1111111"
    detail = mail_detail.MailDetail(
        message={"from": "Jobs", "subject": "CMC is hiring"},
        body="CMC is hiring.",
        unread_links=[unread, "https://jobs.example/search?q=ai"],
        link_names={unread: "AI Engineer [LLM]"},
    )

    note = mail_detail.unread_note(detail)

    assert note.endswith(f"- [AI Engineer  LLM]({unread})")
    assert "Không mở được trang sau" in note
    assert mail_detail.unread_note(mail_detail.MailDetail(message={}, body="")) == ""


def test_only_the_real_site_gets_its_public_path() -> None:
    assert anonymous_link("https://www.linkedin.com/comm/jobs/view/1/") == (
        "https://www.linkedin.com/jobs/view/1/"
    )
    lookalike = "https://evil-linkedin.com/comm/jobs/view/1/"
    assert anonymous_link(lookalike) == lookalike


def test_the_fallback_answer_shows_anonymous_links() -> None:
    from app.services.routing.query.mail.detail import MailDetail, fallback_mail_detail

    detail = MailDetail(
        message={"subject": "Việc làm", "from": "LinkedIn", "when": "hôm nay"},
        body="Xem https://www.linkedin.com/comm/jobs/view/123/?trackingId=abc&midToken=xyz ngay",
    )

    text = fallback_mail_detail(detail)

    assert "https://www.linkedin.com/jobs/view/123/" in text
    assert "trackingId" not in text and "midToken" not in text
