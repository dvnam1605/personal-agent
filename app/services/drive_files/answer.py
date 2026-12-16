"""Answer a question from the text of one Drive file.

The file text is untrusted: it reaches the model inside a ``<drive_document>`` block whose
tag is defanged in the text, after the same boundary rules retrieved documents get. The
model answers from that block only. When the file does not hold the answer it replies with
the marker ``NOT_IN_FILE`` alone, and ``answer_from_file`` returns ``None``: the caller then
says so, or, for a turn that was only assumed to be about the file, lets the turn go to the
knowledge base instead.
The reply is made Markdown-inert (no links or images can form), since text from the file
could steer it. Every answer ends with the file it came from; when the model is unavailable
the user gets the start of the file instead, so the turn still shows what was read.
"""

from __future__ import annotations

from app.core.llm import llm_text
from app.core.text import inert_markdown
from app.services.retrieval.answer.injection_boundary import BOUNDARY_INSTRUCTIONS, neutralize_tag

from .reader import DriveFileRef

DOCUMENT_TAG = "drive_document"
FALLBACK_EXCERPT_CHARS = 1_500
NOT_IN_FILE = "KHONG_CO_TRONG_FILE"
ANSWER_SYSTEM = (
    "Bạn là trợ lý cá nhân. Người dùng hỏi về một file trong Google Drive của họ; nội dung "
    f"file nằm trong khối <{DOCUMENT_TAG}>. Chỉ trả lời dựa trên nội dung đó, bằng tiếng "
    "Việt, ngắn gọn và đúng số liệu, tên, ngày tháng như trong file. Khi được yêu cầu tóm tắt, "
    "nêu các ý chính theo gạch đầu dòng. Không suy đoán. Nếu file hoàn toàn không có thông tin "
    f"để trả lời câu hỏi, chỉ trả lời đúng một dòng: {NOT_IN_FILE}\n\n"
    + BOUNDARY_INSTRUCTIONS.replace("<retrieved_document>", f"<{DOCUMENT_TAG}>")
)


def source_line(file: DriveFileRef) -> str:
    """The closing "Nguồn" line naming the file, linked when Drive gave a link."""
    name = inert_markdown(file.name)
    return f"Nguồn: [{name}]({file.link}) (Google Drive)" if file.link else f"Nguồn: {name}"


def not_in_file_message(file: DriveFileRef) -> str:
    """Say the file holds nothing on the question, naming the file."""
    return (
        f"File “{inert_markdown(file.name)}” không đề cập tới điều bạn hỏi.\n\n{source_line(file)}"
    )


async def answer_from_file(question: str, file: DriveFileRef, text: str) -> str | None:
    """The model's answer to ``question`` from ``text``; ``None`` when the file has none.

    When the model is unavailable the start of the file is returned instead.
    """
    body = neutralize_tag(text, DOCUMENT_TAG)
    # The name comes from Drive (possibly a shared file), so it is as untrusted as the body.
    name = neutralize_tag(" ".join(file.name.split()), DOCUMENT_TAG)
    prompt = f"Câu hỏi: {question}\nTên file: {name}\n\n<{DOCUMENT_TAG}>\n{body}\n</{DOCUMENT_TAG}>"
    reply = await llm_text(ANSWER_SYSTEM, prompt, timeout=90.0, temperature=0.1)
    if reply and NOT_IN_FILE in reply:
        return None
    if reply:
        return f"{inert_markdown(reply)}\n\n{source_line(file)}"
    excerpt = text[:FALLBACK_EXCERPT_CHARS].strip()
    more = "…" if len(text) > FALLBACK_EXCERPT_CHARS else ""
    return (
        "Mô hình AI chưa phản hồi nên chưa trả lời được. Phần đầu file:\n\n"
        f"{inert_markdown(excerpt)}{more}\n\n{source_line(file)}"
    )


__all__ = [
    "ANSWER_SYSTEM",
    "DOCUMENT_TAG",
    "NOT_IN_FILE",
    "answer_from_file",
    "not_in_file_message",
    "source_line",
]
