"""Hosted decision judge: TypeSafe Jev over its ``/v1/systemone`` endpoint.

The request body is the shared contract from :mod:`.types`, so this backend is
a thin HTTP adapter. The state usually carries retrieved document text, which
leaves the machine: enable this backend only where sending corpus text to
TypeSafe is acceptable. The model build is pinned, never ``jev-latest``.
"""

from __future__ import annotations

from typing import Any

import httpx
from pydantic import TypeAdapter, ValidationError

from app.services.retrieval.search.decision.types import (
    Answer,
    DecisionJudgeError,
    Question,
    State,
)

_ANSWER = TypeAdapter(Answer)


class JevDecisionJudge:
    """Sends one state and its questions per call; maps HTTP and schema failures to one error."""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = "https://api.typesafe.ai",
        model: str = "jev-1.14.0",
        timeout_seconds: float = 5.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("api_key is required")
        self._api_key = api_key
        self._url = base_url.rstrip("/") + "/v1/systemone"
        self.model_name = model
        self._timeout = httpx.Timeout(timeout_seconds, connect=min(3.0, timeout_seconds))
        self._client = client

    async def decide(self, state: State, questions: dict[str, Question]) -> dict[str, Answer]:
        body = {
            "model": self.model_name,
            "state": state,
            "questions": {key: q.model_dump(exclude_none=True) for key, q in questions.items()},
        }
        payload = await self._post(body)
        try:
            raw_answers: dict[str, Any] = payload["answers"]
            return {key: _ANSWER.validate_python(raw_answers[key]) for key in questions}
        except (KeyError, TypeError, ValidationError) as exc:
            raise DecisionJudgeError(f"unexpected Jev response: {exc}") from exc

    async def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self._api_key}"}
        try:
            if self._client is not None:
                resp = await self._client.post(
                    self._url, json=body, headers=headers, timeout=self._timeout
                )
            else:
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    resp = await client.post(self._url, json=body, headers=headers)
            resp.raise_for_status()
            data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise DecisionJudgeError(f"Jev call failed: {exc}") from exc
        if not isinstance(data, dict):
            raise DecisionJudgeError("Jev response is not an object")
        return data
