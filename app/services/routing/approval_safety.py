"""Checks on an agentic write proposal that come from where its values came from.

An agentic run reads untrusted text (mail, documents, web pages) before it proposes
a write, and a prompt injection in that text can try to steer the write: a new
recipient, an extra attendee, a link to an attacker's page, or a write in a domain
the user never mentioned. The approval gate stops anything from running unseen;
these checks make the gate easier to use well:

* ``proposal_in_scope`` — a proposed Gmail or Calendar write must belong to a
  domain the request was routed to, or to an agent the planner assigned. Both are
  decided from the user's words before any untrusted text is read (plan, then
  execute), so a write that only an injected instruction asked for is refused.
  Tasks are low impact and not domain-routed, so they pass;
* ``approval_warnings`` — recipients, attendees and links that appear neither in
  the user's request nor in what the user asked the assistant to remember are
  listed above the approval card, so the person approving sees which values only
  untrusted content supplied. "The user's request" is what the user typed (this
  turn and their earlier turns, see ``remember_user_words``), never a rewrite of
  it: a follow-up rewritten from history can carry text quoted from mail.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from contextvars import ContextVar

_URL = re.compile(r"https?://[^\s<>()\"']+", re.IGNORECASE)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_TRAILING = ".,;:!?"
_DOMAIN_OF_TOOL = {"gmail.": "communication", "calendar.": "calendar"}
_DOMAIN_OF_AGENT = {"CommunicationAgent": "communication", "CalendarAgent": "calendar"}
_USER_WORDS: ContextVar[str | None] = ContextVar("approval_user_words", default=None)


def remember_user_words(query: str, history: Iterable[dict[str, str]] = ()) -> None:
    """Keep what the user typed in this request: their message and earlier user turns."""
    earlier = [turn.get("content") or "" for turn in history if turn.get("role") == "user"]
    _USER_WORDS.set("\n".join([*earlier, query]))


def user_words(fallback: str) -> str:
    """The user's own words for this request; ``fallback`` outside a chat request."""
    return _USER_WORDS.get() or fallback


def proposal_in_scope(
    tool_name: str, domains: Iterable[str], planned_agents: Iterable[str] = ()
) -> bool:
    """Whether the routed domains or the planned agents cover the proposed write."""
    allowed = {str(domain) for domain in domains}
    allowed |= {_DOMAIN_OF_AGENT.get(str(agent), "") for agent in planned_agents}
    for prefix, domain in _DOMAIN_OF_TOOL.items():
        if tool_name.startswith(prefix):
            return domain in allowed
    return True


def approval_warnings(
    *,
    request: str,
    personal: str = "",
    people: Iterable[str] = (),
    text: str = "",
) -> list[str]:
    """Vietnamese warnings for people and links the user did not supply themselves.

    An address or link counts as the user's only when the user wrote that whole value:
    ``a@x.vn`` is not vouched for by ``ba@x.vn``, nor a page by a longer link to it.
    """
    trusted = f"{request}\n{personal}".casefold()
    supplied = {_bare(value) for value in _EMAIL.findall(trusted) + _URL.findall(trusted)}

    def from_user(value: str) -> bool:
        bare = _bare(value)
        if "@" in bare or bare.startswith(("http://", "https://")):
            return bare in supplied
        return re.search(rf"(?<!\w){re.escape(bare)}(?!\w)", trusted) is not None

    unknown_people = [p for p in dict.fromkeys(people) if p and not from_user(p)]
    unknown_links = [u for u in dict.fromkeys(_URL.findall(text)) if not from_user(u)]
    warnings: list[str] = []
    if unknown_people:
        warnings.append(
            "Địa chỉ không có trong yêu cầu của bạn (lấy từ nội dung đã đọc): "
            + ", ".join(unknown_people)
        )
    if unknown_links:
        warnings.append("Đường link không có trong yêu cầu của bạn: " + ", ".join(unknown_links))
    return warnings


def _bare(value: str) -> str:
    return value.strip().rstrip(_TRAILING).casefold()


def warning_block(warnings: list[str]) -> str:
    """The warnings as a quoted block for the top of the approval message, or nothing."""
    return "\n".join(f"> ⚠️ **Kiểm tra kỹ:** {warning}" for warning in warnings)


__all__ = [
    "approval_warnings",
    "proposal_in_scope",
    "remember_user_words",
    "user_words",
    "warning_block",
]
