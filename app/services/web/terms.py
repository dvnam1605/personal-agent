"""Turn a question into the short keyword query that is sent to the web search provider.

The keywords are also what the user sees while the search runs ("Đang tìm kiếm: …").
The model only rewrites the user's own words; without a model, or when its reply is
not a usable one-line query, the question itself (trimmed) is searched.
"""

from __future__ import annotations

from app.core.llm import llm_text

MAX_TERMS_CHARS = 150
MAX_QUESTION_CHARS = 200

TERMS_SYSTEM = (
    "Chuyển câu hỏi của người dùng thành một truy vấn tìm kiếm web ngắn gọn. "
    "Giữ ngôn ngữ của câu hỏi, giữ tên riêng, con số và mốc thời gian có trong câu hỏi; "
    "không thêm năm, địa điểm hay chi tiết mà câu hỏi không nói. Bỏ phần nhờ vả "
    '("tìm giúp tôi", "trên mạng", "cho mình hỏi") và lời chào. Tối đa 12 từ. '
    "Chỉ trả về truy vấn trên một dòng, không giải thích, không dấu ngoặc kép."
)


def _fallback(question: str) -> str:
    return " ".join(question.split())[:MAX_QUESTION_CHARS]


async def search_terms(question: str) -> str:
    """Keywords for ``question``; the trimmed question when no good rewrite comes back."""
    reply = await llm_text(TERMS_SYSTEM, question, timeout=8.0, temperature=0.0)
    if not reply or not reply.strip():
        return _fallback(question)
    terms = " ".join(reply.strip().splitlines()[0].split()).strip("\"'`“”‘’ ")
    if not terms or len(terms) > MAX_TERMS_CHARS:
        return _fallback(question)
    return terms
