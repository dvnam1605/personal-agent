"""Phrase a structured (SQL) answer as natural prose without changing its facts.

The relation and metadata routes produce exact but report-like drafts. One short
LLM call rewrites the draft as a direct answer; the rewrite is accepted only if it
keeps exactly the draft's citation labels, adds no figure absent from the draft
and stays within a sane length. Otherwise (or when the gateway is down) the draft
is returned, so this step can change the wording but never the facts.

Only short relation drafts are rewritten. The answer is not shown until the call
returns, and a draft listing several documents is already the list the rewrite
would produce: measured with gpt-4o-mini, rewriting a nine-document list held the
first token back 10.8 s and changed only the bullet style.
"""

from __future__ import annotations

import logging
import re

from app.core.llm import llm_text
from app.services.documents.writing.quality import _number_values, _significant

logger = logging.getLogger(__name__)

PHRASE_TIMEOUT_SECONDS = 8.0
PHRASE_MAX_DOCUMENTS = 3

PHRASE_SYSTEM_PROMPT = (
    "Bạn là trợ lý tra cứu văn bản nội bộ. Bạn nhận một câu hỏi và BẢN NHÁP câu trả lời "
    "đã được tra chính xác từ cơ sở dữ liệu. Hãy viết lại thành câu trả lời tự nhiên, "
    "trả lời thẳng vào câu hỏi bằng tiếng Việt.\n"
    "1. Chỉ dùng thông tin có trong bản nháp; không thêm, không suy đoán, không bỏ văn bản "
    "nào. Giữ NGUYÊN VĂN số hiệu, ngày tháng, tên người, tên đơn vị, chức vụ, số lượng.\n"
    "2. Giữ mọi nhãn trích dẫn [1], [2], … ngay sau văn bản tương ứng; không tạo nhãn mới.\n"
    "3. Mở đầu bằng câu trả lời trực tiếp (ví dụ: 'Trong kho có một quyết định bổ nhiệm: …'). "
    "Một đến ba văn bản thì viết thành đoạn văn; từ bốn văn bản trở lên thì dùng danh sách "
    "gạch đầu dòng ngắn, mỗi dòng một văn bản.\n"
    "4. Không dùng các cụm như 'theo quan hệ đã lưu', 'trong cơ sở dữ liệu', 'bản nháp', "
    "'dữ kiện'; không chào hỏi, không đặt câu hỏi lại cho người dùng.\n"
    "Chỉ trả về câu trả lời."
)

_LABEL = re.compile(r"\[(\d+)\]")
_DOC_NUMBER = re.compile(r"\b\d{1,5}\s*[/-]\s*[A-ZĐ][\w/-]*", re.UNICODE)
_BANNED = re.compile(r"(?i)theo quan hệ đã lưu|bản nháp|cơ sở dữ liệu|dữ kiện")


def accept_phrasing(draft: str, text: str) -> bool:
    """True when ``text`` says nothing the draft does not, and drops no citation."""
    if not text or len(text) > max(400, int(len(draft) * 2.5)):
        return False
    if set(_LABEL.findall(text)) != set(_LABEL.findall(draft)):
        return False
    if _significant(_number_values(_LABEL.sub("", text))) - _number_values(_LABEL.sub("", draft)):
        return False

    def numbers(s: str) -> set[str]:
        return {re.sub(r"\s+", "", m) for m in _DOC_NUMBER.findall(s)}

    if numbers(text) - numbers(draft):
        return False
    return not _BANNED.search(text)


async def phrase_structured_answer(question: str, draft: str) -> str:
    """Natural wording for a SQL-backed answer; the draft itself when unsure."""
    if not draft.strip() or len(set(_LABEL.findall(draft))) > PHRASE_MAX_DOCUMENTS:
        return draft
    user = f"Câu hỏi: {question}\n\nBẢN NHÁP:\n{draft}"
    text = await llm_text(PHRASE_SYSTEM_PROMPT, user, timeout=PHRASE_TIMEOUT_SECONDS)
    text = (text or "").strip()
    if accept_phrasing(draft, text):
        return text
    if text:
        logger.info("structured_phrasing_rejected chars=%d", len(text))
    return draft
