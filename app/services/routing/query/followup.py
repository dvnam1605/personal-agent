"""Follow-up resolution: turn a conversational turn into a standalone query.

A turn that points into the previous answer is rewritten into a self-contained
question and its retrieval is scoped to the documents that answer cited; other
follow-ups are condensed with the previous question before triage. Which specialist
a turn belongs to is read from the conversation, not from the turn's words alone: a
turn asking more about mail read earlier stays with mail, which the document store
knows nothing about.
"""

from __future__ import annotations

import asyncio
import logging
import re
from contextvars import ContextVar

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.declarations import COMMUNICATION_AGENT_NAME, KNOWLEDGE_RESEARCH_AGENT_NAME
from app.core.request_metrics import stage
from app.domain.enums import RouteType
from app.domain.models.routing.route import RouteDecision
from app.services.routing.llm_classifier import decision_from_label, needs_llm_fallback

from .base import OrchestratorBase
from .mail.detail import FOLLOWUP_MAIL_DETAIL
from .parsing import is_communication_draft, is_communication_mutation
from .turn_reading import TurnReading, read_turn

# Records keep the orchestrator's logger name.
logger = logging.getLogger("app.services.routing.query.orchestrator")


# Profile-selected documents read together in one scoped RAG pass.
_RAG_MAX_SCOPED_DOCUMENTS = 8

# Longest stored turn fed back into follow-up rewriting and triage (prompts cut further).
_HISTORY_CHARS = 4000
_LAST_ANSWER_CHARS = 40_000

# Per-request follow-up scope: (documents the previous answer cited, the line pointed at).
_FOLLOWUP_SCOPE: ContextVar[tuple[list[str], str] | None] = ContextVar(
    "_FOLLOWUP_SCOPE", default=None
)
# Per-request: the turn was already rewritten into a standalone question, so
# retrieval must not spend a second LLM call rewriting it again.
_FOLLOWUP_REWRITTEN: ContextVar[bool] = ContextVar("_FOLLOWUP_REWRITTEN", default=False)


FOLLOWUP_PATTERNS: list[re.Pattern[str]] = [
    re.compile(
        r"^\s*(còn|tiếp|thế còn|vậy còn|ngoài ra|chi tiết hơn|xem thêm|nữa không|hết chưa)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(còn\s+(?:văn\s+bản|tài\s+liệu|quyết\s+định|báo\s+cáo|hợp\s+đồng|biên\s+bản|file)\s+nào"
        r"|còn\s+gì\s+nữa\s+không|còn\s+nữa\s+không|tiếp\s+tục|tiếp\s+đi)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(ông\s+ấy|bà\s+ấy|anh\s+ấy|chị\s+ấy|người\s+đó"
        r"|(?:văn\s+bản|tài\s+liệu|quyết\s+định|báo\s+cáo|hợp\s+đồng|biên\s+bản|file)\s+(?:đó|này|trên))\b",
        re.IGNORECASE,
    ),
]


def is_followup_query(query: str) -> bool:
    """Detect if a user turn is a conversational follow-up depending on prior context."""
    q = query.strip().lower()
    for pattern in FOLLOWUP_PATTERNS:
        if pattern.search(q):
            return True
    words = q.split()
    if len(words) <= 5 and ("còn" in words or "nữa" in words or "tiếp" in words or "hết" in words):
        return True
    return False


# Function words of a follow-up request: they say *how* to answer, not *what*.
_FOLLOWUP_STOPWORDS = frozenset(
    "trinh bay chi tiet cho toi minh em ban hay giai thich ro hon them noi ve cai nay "
    "do kia la gi the nao sao di nhe voi cua va cac nhung mot phan tich lam xem duoc "
    "khong can muon biet ky tom tat mo ta cu the hoi tiep nua o tren duoi "
    "ra hoat dong y nghia vai tro gom bao nhieu".split()
)
_TOKEN = re.compile(r"\w+", re.UNICODE)


def _folded_tokens(text: str) -> list[str]:
    from app.core.text import unaccent_vietnamese

    return _TOKEN.findall(unaccent_vietnamese(text).lower())


def answer_anchor(query: str, history: list[dict[str, str]] | None) -> str | None:
    """The lines of the previous answer this turn points at, if any.

    Lines are scored by shared non-request word pairs; pairs with a number weigh more.
    """
    if not history:
        return None
    answer = next(
        (m.get("content", "") for m in reversed(history) if m.get("role") == "assistant"), ""
    )
    if not answer:
        return None
    tokens = _folded_tokens(query)
    # A turn naming what the answer never mentioned ("Office 2016", "lệnh") asks
    # something new; one built from the answer's own words points into it.
    answer_words = set(_folded_tokens(answer))
    novel = [t for t in tokens if t not in _FOLLOWUP_STOPWORDS and t not in answer_words]
    if any(t.isdigit() for t in novel) or len(novel) >= 2:
        return None
    pairs = [
        (a, b)
        for a, b in zip(tokens, tokens[1:], strict=False)
        if not (a in _FOLLOWUP_STOPWORDS and b in _FOLLOWUP_STOPWORDS)
    ]
    if not pairs:
        return None
    scored: list[tuple[int, int, str]] = []
    for idx, line in enumerate(answer.splitlines()):
        clean = line.strip()
        if not clean:
            continue
        words = _folded_tokens(clean)
        line_pairs = set(zip(words, words[1:], strict=False))
        score = sum(
            2 if (a.isdigit() or b.isdigit()) else 1 for a, b in pairs if (a, b) in line_pairs
        )
        if score:
            scored.append((score, -idx, clean))
    if not scored:
        return None
    best = max(scored)[0]
    lines = [
        text for score, _, text in sorted(scored, key=lambda t: t[1], reverse=True) if score == best
    ]
    excerpt = " ".join(re.sub(r"[*_#>`]|\[\d+\]", "", ln).strip(" -") for ln in lines[:2])
    return excerpt[:600] or None


_STANDALONE_PROMPT = (
    "Viết lại câu hỏi tiếp nối của người dùng thành MỘT câu hỏi độc lập, đầy đủ chủ thể, "
    "bằng tiếng Việt, để tìm trong kho tài liệu. Dùng câu hỏi trước và đoạn câu trả lời mà "
    "người dùng đang nhắc tới để nêu rõ họ hỏi về điều gì (tên khái niệm, tên phần, tên tài "
    "liệu). Giữ yêu cầu của người dùng (trình bày chi tiết, so sánh…). Chỉ trả về câu hỏi."
)


async def standalone_followup(query: str, history: list[dict[str, str]], anchor: str) -> str:
    """A self-contained question for a turn that points into the previous answer."""
    previous = next(
        (m.get("content", "").strip() for m in reversed(history) if m.get("role") == "user"), ""
    )
    fallback = f"{previous} — {anchor} ({query})" if previous else f"{anchor} ({query})"
    try:
        from app.core.llm import llm_text

        rewritten = await llm_text(
            _STANDALONE_PROMPT,
            f"Câu hỏi trước: {previous}\nĐoạn được nhắc tới: {anchor}\nCâu hỏi tiếp nối: {query}",
            timeout=15.0,
            temperature=0.0,
        )
    except Exception:  # noqa: BLE001 - the deterministic condensation is fine
        rewritten = None
    rewritten = (rewritten or "").strip().strip('"')
    if not rewritten or len(rewritten) > 400 or "\n" in rewritten:
        return fallback
    return rewritten


def condense_query_with_history(
    query: str, history: list[dict[str, str]], *, force: bool = False
) -> str:
    """Condense a follow-up query with the prior conversation subject/entities.

    ``force`` condenses even when no follow-up phrase matched.
    """
    if not history or not (force or is_followup_query(query)):
        return query

    last_user_query = ""
    for msg in reversed(history):
        if msg.get("role") == "user":
            last_user_query = msg.get("content", "").strip()
            break

    if not last_user_query:
        return query

    # Substitute the person from the previous question for the pronoun, keeping the rest.
    person = _PERSON_MENTION.search(last_user_query)
    if person and _PERSON_PRONOUN.search(query):
        return _PERSON_PRONOUN.sub(person.group(0).strip(), query, count=1)
    # "còn … nào nữa không", "chi tiết hơn": same question, asking for more.
    return f"{last_user_query} ({query})"


# Honorific + capitalised name, e.g. "ông Nguyễn Văn An" (no names hard-coded).
_PERSON_MENTION = re.compile(
    r"\b(?:ông|bà|anh|chị|đồng chí|đ/c|thầy|cô)\s+"
    r"[A-ZĐÀ-Ỹ][\wÀ-ỹ]*(?:\s+[A-ZĐÀ-Ỹ][\wÀ-ỹ]*){0,4}"
)
_PERSON_PRONOUN = re.compile(r"\b(?:ông|bà|anh|chị|người)\s+(?:ấy|đó|này)\b", re.IGNORECASE)


class FollowupMixin(OrchestratorBase):
    """Conversation history and follow-up handling for ``QueryOrchestrator``.

    The client supplies ``conversation_id``, so every read here is bound to the
    caller: a conversation owned by someone else contributes no history and no scope.
    """

    @staticmethod
    async def _load_conversation_history(
        session: AsyncSession,
        conversation_id: str | None,
        user_id: str,
        limit: int = 6,
    ) -> list[dict[str, str]]:
        """The caller's own recent turns, each cut to a bounded length.

        An answer also carries ``source``: the domains of the run that produced it, so
        a later turn can be read knowing whether it follows mail, documents or calendar.
        The latest answer also keeps its ``full`` text, which a turn pointing at one of
        its numbered items is resolved against.
        """
        if not conversation_id:
            return []
        try:
            from app.infrastructure.db.models import AssistantRun, Conversation, Message

            stmt = (
                select(Message, AssistantRun.domains)
                .join(Conversation, Conversation.id == Message.conversation_id)
                .outerjoin(AssistantRun, AssistantRun.id == Message.run_id)
                .where(Message.conversation_id == conversation_id, Conversation.user_id == user_id)
                # Older turns saved both messages with one timestamp: the answer sorts after
                # its question.
                .order_by(Message.created_at.desc(), Message.role == "user")
                .limit(limit)
            )
            # A savepoint, so a failed read leaves the request's transaction usable.
            async with session.begin_nested():
                res = await session.execute(stmt)
                rows = list(reversed(res.all()))
            history = [
                {
                    "role": message.role,
                    "content": message.content[:_HISTORY_CHARS],
                    "source": ",".join(domains or []) if message.role == "assistant" else "",
                }
                for message, domains in rows
            ]
            for turn, (message, _domains) in zip(reversed(history), reversed(rows), strict=True):
                if message.role == "assistant":
                    turn["full"] = message.content[:_LAST_ANSWER_CHARS]
                    break
            return history
        except Exception:  # noqa: BLE001 - a turn without history is still answerable
            logger.warning("load_conversation_history_failed", exc_info=True)
            return []

    @staticmethod
    async def _set_followup_scope(
        session: AsyncSession, conversation_id: str | None, user_id: str, anchor: str | None
    ) -> None:
        """Scope a follow-up's retrieval to what the caller's previous answer cited."""
        _FOLLOWUP_SCOPE.set(None)
        _FOLLOWUP_REWRITTEN.set(bool(anchor))
        if not anchor or not conversation_id:
            return
        try:
            # A savepoint, so a failed read leaves the request's transaction usable.
            async with session.begin_nested():
                ids = await FollowupMixin._cited_document_ids(session, conversation_id, user_id)
            if ids:
                _FOLLOWUP_SCOPE.set((ids, anchor))
        except Exception:  # noqa: BLE001 - an unscoped follow-up still works
            logger.warning("followup_scope_failed", exc_info=True)

    @staticmethod
    async def _cited_document_ids(
        session: AsyncSession, conversation_id: str, user_id: str
    ) -> list[str]:
        """Documents the caller's last answer in this conversation cited, most relevant first."""
        from app.infrastructure.db.models import (
            AssistantRun,
            Conversation,
            Message,
            RunEvidence,
        )

        message = (
            await session.execute(
                select(Message)
                .join(Conversation, Conversation.id == Message.conversation_id)
                .where(
                    Message.conversation_id == conversation_id,
                    Message.role == "assistant",
                    Conversation.user_id == user_id,
                )
                .order_by(Message.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if message is None:
            return []
        data = (message.metadata_ or {}).get("data") or {}
        ids = [
            str(c.get("document_id"))
            for c in data.get("citations") or []
            if isinstance(c, dict) and c.get("document_id")
        ]
        if not ids and message.run_id:
            ids = list(
                (
                    await session.execute(
                        select(RunEvidence.document_id)
                        .join(AssistantRun, AssistantRun.id == RunEvidence.run_id)
                        .where(
                            RunEvidence.run_id == message.run_id,
                            RunEvidence.cited,
                            AssistantRun.user_id == user_id,
                        )
                    )
                ).scalars()
            )
        return list(dict.fromkeys(i for i in ids if i))[:_RAG_MAX_SCOPED_DOCUMENTS]

    async def _route_reading(
        self, query: str, history: list[dict[str, str]], reading: TurnReading
    ) -> tuple[str, RouteDecision, str | None]:
        """Route a turn from its reading of the conversation.

        A turn that stands on its own is routed by the rules; the reading only settles
        what they leave open. A follow-up is routed as its standalone question, and
        there the conversation wins over the rules when they name different
        specialists: the words of a follow-up say little about where it belongs. A
        follow-up about mail goes to the mail specialist's detail path, except for
        drafts and mailbox changes, which keep their approval flow.
        """
        effective = reading.question
        with stage("triage"):
            rules = await asyncio.to_thread(self._triage.triage, effective, use_llm=False)
        read = decision_from_label(effective, reading.label)
        logger.info(
            "turn_read_in_conversation label=%s followup=%s rules=%s standalone=%r",
            reading.label,
            reading.followup,
            rules.reason_code,
            effective[:160],
        )
        if not reading.followup:
            return effective, (read if needs_llm_fallback(rules) and read else rules), None
        writes_mail = any(
            is_communication_draft(text) or is_communication_mutation(text)
            for text in (query, effective)
        )
        if read is not None and read.target_agent == COMMUNICATION_AGENT_NAME and not writes_mail:
            mail = read.model_copy(
                update={
                    "reason_code": FOLLOWUP_MAIL_DETAIL,
                    "reasoning": "Follow-up about mail read earlier in the conversation.",
                }
            )
            return effective, mail, None
        decision = rules
        if read is not None and (
            needs_llm_fallback(rules)
            or (
                rules.route_type is RouteType.DIRECT_SPECIALIST
                and read.route_type is RouteType.DIRECT_SPECIALIST
                and rules.target_agent != read.target_agent
                and not writes_mail
            )
        ):
            decision = read
        scoped = decision.target_agent == KNOWLEDGE_RESEARCH_AGENT_NAME
        return effective, decision, (answer_anchor(query, history) or effective) if scoped else None

    async def _triage_in_context(
        self, query: str, history: list[dict[str, str]] | None
    ) -> tuple[str, RouteDecision, str | None]:
        """Route a turn with its conversation: resolve follow-ups, never ask twice.

        With earlier turns, the model first reads the new turn against them (see
        ``turn_reading``) and the route follows that reading. When the model cannot be
        used, the older word-based resolution applies: a turn pointing into the
        previous answer becomes a standalone question, other follow-ups and too-vague
        turns are condensed with the previous question.
        """
        if history:
            with stage("followup_rewrite"):
                reading = await read_turn(query, history)
            if reading is not None:
                return await self._route_reading(query, history, reading)
        effective_query = query
        anchor = answer_anchor(query, history) if history else None
        if history and anchor:
            with stage("followup_rewrite"):
                effective_query = await standalone_followup(query, history, anchor)
            logger.info(
                "followup_resolved_from_answer",
                extra={"original": query, "standalone": effective_query},
            )
        elif history and is_followup_query(query):
            effective_query = condense_query_with_history(query, history)
            logger.info(
                "condensed_followup_query",
                extra={"original": query, "condensed": effective_query},
            )
        # Triage is CPU-bound regex work and may make a blocking LLM call; keep it off the event loop.
        with stage("triage"):
            decision = await asyncio.to_thread(self._triage.triage, effective_query)
        if decision.route_type is RouteType.CLARIFICATION and history and effective_query == query:
            condensed = condense_query_with_history(query, history, force=True)
            if condensed != query:
                retried = await asyncio.to_thread(self._triage.triage, condensed)
                if retried.route_type is not RouteType.CLARIFICATION:
                    logger.info(
                        "clarification_resolved_from_history",
                        extra={"original": query, "condensed": condensed},
                    )
                    return condensed, retried, None
        return effective_query, decision, anchor
