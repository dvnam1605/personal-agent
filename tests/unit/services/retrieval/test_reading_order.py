"""Evidence reaches the answer model in reading order, cited by label only."""

from __future__ import annotations

import uuid

import pytest

from app.domain.models.retrieval import Evidence, EvidenceBundle
from app.services.retrieval.answer.citations import CitationNumberer
from app.services.retrieval.answer.prompts import (
    SYNTHESIS_SYSTEM_PROMPT,
    build_synthesis_user_message,
)
from app.services.retrieval.answer.synthesis import PromptAnswerSynthesizer
from app.services.retrieval.evidence.packing import in_reading_order


def _item(text: str, document: str, pages: tuple[int, int] | None = None) -> Evidence:
    anchors: dict[str, object] = {}
    if pages is not None:
        anchors = {"page_start": pages[0], "page_end": pages[1]}
    return Evidence(
        evidence_id=uuid.uuid4().hex,
        kind="CHILD",
        content_raw=text,
        token_estimate=5,
        primary_chunk_id=uuid.uuid4().hex[:8],
        document_id=document,
        anchors=anchors,
    )


def _bundle(*items: Evidence) -> EvidenceBundle:
    return EvidenceBundle(
        items=list(items),
        total_tokens=5 * len(items),
        documents_used=sorted({item.document_id for item in items}),
        parent_ids_used=[],
        retrieval_trace_id="trace",
    )


def _texts(bundle: EvidenceBundle) -> list[str]:
    return [item.content_raw for item in bundle.items]


def test_units_of_one_document_follow_its_pages() -> None:
    bundle = _bundle(
        _item("office 2016 commands", "guide", (14, 15)),
        _item("windows commands", "guide", (13, 14)),
        _item("open the command prompt", "guide", (13, 13)),
    )

    assert _texts(in_reading_order(bundle)) == [
        "open the command prompt",
        "windows commands",
        "office 2016 commands",
    ]


def test_documents_stay_grouped_in_the_order_of_their_best_unit() -> None:
    bundle = _bundle(
        _item("guide p14", "guide", (14, 14)),
        _item("decision", "decision"),
        _item("guide p2", "guide", (2, 2)),
    )

    assert _texts(in_reading_order(bundle)) == ["guide p2", "guide p14", "decision"]


def test_units_without_pages_keep_their_relevance_order() -> None:
    bundle = _bundle(_item("best", "notes"), _item("second", "notes"), _item("third", "notes"))

    ordered = in_reading_order(bundle)

    assert _texts(ordered) == ["best", "second", "third"]
    assert ordered.retrieval_trace_id == bundle.retrieval_trace_id


@pytest.mark.asyncio
async def test_the_answer_cites_labels_of_the_reading_order() -> None:
    """E1 is the first unit in page order, so its citation points at that unit."""
    first_page = _item("open the command prompt", "guide", (13, 13))
    bundle = _bundle(_item("office 2016 commands", "guide", (14, 15)), first_page)
    seen: list[str] = []

    async def generate(system: str, user: str) -> str:
        seen.append(user)
        return "Mở Command Prompt bằng quyền quản trị [E1]."

    result = await PromptAnswerSynthesizer(generate=generate).synthesize(
        "Kiểm tra thế nào?", bundle
    )

    assert seen[0].index("open the command prompt") < seen[0].index("office 2016 commands")
    assert [citation.evidence_id for citation in result.citations] == [first_page.evidence_id]


def test_the_prompt_keeps_source_wording_out_of_citation_brackets() -> None:
    message = build_synthesis_user_message("Câu hỏi?", _bundle(_item("text", "guide", (1, 1))))

    assert "trong ngoặc vuông không viết gì khác" in message
    assert "Trong ngoặc vuông chỉ viết nhãn" in SYNTHESIS_SYSTEM_PROMPT
    assert "xếp theo thứ tự trang" in SYNTHESIS_SYSTEM_PROMPT


def test_a_bracket_led_by_labels_cites_them_and_drops_the_description() -> None:
    bundle = _bundle(_item("a", "guide", (1, 1)), _item("b", "guide", (2, 2)))
    numberer = CitationNumberer(bundle)

    text = numberer.rewrite(
        "Chạy lệnh [E2, HƯỚNG DẪN SỬ DỤNG, phần Version Office 2016]. Xong [E1]."
    )

    assert text == "Chạy lệnh [1]. Xong [2]."
    assert numberer.cited_ids == [bundle.items[1].evidence_id, bundle.items[0].evidence_id]


def test_a_streamed_bracket_led_by_labels_is_a_citation() -> None:
    numberer = CitationNumberer(_bundle(_item("a", "guide", (1, 1))))
    tag = "[E1; tài liệu Hướng dẫn, trang 14-15]"

    assert numberer.looks_like_citation(tag)
    assert numberer.render_bracket(tag) == "[1]"
    assert not numberer.looks_like_citation("[Theo phần 3 của tài liệu]")


def test_a_described_source_is_cited_when_it_names_one_unit() -> None:
    office = _item(
        "Version Office 2016 - 2019 - 2021\n\nCscript.exe OSPP.VBS /dstatus", "guide", (14, 15)
    )
    bundle = _bundle(_item("Version Office 2013\n\nCscript.exe", "guide", (14, 14)), office)
    numberer = CitationNumberer(bundle)

    text = numberer.rewrite(
        'Chạy lệnh /dstatus [Theo phần "Version Office 2016 - 2019 - 2021" của tài liệu '
        "HƯỚNG DẪN SỬ DỤNG, trang 14-15, ngày không rõ]."
    )

    assert text == "Chạy lệnh /dstatus [1]."
    assert numberer.cited_ids == [office.evidence_id]


def test_a_description_that_fits_no_single_unit_is_left_as_text() -> None:
    bundle = _bundle(_item("a", "guide", (14, 14)), _item("b", "guide", (14, 14)))
    numberer = CitationNumberer(bundle)
    vague = "[Theo tài liệu hướng dẫn, trang 14]"

    assert numberer.rewrite(f"Xem {vague}.") == f"Xem {vague}."
    assert numberer.render_described("[Theo quy định chung của đơn vị]") is None
    assert numberer.cited_ids == []


def test_footnotes_are_numbered_in_reading_order_whatever_their_form() -> None:
    office = _item("Version Office 2016\n\nCscript.exe /dstatus", "guide", (14, 15))
    bundle = _bundle(_item("Mở Command Prompt", "guide", (13, 13)), office)
    numberer = CitationNumberer(bundle)

    text = numberer.rewrite(
        'Chạy lệnh [Theo phần "Version Office 2016" của tài liệu, trang 14-15]. Trước đó mở cmd [E1].'
    )

    assert text == "Chạy lệnh [1]. Trước đó mở cmd [2]."
    assert numberer.cited_ids == [office.evidence_id, bundle.items[0].evidence_id]


def test_a_label_led_bracket_cites_every_label_it_names() -> None:
    from app.services.retrieval.answer.citations import _labels_only

    assert _labels_only("[E1, E2 và E3]") == "[E1, E2, E3]"
    assert _labels_only("[E1-E3]") == "[E1, E3]"
    assert _labels_only("[E7, Hướng dẫn cài đặt, phần 3]") == "[E7]"
    assert _labels_only("[E3, E1]") == "[E3, E1]"
    assert _labels_only("[xem phụ lục]") == "[xem phụ lục]"
