"""Recognise when a turn should go to the web, and when a miss may fall back to it.

Two kinds of turn search the web directly: an explicit request ("tìm trên web …",
"google: …") and a question whose words point outside the user's own data (the web
named anywhere in the sentence, or live topics such as news, prices, weather). A turn
that mentions internal sources (documents, mail, meetings, Drive) or the organisation's
rules (quy chế, quy định, chính sách, công ty) never goes there on these cues; it asks
the knowledge base first and reaches the web only through the fallback. Anything else may still reach the web as a fallback when the internal
knowledge base has nothing, unless the user scoped it to internal documents or named
an internal document number.
"""

from __future__ import annotations

import re

from app.services.skills.matching import unaccent_vietnamese

# Matched on accent-folded text; folding keeps offsets, so the question is cut from the
# original string with its diacritics.
_PREFIX = re.compile(
    r"^\s*(?:(?:hay |giup (?:toi |minh )?)?(?:tim|tra|tra cuu|search|kiem tra|xem)"
    r"(?: kiem)?(?: thong tin)? (?:tren|qua|bang) (?:web|mang|internet|google)"
    r"|(?:web|google|internet)\s*:"
    r"|search (?:web|google)"
    r")\s*(?:(?:ve|cho)\b)?\s*[:,]?\s*(?P<question>\S.*)$"
)
_NEWS = re.compile(r"^\s*(?P<question>tin tuc\b.*)$")
_CHANNEL = re.compile(
    r"\b(?:tren|qua|bang) (?:web|mang|internet|google)\b"
    r"|\bsearch (?:web|google)\b|\bgoogle (?:giup|thu|xem)\b"
)
_LIVE_TOPIC = re.compile(
    r"\b(?:tin tuc|gia vang|ty gia|gia xang|gia dau|gia (?:bitcoin|btc|usd|do la|ca phe)"
    r"|thoi tiet|chung khoan|vn ?index|ket qua (?:tran|bong da|xo so)|lich thi dau)\b"
)
_INTERNAL = re.compile(
    r"\b(?:noi bo|tai lieu|van ban|quyet dinh|cong van|email|mail|hop thu|lich hop"
    r"|cuoc hop|file|drive|quy che|quy dinh|noi quy|chinh sach|cong ty)\b"
)
_RECENT = re.compile(
    r"\b(?:hom nay|hien nay|hien tai|bay gio|moi nhat|gan day|tuan nay|thang nay|nam nay"
    r"|vua qua|sang nay|toi nay|chieu nay)\b"
)
_INTERNAL_SCOPE = re.compile(r"\b(?:noi bo|trong kho|trong (?:cac )?(?:tai lieu|van ban))\b")
_DOCUMENT_NUMBER = re.compile(r"\b\d+\s*/\s*[a-z]")
_FILLER = frozenset(
    "tim tra cuu xem giup toi minh hay kiem thong tin search ve cho voi nhe nha di a".split()
)


def parse_web_request(query: str) -> str | None:
    """What to look up when the turn is a web request; ``None`` when it is not one.

    An explicit prefix yields the question after it ("tìm trên web về X" → "X"); a cue
    elsewhere in the sentence yields the whole sentence, which needs at least two words
    of substance besides the cue itself ("xem trên web" alone is not a question).
    """
    folded = unaccent_vietnamese(query)
    match = _PREFIX.match(folded) or _NEWS.match(folded)
    if match is not None:
        if all(word.strip(".,!?") in _FILLER for word in folded[match.start("question") :].split()):
            return None
        return query[match.start("question") :].strip()
    if _INTERNAL.search(folded):
        return None
    if _LIVE_TOPIC.search(folded):
        return query.strip() or None
    if _CHANNEL.search(folded):
        words = [word for word in _CHANNEL.sub(" ", folded).split() if word not in _FILLER]
        return query.strip() if len(words) >= 2 else None
    return None


def wants_recent(question: str) -> bool:
    """Whether the answer changes from day to day, so only recent pages should count.

    Live topics (prices, rates, weather, news) and questions that say "today", "now",
    "latest" or "this week" qualify.
    """
    folded = unaccent_vietnamese(question)
    return bool(_RECENT.search(folded) or _LIVE_TOPIC.search(folded))


def allows_web_fallback(query: str) -> bool:
    """Whether a question the knowledge base could not answer may be searched on the web.

    Not when the user limited it to internal documents or named an internal document
    number ("80/QĐ-…"): the web cannot answer those, and the number would leave the
    organisation for nothing.
    """
    folded = unaccent_vietnamese(query)
    return not (_INTERNAL_SCOPE.search(folded) or _DOCUMENT_NUMBER.search(folded))
