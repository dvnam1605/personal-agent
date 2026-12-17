"""Web search in the query orchestrator: asked for in words, or after an internal miss.

A turn that asks for the web ("tìm trên web …", "giá vàng hôm nay", "… trên mạng") is
answered from the web directly. A knowledge question the internal documents could not
answer at all is searched on the web as well, and that answer is added below the
internal one under its own heading, so the user always sees which part came from where.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from app.core.config import settings
from app.core.live_tokens import emit_status
from app.core.text import inert_markdown
from app.domain.enums import RouteType
from app.domain.errors import ExternalServiceError
from app.domain.models.retrieval.sufficiency import SufficiencyStatus
from app.domain.models.routing.route import RouteDecision
from app.integrations.tavily import TavilyWebSearchProvider
from app.services.web import (
    WebAnswerService,
    allows_web_fallback,
    parse_web_request,
    search_terms,
    sources_markdown,
)

from ..models import QueryResult, route_info
from .memory import MemoryMixin

# Records keep the orchestrator's logger name.
logger = logging.getLogger("app.services.routing.query.orchestrator")

WEB_UNAVAILABLE = (
    "Tìm kiếm web chưa được cấu hình (thiếu WEB_SEARCH__API_KEY). "
    "Tôi vẫn trả lời được từ tài liệu nội bộ, lịch và email."
)
WEB_FAILED = "Không tìm được trên web lúc này. Bạn thử lại sau ít phút."


def searching_status(terms: str) -> str:
    """The progress line shown while the provider is searching."""
    return f"Đang tìm kiếm: {terms}"


@dataclass(frozen=True)
class WebLookup:
    """One web search: the keywords sent, the answer with its sources, and turn data."""

    terms: str
    message: str
    status: str = "completed"
    data: dict[str, Any] = field(default_factory=dict)


class WebMixin(MemoryMixin):
    """Answer from the web when the turn asks for it or the documents have nothing.

    Only the user's question goes to the provider, rewritten into keywords; nothing from
    internal documents, mail or memory is added. Results reach the model inside the
    untrusted web boundary and every answer lists the pages it cites.
    """

    def _web_service(self) -> WebAnswerService | None:
        if self._web_answer_service is not None:
            return self._web_answer_service
        if not settings.web_search.api_key:
            return None
        provider = TavilyWebSearchProvider(settings.web_search)
        return WebAnswerService(provider, max_results=settings.web_search.max_results)

    async def _look_up_web(self, question: str) -> WebLookup | None:
        """Search for ``question`` and answer it; ``None`` when web search is not set up."""
        service = self._web_service()
        if service is None:
            return None
        terms = await search_terms(question)
        emit_status(searching_status(terms))
        try:
            answer = await service.answer(question, search_query=terms)
        except ExternalServiceError:
            return WebLookup(terms=terms, message=WEB_FAILED, status="blocked")
        return WebLookup(
            terms=terms,
            message=answer.answer + "\n" + sources_markdown(answer.sources),
            data={
                "web_query": terms,
                "web_sources": [vars(source) for source in answer.sources],
            },
        )

    async def _maybe_handle_web(
        self, query: str, run_id: str, decision: RouteDecision
    ) -> QueryResult | None:
        """Answer a turn that asks for the web; ``None`` when the turn is not one."""
        if decision.route_type is RouteType.REJECT:
            return None
        question = parse_web_request(query)
        if question is None:
            return None
        route = route_info(decision)
        lookup = await self._look_up_web(question)
        if lookup is None:
            return QueryResult(
                run_id=run_id, status="blocked", message=WEB_UNAVAILABLE, route=route
            )
        return QueryResult(
            run_id=run_id,
            status=lookup.status,
            message=lookup.message,
            route=route,
            data=lookup.data,
        )

    def _wants_web_fallback(self, query: str, data: dict[str, Any] | None) -> bool:
        """Whether the internal answer says the documents have nothing and the web may be tried.

        Citations do not rule it out: a refusal may still cite the evidence it checked.
        """
        data = data or {}
        if data.get("sufficiency") != SufficiencyStatus.INSUFFICIENT.value:
            return False
        if not settings.web_search.fallback_on_miss:
            return False
        configured = self._web_answer_service is not None or bool(settings.web_search.api_key)
        return configured and allows_web_fallback(query)

    async def _web_fallback(self, query: str) -> tuple[str, dict[str, Any]] | None:
        """The web section added below an internal miss, with its turn data."""
        try:
            lookup = await self._look_up_web(query)
        except Exception:  # noqa: BLE001 - the internal answer must survive a web failure
            logger.warning("web_fallback_failed", exc_info=True)
            return None
        if lookup is None:
            return None
        if lookup.status != "completed":
            return "\n\n" + lookup.message, {}
        heading = (
            "**Kết quả trên web** — thông tin chung trên Internet, không phải tài liệu "
            f"nội bộ (từ khóa: “{inert_markdown(lookup.terms)}”)"
        )
        return f"\n\n{heading}\n\n{lookup.message}", lookup.data

    async def _with_web_fallback(self, query: str, result: QueryResult) -> QueryResult:
        """``result`` with the web section appended when the documents had nothing."""
        if not self._wants_web_fallback(query, result.data):
            return result
        extra = await self._web_fallback(query)
        if extra is None:
            return result
        text, data = extra
        return result.model_copy(
            update={"message": result.message + text, "data": {**result.data, **data}}
        )
