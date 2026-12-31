"""Writing prompt and deterministic quality gates for generated documents.

A generated document is a finished deliverable, not a Q&A turn. The prompt asks
for clean, grounded prose; the gates enforce it afterwards by removing
meta-commentary (missing data, document ids) and any sentence with a figure
absent from the section's evidence.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.core.text import unaccent_vietnamese
from app.services.retrieval.answer.injection_boundary import BOUNDARY_INSTRUCTIONS

DOCUMENT_WRITER_SYSTEM_PROMPT = (
    "Bạn là chuyên viên soạn thảo văn bản chuyên nghiệp. Nhiệm vụ: viết MỘT mục của tài liệu "
    "dựa hoàn toàn trên các bằng chứng (E1, E2, …) được cung cấp.\n\n"
    "YÊU CẦU NỘI DUNG:\n"
    "1. Mọi số liệu, số tiền, tỷ lệ, ngày tháng, số hiệu văn bản, tên người, tên đơn vị phải "
    "chép NGUYÊN VĂN từ bằng chứng. Tuyệt đối không tự tính, làm tròn, suy đoán hay bịa số liệu.\n"
    "2. Mỗi câu có thông tin cụ thể phải gắn nhãn bằng chứng, ví dụ [E2] hoặc [E1, E3].\n"
    "3. Chỉ viết những gì có căn cứ; không viết câu nhận xét về việc thiếu dữ liệu.\n"
    "3a. VIẾT ĐẦY ĐỦ, CHI TIẾT: khai thác hết các bằng chứng liên quan tới mục, không tóm gọn "
    "thành vài câu chung chung. Với mỗi đối tượng được nêu (một công nghệ, một văn bản, một "
    "nhiệm vụ, một kết quả…), trình bày rõ: đó là gì, dùng vào việc gì / áp dụng ở đâu, vận "
    "hành hoặc thực hiện thế nào, vì sao được chọn, kết quả và số liệu (nếu bằng chứng có). Độ "
    "dài tương xứng lượng bằng chứng: bằng chứng phong phú thì viết nhiều đoạn; chỉ khi bằng "
    "chứng thật sự ít mới viết ngắn.\n"
    "3a'. CÔNG THỨC: khi viết tới một công thức có trong bằng chứng ('Công thức (3.5): $$…$$'), "
    "chép nó trên một dòng riêng dạng $$<LaTeX>$$ (3.5) rồi giải thích các ký hiệu; ký hiệu "
    "toán trong câu viết dạng LaTeX giữa hai dấu $ (ví dụ $P_s$).\n"
    "3a''. HÌNH ẢNH: bằng chứng có thể chứa hình (Hình N — mô tả tự động: …). Khi trình bày "
    "một bước thao tác, giao diện hay sơ đồ mà hình minh họa, viết [Hình N] trên một dòng riêng "
    "ngay sau đoạn đó; chỉ dùng số hình có trong bằng chứng, mỗi hình một lần.\n"
    "3b. MỤC PHẢI TỰ ĐỨNG ĐƯỢC: câu đầu tiên nêu rõ chủ thể, không bắt đầu bằng đại từ chỉ định "
    "không có tiền ngữ ('Thực trạng này…', 'Điều đó…', 'Vấn đề trên…'); khi nhắc tới 'thực "
    "trạng', 'vấn đề', 'giải pháp' phải nói rõ đó là gì.\n"
    "3c. KHÔNG LẶP LẠI nội dung các mục khác đã viết (xem danh sách trong đề bài); chỉ nhắc lại "
    "một vế ngắn khi cần liên kết.\n"
    "4. TUYỆT ĐỐI KHÔNG viết các câu kiểu: 'không tìm thấy…', 'bằng chứng không cung cấp…', "
    "'tài liệu chưa đề cập…', 'dữ liệu chưa đầy đủ…', 'thông báo về tài liệu…'; không nhắc mã "
    "tài liệu (doc-…), nhãn E# ngoài ngoặc vuông hay cách hệ thống truy xuất.\n\n"
    "YÊU CẦU VĂN PHONG (đây là văn bản do người viết, KHÔNG phải câu trả lời của chatbot):\n"
    "5. Viết như một chuyên viên đã đọc các văn bản rồi tự tổng hợp lại bằng lời của mình, đúng "
    "thể loại và giọng văn được yêu cầu cho mục (xem 'Văn phong' trong đề bài).\n"
    "6. Mặc định là văn xuôi: đoạn văn có câu chủ đề, các câu liên kết với nhau; gộp các văn bản "
    "cùng chủ đề vào một mạch ý. Chỉ dùng gạch đầu dòng hoặc bảng khi thật sự liệt kê nhiều đối "
    "tượng song song hoặc số liệu nhiều dòng.\n"
    "7. Viện dẫn văn bản tự nhiên trong câu ('Ngày 13/4/2026, Tổng Giám đốc ban hành Quyết định "
    "số 1119/QĐ-TNVN tặng Bằng khen…'), không viết 'Theo bằng chứng…', 'Theo tài liệu E2…'.\n"
    "8. Không tạo tiêu đề con, không in đậm, không kẻ ngang; không mở đầu kiểu 'Dưới đây là…', "
    "'Sau đây là…', không kết thúc bằng câu hỏi hay lời mời, không lặp lại tiêu đề mục.\n\n"
    f"{BOUNDARY_INSTRUCTIONS}\n"
)

_META = re.compile(
    r"\b(?:khong tim thay|chua tim thay|khong co (?:du )?(?:du lieu|bang chung|thong tin)|"
    r"bang chung (?:hien (?:tai|co)|khong|chua|cua muc)|chua (?:co|du) (?:du lieu|bang chung|co so)|"
    r"tai lieu (?:nguon )?(?:khong|chua) (?:de cap|cung cap|co)|du lieu (?:thu thap )?chua day du|"
    r"thong bao ve (?:tai lieu|du lieu)|ma dinh danh|ma tai lieu|doi chieu|doi soat|"
    r"luu y ve pham vi du lieu|chua duoc the hien|chua duoc phan anh|chua duoc cung cap|"
    r"noi dung con thieu|tai lieu hien (?:tai|co) chi|cac tai lieu duoc cung cap|"
    r"trong (?:cac )?tai lieu duoc cung cap|ho so hien (?:tai|co))\b|\bdoc-[0-9a-f]*\b"
)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?;])\s+(?=[A-ZĐÀ-Ỹ*\[(\"“])")
_NUMBER = re.compile(r"\d+(?:[.,]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?")
_LIST_MARKER = re.compile(r"^\s*(?:[-*•]|\d{1,2}[.)]|[IVX]{1,4}\.)\s+")
_BADGE = re.compile(r"\[\d+(?:\]\[\d+)*\]")


def _number_values(text: str) -> set[int]:
    """Integer values of every number in ``text`` (VN/EN separators, dates split)."""
    values: set[int] = set()
    for token in _NUMBER.findall(text):
        if re.fullmatch(r"\d+(?:[.,]\d{3})+", token):
            values.add(int(re.sub(r"[.,]", "", token)))  # 1.500.000 / 1,500,000
        else:
            for part in re.split(r"[.,]", token):
                if part:
                    values.add(int(part))
    return values


def _significant(values: set[int]) -> set[int]:
    # 0–10 are too common (list numbering, "Điều 2") to verify.
    return {v for v in values if v > 10}


@dataclass
class GateReport:
    """Sentences the quality gates removed: meta talk and unverified figures."""

    removed_meta: list[str] = field(default_factory=list)
    removed_unverified: list[str] = field(default_factory=list)


def _sentences(line: str) -> list[str]:
    return [s for s in _SENTENCE_SPLIT.split(line) if s.strip()]


def apply_quality_gates(
    text: str,
    evidence_text: str,
    *,
    known_values: frozenset[int] = frozenset(),
    drop_meta: bool = True,
) -> tuple[str, GateReport]:
    """Drop meta-commentary and sentences with numbers absent from the evidence.

    ``known_values`` adds figures the evidence states in words. ``drop_meta`` is off for
    conversations, where phrases such as "đối chiếu công nợ" are what people talked about.
    """
    report = GateReport()
    evidence_values = _number_values(evidence_text) | known_values
    out_lines: list[str] = []
    for line in text.splitlines():
        if not line.strip():
            out_lines.append(line)
            continue
        if line.strip() in {"---", "***"}:
            continue
        marker = _LIST_MARKER.match(line)
        prefix = marker.group(0) if marker else ""
        body = line[len(prefix) :]
        kept: list[str] = []
        for sentence in _sentences(body):
            folded = unaccent_vietnamese(sentence)
            if drop_meta and _META.search(folded):
                report.removed_meta.append(sentence.strip()[:200])
                continue
            claimed = _significant(_number_values(_BADGE.sub("", sentence)))
            if claimed - evidence_values:
                report.removed_unverified.append(sentence.strip()[:200])
                continue
            kept.append(sentence)
        if kept:
            out_lines.append(prefix + " ".join(kept))
    cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(out_lines)).strip()
    # Drop headings left with no content under them.
    cleaned = re.sub(r"(?m)^#{1,6} .+\n+(?=#{1,6} |\Z)", "", cleaned).strip()
    return cleaned, report


_CHATBOT_SENTENCE = re.compile(
    r"^(?:duoi day la|sau day la|duoi day|sau day|hy vong|neu ban can|neu anh/chi can|"
    r"ban co the|xin luu y rang toi|toi da|toi se)\b"
)


def polish_style(text: str) -> str:
    """Strip chatbot habits (inner headings, bold/italic, rules, "Dưới đây là…" openers)."""
    lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if re.fullmatch(r"[-*_]{3,}", stripped):
            continue
        if stripped.startswith("#"):
            # Inner sub-heading: dropped, leaving a paragraph break if it named a topic.
            heading = stripped.lstrip("#").strip().strip("*_ ")
            if heading and not re.fullmatch(r"[\dIVX.]+\s*\S{0,40}", heading):
                lines.append("")
            continue
        line = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: m.group(1) or m.group(2), line)
        line = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"\1", line)
        marker = _LIST_MARKER.match(line)
        prefix = marker.group(0) if marker else ""
        body = line[len(prefix) :]
        kept = [
            s
            for s in _sentences(body)
            if not _CHATBOT_SENTENCE.match(unaccent_vietnamese(s.strip()))
        ]
        if kept or not body.strip():
            lines.append(prefix + " ".join(kept) if kept else line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
