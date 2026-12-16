"""Which chat turns ask about a Drive file, and which turns point back at it."""

from __future__ import annotations

import pytest

from app.services.drive_files.request import drive_file_name, points_back, same_name


@pytest.mark.parametrize(
    ("query", "name"),
    [
        (
            "Tóm tắt file 2026_AICourse_TranThiMai.pdf trên Google Drive của tôi",
            "2026_AICourse_TranThiMai.pdf",
        ),
        ("tóm tắt file “Báo cáo quý 3” trên drive", "Báo cáo quý 3"),
        (
            "Trong tài liệu Kế hoạch 2027 của tôi trên Drive, ngân sách là bao nhiêu?",
            "Kế hoạch 2027",
        ),
        ("đọc Hợp đồng thuê nhà ở gg drive", "Hợp đồng thuê nhà"),
        (
            "Tóm tắt file Tài liệu khảo sát chi nhánh C3 trên Drive",
            "Tài liệu khảo sát chi nhánh C3",
        ),
        ("File   ghi chú họp   trên  Drive nói gì?", "ghi chú họp"),
    ],
)
def test_a_turn_naming_a_file_on_drive_gives_its_name(query: str, name: str) -> None:
    assert drive_file_name(query) == name


@pytest.mark.parametrize(
    "query",
    [
        "Tóm tắt file Báo cáo quý 3",
        "Xóa file Báo cáo quý 3 trên Drive",
        "chia sẻ file kế hoạch trên drive cho Lan",
        "tìm file hợp đồng trên drive",
        "liệt kê các file trên drive",
        "tóm tắt file mới nhất trên drive",
        "tóm tắt file nào trên drive",
        "Drive của tôi còn bao nhiêu dung lượng?",
    ],
)
def test_other_turns_are_not_drive_file_questions(query: str) -> None:
    assert drive_file_name(query) is None


def test_a_later_turn_points_back_or_names_the_file() -> None:
    name = "2026_AICourse_TranThiMai.pdf"
    assert points_back("Trong file đó, CPA của tôi là bao nhiêu?", name)
    assert points_back("tài liệu này nói gì về kinh nghiệm", name)
    assert points_back("2026_AICourse_TranThiMai có nhắc tới ACME không", name)
    assert not points_back("Lịch ngày mai thế nào?", name)
    assert not points_back("CPA là gì", "ab.pdf")
    assert not points_back("Trong đó, quy định nào mới nhất?", name)


def test_looking_inside_a_named_file_is_a_read() -> None:
    assert drive_file_name("Tìm trong file Kế hoạch 2026 trên Drive mục ngân sách") == (
        "Kế hoạch 2026"
    )
    assert drive_file_name("tìm các file hợp đồng trên drive") is None


def test_names_compare_without_case_accents_or_extension() -> None:
    assert same_name("Báo cáo Quý 3.docx", "bao cao quy 3")
    assert same_name("CV.pdf", "cv.PDF")
    assert not same_name("Báo cáo quý 3", "Báo cáo quý 4")
    assert same_name(".env", ".env")
