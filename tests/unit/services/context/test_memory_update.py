"""Fact decisions: identical facts are kept once, a new value replaces the old one."""

from __future__ import annotations

from app.domain.enums import MemoryType
from app.domain.models.context.memory import MemoryItem
from app.services.context.memory_update import decide_fact, fact_subject


def _fact(content: str) -> MemoryItem:
    return MemoryItem(user_id="u", memory_type=MemoryType.FACT, content=content)


def test_subject_is_the_part_before_the_copula() -> None:
    assert fact_subject("Sếp của tôi là chị Lan") == "sep cua toi|la"
    assert fact_subject("Tôi thường họp vào thứ Hai") == "toi thuong hop|vao"
    assert fact_subject("Dự án Alpha") is None
    assert fact_subject("Tôi là kỹ sư") is None


def test_decisions() -> None:
    old = _fact("Sếp của tôi là anh Bình")
    assert decide_fact("SẾP CỦA TÔI LÀ ANH BÌNH", [old]).duplicate is old
    assert decide_fact("Sếp của tôi là chị Lan", [old]).replaces == [old]
    plain = decide_fact("Dự án Alpha bắt đầu tháng 1", [old])
    assert plain.duplicate is None and plain.replaces == []
