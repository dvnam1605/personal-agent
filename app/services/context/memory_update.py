"""Decide how a new fact relates to the facts already remembered: add, keep, or replace.

Memory systems such as Mem0 compare each new memory with the closest stored ones and
choose ADD, UPDATE, DELETE or NOOP, so a changed fact replaces the old one instead of
leaving two contradicting entries in the prompt; temporal stores such as Zep keep
the old one as no longer valid rather than erasing it. The same idea is applied here
without a model call, which keeps the user-controlled memory deterministic:

* a fact equal to an active one (accents, case and spacing aside) is a NOOP;
* a fact stating the same subject with the same verb and a new value ("sếp của
  tôi là B" after "sếp của tôi là A") replaces it: the old item is marked stale,
  which keeps it in history but out of the prompt, and the new item records what
  it superseded. A one-word subject ("tôi là …", "tôi ở …") is too broad to say
  two facts are about the same thing, so such facts are only added;
* anything else is added.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.domain.models.context.memory import MemoryItem
from app.services.skills.matching import unaccent_vietnamese

_COPULA = re.compile(r"^(?P<subject>.+?)\s+(?P<verb>la|bang|o|vao)\s+\S")
_MIN_SUBJECT_WORDS = 2
_MAX_SUBJECT_WORDS = 8


@dataclass(frozen=True)
class FactDecision:
    """What to do with a new fact: keep an identical one, or add it replacing ``replaces``."""

    duplicate: MemoryItem | None = None
    replaces: list[MemoryItem] = field(default_factory=list)


def _folded(text: str) -> str:
    return " ".join(unaccent_vietnamese(text).casefold().split()).strip(" .!")


def fact_subject(text: str) -> str | None:
    """The subject and verb ("sep cua toi|la"), when the subject is specific enough."""
    match = _COPULA.match(_folded(text))
    if match is None:
        return None
    subject = match.group("subject")
    if not _MIN_SUBJECT_WORDS <= len(subject.split()) <= _MAX_SUBJECT_WORDS:
        return None
    return f"{subject}|{match.group('verb')}"


def decide_fact(content: str, existing: list[MemoryItem]) -> FactDecision:
    """Compare ``content`` with the active facts; see the module docstring for the rules."""
    folded = _folded(content)
    for item in existing:
        if _folded(item.content) == folded:
            return FactDecision(duplicate=item)
    subject = fact_subject(content)
    if subject is None:
        return FactDecision()
    return FactDecision(
        replaces=[item for item in existing if fact_subject(item.content) == subject]
    )


__all__ = ["FactDecision", "decide_fact", "fact_subject"]
