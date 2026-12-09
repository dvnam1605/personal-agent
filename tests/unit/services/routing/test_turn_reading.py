"""A turn is routed from a reading of its conversation, not from its words alone."""

from __future__ import annotations

from typing import Any

import pytest

from app.agents.declarations import COMMUNICATION_AGENT_NAME, KNOWLEDGE_RESEARCH_AGENT_NAME
from app.domain.enums.enums import RouteType
from app.services.routing.query import QueryOrchestrator, followup
from app.services.routing.query.mail.detail import FOLLOWUP_MAIL_DETAIL
from app.services.routing.query.turn_reading import (
    TurnReading,
    origin_of,
    parse_reading,
    read_turn,
)

MAIL_TURN = [
    {"role": "user", "content": "Tóm tắt email mới nhất của tôi"},
    {"role": "assistant", "content": "💼 **Tuyển dụng**\n- TechX tuyển Kỹ sư AI tại Hà Nội."},
]
DOCUMENT_TURN = [
    {"role": "user", "content": "Quyết định 80/QĐ-TNVN chấm dứt hợp đồng với ai?"},
    {"role": "assistant", "content": "Chấm dứt hợp đồng với bà Cao Thị Hoa Hương [1]."},
]


def _read_as(monkeypatch: pytest.MonkeyPatch, reading: TurnReading | None) -> None:
    async def fixed(_query: str, _history: list[dict[str, str]]) -> TurnReading | None:
        return reading

    monkeypatch.setattr(followup, "read_turn", fixed)


def test_a_reply_in_the_fixed_form_is_read() -> None:
    reading = parse_reading(
        "DOMAIN: communication\nFOLLOWUP: yes\nQUESTION: Xem chi tiết email tuyển dụng của TechX",
        "xem chi tiết cái đó",
    )
    assert reading == TurnReading("communication", True, "Xem chi tiết email tuyển dụng của TechX")
    own = parse_reading("domain: calendar\nfollowup: no\nquestion: khác đi", "mai tôi có họp gì")
    assert own == TurnReading("calendar", False, "mai tôi có họp gì")
    assert parse_reading("DOMAIN: weather\nFOLLOWUP: yes\nQUESTION: x", "q") is None
    assert parse_reading("Tôi nghĩ đây là email.", "q") is None
    assert parse_reading(None, "q") is None


async def test_the_model_reads_the_recent_turns(monkeypatch: pytest.MonkeyPatch) -> None:
    prompts: list[str] = []

    async def llm_text(_system: str, user: str, **_kwargs: Any) -> str:
        prompts.append(user)
        return "DOMAIN: communication\nFOLLOWUP: yes\nQUESTION: Chi tiết thư tuyển dụng của TechX"

    monkeypatch.setattr("app.core.llm.llm_text", llm_text)
    reading = await read_turn("chi tiết tin đó", MAIL_TURN)
    assert reading is not None and reading.followup and reading.label == "communication"
    assert "Tóm tắt email mới nhất" in prompts[0] and "TechX tuyển" in prompts[0]
    assert "chi tiết tin đó" in prompts[0]

    async def broken(*_args: Any, **_kwargs: Any) -> str:
        raise RuntimeError("model unavailable")

    monkeypatch.setattr("app.core.llm.llm_text", broken)
    assert await read_turn("chi tiết tin đó", MAIL_TURN) is None


async def test_a_follow_up_about_mail_stays_with_mail(monkeypatch: pytest.MonkeyPatch) -> None:
    standalone = "Xem thông tin chi tiết tin tuyển dụng của SearchApi trong hộp thư"
    _read_as(monkeypatch, TurnReading("communication", True, standalone))
    query, decision, anchor = await QueryOrchestrator()._triage_in_context(
        "kiểm tra xem thông tin chi tiết về nội dung tuyển dụng của searchApi đi", MAIL_TURN
    )
    assert decision.target_agent == COMMUNICATION_AGENT_NAME
    assert decision.reason_code == FOLLOWUP_MAIL_DETAIL
    assert query == standalone and anchor is None


async def test_writing_mail_keeps_its_approval_flow(monkeypatch: pytest.MonkeyPatch) -> None:
    _read_as(monkeypatch, TurnReading("communication", True, "Soạn thư trả lời TechX"))
    _query, decision, _anchor = await QueryOrchestrator()._triage_in_context(
        "soạn thư trả lời họ đi", MAIL_TURN
    )
    assert decision.target_agent == COMMUNICATION_AGENT_NAME
    assert decision.reason_code != FOLLOWUP_MAIL_DETAIL


async def test_a_follow_up_about_documents_is_scoped_to_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    standalone = "Nói rõ hơn về bà Cao Thị Hoa Hương trong Quyết định 80/QĐ-TNVN"
    _read_as(monkeypatch, TurnReading("knowledge_research", True, standalone))
    query, decision, anchor = await QueryOrchestrator()._triage_in_context(
        "nói rõ hơn về bà ấy", DOCUMENT_TURN
    )
    assert decision.target_agent == KNOWLEDGE_RESEARCH_AGENT_NAME
    assert query == standalone and anchor


async def test_the_conversation_outweighs_the_words_of_a_follow_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    standalone = "Email của TechX nói gì về quy định tuyển dụng"
    _read_as(monkeypatch, TurnReading("knowledge_research", True, standalone))
    _query, decision, _anchor = await QueryOrchestrator()._triage_in_context(
        "cái đó nói gì", DOCUMENT_TURN
    )
    assert decision.target_agent == KNOWLEDGE_RESEARCH_AGENT_NAME


async def test_a_request_that_stands_alone_is_routed_by_the_rules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    own = "Tóm tắt email mới nhất của tôi"
    _read_as(monkeypatch, TurnReading("knowledge_research", False, own))
    query, decision, anchor = await QueryOrchestrator()._triage_in_context(own, DOCUMENT_TURN)
    assert decision.target_agent == COMMUNICATION_AGENT_NAME
    assert decision.reason_code == "SINGLE_DOMAIN_COMMUNICATION"
    assert query == own and anchor is None


async def test_thanks_after_an_answer_is_small_talk(monkeypatch: pytest.MonkeyPatch) -> None:
    _read_as(monkeypatch, TurnReading("casual", True, "Cảm ơn trợ lý"))
    _query, decision, _anchor = await QueryOrchestrator()._triage_in_context(
        "ok cảm ơn nhé", MAIL_TURN
    )
    assert decision.route_type is RouteType.CASUAL_RESPONSE


def test_a_rewrite_that_swaps_a_name_the_user_wrote_is_not_used() -> None:
    query = "xem chi tiết tin tuyển dụng của SearchApi đi"
    swapped = "DOMAIN: communication\nFOLLOWUP: yes\nQUESTION: Xem chi tiết tin của TechX Corp."
    assert parse_reading(swapped, query) == TurnReading("communication", True, query)
    kept = "DOMAIN: communication\nFOLLOWUP: yes\nQUESTION: Xem chi tiết email của SearchApi"
    assert parse_reading(kept, query) == TurnReading(
        "communication", True, "Xem chi tiết email của SearchApi"
    )
    numbered = "DOMAIN: knowledge_research\nFOLLOWUP: yes\nQUESTION: Nội dung quyết định 80"
    other = "còn quyết định 862 thì sao?"
    assert parse_reading(numbered, other) == TurnReading("knowledge_research", True, other)


MIXED = [
    {"role": "user", "content": "đưa cho tôi thông tin chi tiết đi"},
    {
        "role": "assistant",
        "source": "communication",
        "content": "VINFAST có 36 vị trí:\n4. AI Engineer - Foundation Models\n"
        "5. Senior Data Engineer/ Data Scientist – Self-Driving",
    },
    {"role": "user", "content": "chi tiết vị trí AI Engineer - Foundation Models"},
    {
        "role": "assistant",
        "source": "knowledge_research",
        "content": "Vị trí AI Engineer - Foundation Models: phát triển mô hình nền tảng [1].",
    },
]


def test_a_follow_up_belongs_to_the_answer_that_names_its_subject() -> None:
    position = "còn Senior Data Engineer/ Data Scientist – Self-Driving thì sao"
    assert origin_of(position, MIXED, "knowledge_research") == "communication"
    assert origin_of(position, MIXED, "communication") is None
    assert origin_of("nói rõ hơn về mô hình nền tảng", MIXED, "knowledge_research") is None
    assert origin_of("nói rõ hơn đi", MIXED, "knowledge_research") is None


async def test_the_reading_follows_the_origin_of_its_subject(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def llm_text(_system: str, _user: str, **_kwargs: Any) -> str:
        return "DOMAIN: knowledge_research\nFOLLOWUP: yes\nQUESTION: Chi tiết vị trí Senior Data Engineer"

    monkeypatch.setattr("app.core.llm.llm_text", llm_text)
    reading = await read_turn(
        "còn Senior Data Engineer/ Data Scientist – Self-Driving thì sao", MIXED
    )
    assert reading is not None and reading.label == "communication" and reading.followup


LONG_ANSWER = (
    "Hệ thống dùng các công nghệ sau:\n\n"
    + "1. Mô hình ngôn ngữ lớn:\n\n* "
    + "Giải thích dài. " * 160
    + "\n\n"
    "6. Giao diện:\n\n* Giao diện trực quan.\n\n"
    "7. Các kỹ thuật từ nghiên cứu khoa học:\n\n"
    "* Hệ thống áp dụng Readi cho suy luận theo lộ trình và TK-Table cho bảng thông số.\n\n"
    "8. Hybrid retrieval:\n\n* Truy hồi lai hợp nhất bằng RRF.\n"
)
LONG_HISTORY = [
    {"role": "user", "content": "Đồ án dùng những công nghệ gì?"},
    {"role": "assistant", "content": LONG_ANSWER, "source": "knowledge_research"},
]


def test_the_numbered_item_a_turn_points_at_is_found_past_the_transcript_cut() -> None:
    from app.services.routing.query.turn_reading import pointed_item

    item = pointed_item("nói rõ hơn về ý 7", LONG_HISTORY)

    assert item is not None and item[0] == 7
    assert item[1].startswith("Các kỹ thuật từ nghiên cứu khoa học")
    assert "Readi" in item[1] and "Hybrid retrieval" not in item[1]
    assert pointed_item("giải thích điểm thứ tám", LONG_HISTORY) == (
        8,
        "Hybrid retrieval: Truy hồi lai hợp nhất bằng RRF.",
    )
    assert pointed_item("nói rõ hơn về ý 12", LONG_HISTORY) is None
    assert pointed_item("tin năm 2024 có gì mới", LONG_HISTORY) is None


@pytest.mark.asyncio
async def test_a_turn_pointing_at_an_item_asks_about_that_item(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The model guessed another item and dropped the number: the item itself is asked."""
    seen: list[str] = []

    async def reply(_system: str, user: str, **_kwargs: Any) -> str:
        seen.append(user)
        return (
            "DOMAIN: knowledge_research\nFOLLOWUP: yes\n"
            "QUESTION: Nói rõ hơn về khả năng duy trì ngữ cảnh hội thoại"
        )

    monkeypatch.setattr("app.core.llm.llm_text", reply)

    reading = await read_turn("nói rõ hơn về ý 7", LONG_HISTORY)

    assert "Mục 7 của câu trả lời trước" in seen[0] and "Readi" in seen[0]
    assert reading is not None and reading.followup
    assert reading.label == "knowledge_research"
    assert reading.question.startswith("nói rõ hơn về ý 7: ")
    assert "Các kỹ thuật từ nghiên cứu khoa học" in reading.question


def test_first_and_last_items_can_be_pointed_at_without_a_number() -> None:
    from app.services.routing.query.turn_reading import pointed_item

    first = pointed_item("nói rõ hơn về ý đầu tiên", LONG_HISTORY)
    last = pointed_item("giải thích thêm mục cuối", LONG_HISTORY)

    assert first is not None and first[0] == 1
    assert last is not None and last[0] == 8 and last[1].startswith("Hybrid retrieval")
    assert pointed_item("tin thứ hai thì sao", LONG_HISTORY) is None  # the list has no item 2


def test_a_new_topic_with_a_number_is_not_a_pointer() -> None:
    from app.services.routing.query.turn_reading import pointed_item

    assert pointed_item("Phần 7 của quy chế chi tiêu nội bộ quy định gì", LONG_HISTORY) is None
    assert pointed_item("tin 7 ngày qua có gì mới", LONG_HISTORY) is None
    assert pointed_item("bài 7 trong sách nói gì", LONG_HISTORY) is None
    assert pointed_item("số 7 Tràng Tiền ở đâu", LONG_HISTORY) is None
    assert pointed_item("nói rõ hơn về ý 7 đi", LONG_HISTORY) is not None


@pytest.mark.asyncio
async def test_a_short_item_is_still_put_into_the_request(monkeypatch: pytest.MonkeyPatch) -> None:
    history = [
        {"role": "user", "content": "Dùng công nghệ gì?"},
        {
            "role": "assistant",
            "content": "1. RAG và LLM\n2. API / SQL",
            "source": "knowledge_research",
        },
    ]

    async def reply(_system: str, _user: str, **_kwargs: Any) -> str:
        return "DOMAIN: knowledge_research\nFOLLOWUP: yes\nQUESTION: nói rõ hơn về ý 2"

    monkeypatch.setattr("app.core.llm.llm_text", reply)

    reading = await read_turn("nói rõ hơn về ý 2", history)

    assert reading is not None
    assert reading.question == 'nói rõ hơn về ý 2: "API / SQL"'


def test_a_weekday_after_a_list_word_is_not_an_item() -> None:
    from app.services.routing.query.turn_reading import pointed_item

    assert pointed_item("tin thứ sáu có gì", LONG_HISTORY) is None
    assert pointed_item("bài thứ năm tuần này", LONG_HISTORY) is None
    assert pointed_item("nói rõ ý thứ bảy", LONG_HISTORY) is not None


def test_an_item_past_the_history_cut_is_read_from_the_full_answer() -> None:
    from app.services.routing.query.turn_reading import pointed_item

    cut = LONG_ANSWER[: LONG_ANSWER.index("7.")]
    history = [
        LONG_HISTORY[0],
        {"role": "assistant", "content": cut, "full": LONG_ANSWER, "source": "knowledge_research"},
    ]

    item = pointed_item("nói rõ hơn về ý 7", history)

    assert item is not None and item[0] == 7
    assert pointed_item("nói rõ hơn về ý 7", [history[0], {**history[1], "full": ""}]) is None


def test_the_last_item_is_the_last_line_when_an_answer_holds_two_lists() -> None:
    from app.services.routing.query.turn_reading import pointed_item

    history = [
        {"role": "user", "content": "So sánh"},
        {
            "role": "assistant",
            "content": "Ưu điểm:\n1. Nhanh\n2. Rẻ\n3. Gọn\n\nNhược điểm:\n1. Khó cài\n2. Ít tài liệu",
        },
    ]

    assert pointed_item("giải thích mục cuối", history) == (2, "Ít tài liệu")
    assert pointed_item("giải thích mục đầu tiên", history) == (1, "Nhanh")
