"""What a conversation has been about, kept on the conversation itself.

Routing a turn needs more than the last few messages: "còn vị trí thứ năm thì sao" is
about a mail the user opened ten turns ago. After every answered turn the things it
brought up are noted with where they came from — the mail that was read, the pages
opened from it, and the names the answer listed (positions, articles, people,
document numbers). The record lives in the conversation's metadata, so it survives
restarts and is shared by every worker.

Nothing here calls a model: mail and pages come from the turn's own data, names are
the bold phrases and list heads of the answer. A name keeps the source of the turn
that mentioned it first; that is where it comes from, whichever specialist repeats it
later. The record is bounded (``MAX_ITEMS``) and holds titles and ids only, never the
content of a mail or page.

A turn answered from a Drive file (``data["drive_document"]``) opens that file: its id and
name are kept so later turns can be answered from it again, and the turn adds no names,
since they come from the file rather than a source above. Any other answered turn closes
the file (``open`` is cleared) but keeps the reference, so only the turn right after a file
read is assumed to be about it while a later "trong file đó" can still reach it.
"""

from __future__ import annotations

import logging
import re
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.text import unaccent_vietnamese
from app.infrastructure.db.models import Conversation

logger = logging.getLogger("app.services.routing.query.orchestrator")

MEMORY_KEY = "memory"
DRIVE_FILE_KEY = "drive_document"
_DRIVE_FIELDS = ("id", "name", "mime_type", "link", "modified", "open")
MAX_ITEMS = 40
_NAMES_PER_TURN = 15
_NAME_CHARS = 90
_DIGEST_ITEMS = 25
_RECALL_WORDS = 2
_RECALL_SHARE = 0.75
# Words of section heads every answer has ("Yêu cầu công việc", "Thông tin chi tiết");
# a request sharing only these with an item does not name that item.
_COMMON_WORDS = frozenset(
    "yeu cau cong viec mo quyen loi thong tin chi tiet noi dung dia diem thoi gian tong quan "
    "luu quan trong cac nhung cua cho voi trong ngoai theo duoc khong phai nay kia mot hai "
    "ket qua tom tat danh sach muc phan buoc cach thuc hien dieu kien doi tuong ly do muc "
    "tieu ghi chu ket luan gioi thieu lien quan khac chung chinh them moi nhat hien tai "
    "email thu tai lieu van ban lich hop nguoi gui nhan ngay thang nam tuan".split()
)

# Domains a remembered item can come from, and how they are named to the model.
SOURCES = {
    "communication": "hộp thư email và các trang web mà thư dẫn tới",
    "knowledge_research": "kho tài liệu nội bộ",
    "calendar": "lịch",
}

_BOLD = re.compile(r"\*\*([^*\n]{3,90})\*\*")
_LIST_HEAD = re.compile(
    r"^\s*(?:\d+[.)]|[-*•])\s+(.{3,90}?)(?:\s+—\s.*|:\s.*|:)?\s*$", re.MULTILINE
)
_MARKUP = re.compile(r"[*_`#\[\]]|\(https?://[^)]*\)")


def drive_ref(value: Any) -> dict[str, str] | None:
    """A stored Drive file reference (id and name required), or ``None``."""
    if not isinstance(value, dict) or not value.get("id") or not value.get("name"):
        return None
    return {key: str(value.get(key) or "")[:500] for key in _DRIVE_FIELDS}


def _fold(text: str) -> str:
    return " ".join(unaccent_vietnamese(text).lower().split())


def names_in(answer: str) -> list[str]:
    """The things an answer names: its bold phrases and the heads of its list items."""
    found = _BOLD.findall(answer) + _LIST_HEAD.findall(answer)
    names: list[str] = []
    seen: set[str] = set()
    for raw in found:
        name = " ".join(_MARKUP.sub("", raw).split()).strip(" :-—")
        key = _fold(name)
        if len(name) >= 3 and key not in seen:
            seen.add(key)
            names.append(name[:_NAME_CHARS])
    return names[:_NAMES_PER_TURN]


@dataclass
class ConversationMemory:
    """The mail a conversation is about, its open Drive file and the items answers named."""

    mail: dict[str, str] | None = None
    items: list[dict[str, str]] = field(default_factory=list)
    drive_file: dict[str, str] | None = None

    @classmethod
    def from_metadata(cls, metadata: dict[str, Any] | None) -> ConversationMemory:
        """Read the record back, ignoring anything that is not in its shape."""
        stored = (metadata or {}).get(MEMORY_KEY)
        if not isinstance(stored, dict):
            return cls()
        mail = stored.get("mail")
        items = [
            {key: str(item.get(key) or "") for key in ("name", "source", "ref")}
            for item in stored.get("items") or []
            if isinstance(item, dict) and item.get("name") and item.get("source") in SOURCES
        ]
        focus = (
            {key: str(mail.get(key) or "") for key in ("id", "from", "subject")}
            if isinstance(mail, dict) and mail.get("id")
            else None
        )
        return cls(mail=focus, items=items[-MAX_ITEMS:], drive_file=drive_ref(stored.get("drive")))

    def to_metadata(self) -> dict[str, Any]:
        return {"mail": self.mail, "items": self.items[-MAX_ITEMS:], "drive": self.drive_file}

    @property
    def mail_id(self) -> str | None:
        return self.mail["id"] if self.mail else None

    def note(self, source: str, answer: str, data: dict[str, Any] | None) -> None:
        """Add what one answered turn brought up; ``source`` is the turn's single domain."""
        if source not in SOURCES:
            return
        data = data or {}
        messages = data.get("messages")
        message = messages[0] if isinstance(messages, list) and len(messages) == 1 else None
        if source == "communication" and isinstance(message, dict) and "pages" in data:
            self.mail = {key: str(message.get(key) or "") for key in ("id", "from", "subject")}
            self._add(self.mail["subject"], source, self.mail["id"])
            for page in data.get("pages") or []:
                if isinstance(page, dict):
                    self._add(str(page.get("title") or ""), source, str(page.get("url") or ""))
        ref = self.mail_id if source == "communication" and self.mail_id else ""
        for name in names_in(answer):
            self._add(name, source, ref or "")
        del self.items[:-MAX_ITEMS]

    def _add(self, name: str, source: str, ref: str) -> None:
        name = " ".join(name.split())[:_NAME_CHARS]
        if len(name) < 3:
            return
        key = _fold(name)
        if any(_fold(item["name"]) == key for item in self.items):
            return
        self.items.append({"name": name, "source": source, "ref": ref})

    def recall(self, query: str) -> dict[str, str] | None:
        """The remembered item a request names, if it names one.

        An item is named when the request holds most of its distinctive words (at
        least two): a title is rarely repeated by accident, while single shared words
        and the words of ordinary section heads mean nothing.
        The item sharing the most words wins.
        """
        words = set(re.findall(r"\w+", _fold(query)))
        best: tuple[int, dict[str, str]] | None = None
        for item in self.items:
            name = {
                word
                for word in re.findall(r"\w+", _fold(item["name"]))
                if len(word) >= 3 and word not in _COMMON_WORDS
            }
            shared = len(name & words)
            if shared >= _RECALL_WORDS and shared >= _RECALL_SHARE * len(name):
                if best is None or shared > best[0]:
                    best = (shared, item)
        return best[1] if best else None

    def digest(self) -> str:
        """The record as lines for the model that reads a new turn; empty when blank."""
        lines: list[str] = []
        if self.mail:
            lines.append(f"Thư đang nói tới: {self.mail['subject']} (từ {self.mail['from']})")
        lines.extend(
            f"- [{SOURCES[item['source']]}] {item['name']}" for item in self.items[-_DIGEST_ITEMS:]
        )
        return "\n".join(lines)

    def as_answers(self) -> list[dict[str, str]]:
        """Each item as a one-line answer from its source, for tracing where a subject is from."""
        return [
            {"role": "assistant", "source": item["source"], "content": item["name"]}
            for item in self.items
        ]


# The memory of the conversation the current request belongs to; None outside one.
CURRENT_MEMORY: ContextVar[ConversationMemory | None] = ContextVar(
    "conversation_memory", default=None
)


async def _own_conversation(
    session: AsyncSession, conversation_id: str | None, user_id: str
) -> Conversation | None:
    if not conversation_id:
        return None
    conversation = await session.get(Conversation, conversation_id)
    return conversation if conversation is not None and conversation.user_id == user_id else None


async def load_memory(
    session: AsyncSession, conversation_id: str | None, user_id: str
) -> ConversationMemory | None:
    """The caller's conversation memory, also made current for this request."""
    memory: ConversationMemory | None = None
    try:
        # A savepoint, so a failed read leaves the request's transaction usable.
        async with session.begin_nested():
            conversation = await _own_conversation(session, conversation_id, user_id)
        if conversation is not None:
            memory = ConversationMemory.from_metadata(conversation.metadata_)
    except Exception:  # noqa: BLE001 - a turn without memory is still answerable
        logger.warning("load_conversation_memory_failed", exc_info=True)
    CURRENT_MEMORY.set(memory)
    return memory


async def remember_turn(
    session: AsyncSession,
    conversation_id: str | None,
    user_id: str,
    *,
    domains: list[str],
    answer: str,
    data: dict[str, Any] | None,
) -> None:
    """Note what an answered turn brought up and open or close the conversation's Drive file.

    Names are noted only for turns of a single known domain that did not read a Drive file.
    """
    opened = drive_ref((data or {}).get(DRIVE_FILE_KEY))
    current = CURRENT_MEMORY.get()
    notes = len(domains) == 1 and domains[0] in SOURCES and bool(answer.strip())
    closes = (
        opened is None
        and current is not None
        and current.drive_file is not None
        and bool(current.drive_file.get("open"))
    )
    if not conversation_id or not (notes or opened or closes):
        return
    try:
        async with session.begin_nested():
            conversation = await _own_conversation(session, conversation_id, user_id)
            if conversation is None:
                return
            metadata = dict(conversation.metadata_ or {})
            memory = ConversationMemory.from_metadata(metadata)
            if opened is not None:
                memory.drive_file = {**opened, "open": "1"}
            elif memory.drive_file is not None:
                memory.drive_file = {**memory.drive_file, "open": ""}
            if notes and opened is None:
                memory.note(domains[0], answer, data)
            metadata[MEMORY_KEY] = memory.to_metadata()
            conversation.metadata_ = metadata
    except Exception:  # noqa: BLE001 - losing a note must not fail an answered turn
        logger.warning("remember_turn_failed", exc_info=True)


__all__ = [
    "CURRENT_MEMORY",
    "DRIVE_FILE_KEY",
    "MEMORY_KEY",
    "SOURCES",
    "ConversationMemory",
    "drive_ref",
    "load_memory",
    "names_in",
    "remember_turn",
]
