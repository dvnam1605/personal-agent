"""Web research: explicit-intent detection and cited answers from web search results."""

from app.services.web.answer import WebAnswer, WebAnswerService, WebSource, sources_markdown
from app.services.web.intent import allows_web_fallback, parse_web_request, wants_recent
from app.services.web.terms import search_terms

__all__ = [
    "WebAnswer",
    "WebAnswerService",
    "WebSource",
    "allows_web_fallback",
    "parse_web_request",
    "search_terms",
    "sources_markdown",
    "wants_recent",
]
