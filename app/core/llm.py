"""Single non-streaming chat call to the LLM gateway for short structured tasks.

Every caller has a deterministic fallback, so a gateway failure returns None
instead of raising.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from collections.abc import AsyncGenerator
from typing import Any

import httpx

from app.core.config import settings
from app.core.http import llm_http_timeout
from app.core.jsonutil import extract_json_object
from app.core.request_metrics import count_call, record_usage
from app.core.tracing import traced

logger = logging.getLogger(__name__)


@traced("llm_text", run_type="llm")
async def llm_text(
    system: str,
    user: str | list[dict[str, Any]],
    *,
    timeout: float,
    temperature: float = 0.2,
    model: str | None = None,
) -> str | None:
    """``user`` is plain text or OpenAI content parts; ``model`` overrides the primary model."""
    api_key = str(settings.llm.openai_api_key or "")
    if not api_key:
        return None
    count_call("helper")
    try:
        async with httpx.AsyncClient(timeout=llm_http_timeout(timeout)) as client:
            resp = await client.post(
                settings.llm.chat_completions_url(),
                headers={"Authorization": f"Bearer {api_key}"},
                json={
                    "model": model or settings.llm.primary_model,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                    "temperature": temperature,
                    # 9router answers with SSE unless told otherwise.
                    "stream": False,
                },
            )
            resp.raise_for_status()
            data = resp.json()
            record_usage(data.get("usage"))
            content = data["choices"][0]["message"].get("content") or ""
    except Exception as exc:  # noqa: BLE001 - callers fall back deterministically
        logger.warning("document_llm_call_failed error=%s", exc)
        return None
    return content.strip() or None


def _frame_text(data: str) -> str | None:
    """The text of one stream frame, or None for a frame that carries none.

    Gateways send frames without text (role, usage, keep-alive) and now and then a
    frame of another shape; such a frame is skipped so it cannot end the stream.
    """
    try:
        frame = json.loads(data)
    except ValueError:
        return None
    choices = frame.get("choices") if isinstance(frame, dict) else None
    choice = choices[0] if isinstance(choices, list) and choices else None
    delta = choice.get("delta") if isinstance(choice, dict) else None
    content = delta.get("content") if isinstance(delta, dict) else None
    return content if isinstance(content, str) else None


async def llm_text_stream(
    system: str, user: str, *, timeout: float, temperature: float = 0.2
) -> AsyncGenerator[str, None]:
    """The same call as ``llm_text``, yielding the answer piece by piece.

    Raises on a gateway failure or when ``timeout`` passes before the answer ends;
    the caller decides what to do with the pieces it already has.
    """
    api_key = str(settings.llm.openai_api_key or "")
    if not api_key:
        return
    count_call("helper")
    deadline = asyncio.get_running_loop().time() + timeout
    async with httpx.AsyncClient(timeout=llm_http_timeout(timeout)) as client:
        async with client.stream(
            "POST",
            settings.llm.chat_completions_url(),
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": settings.llm.primary_model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "temperature": temperature,
                "stream": True,
            },
        ) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if asyncio.get_running_loop().time() > deadline:
                    raise TimeoutError("LLM stream exceeded its deadline")
                data = line.strip().removeprefix("data:").strip()
                if not line.startswith("data:") or not data:
                    continue
                if data == "[DONE]":
                    break
                delta = _frame_text(data)
                if delta:
                    yield delta


async def llm_describe_image(
    system: str, text: str, image: bytes, media_type: str, *, timeout: float
) -> str | None:
    """One vision call: the prompt text plus the image as a data URI."""
    data = base64.b64encode(image).decode("ascii")
    parts: list[dict[str, Any]] = [
        {"type": "text", "text": text},
        {"type": "image_url", "image_url": {"url": f"data:{media_type};base64,{data}"}},
    ]
    return await llm_text(system, parts, timeout=timeout, temperature=0)


async def llm_json(
    system: str, user: str, *, timeout: float, temperature: float = 0.2
) -> dict[str, Any] | None:
    """One text call whose answer is parsed as a JSON object; None when the call or parse fails."""
    content = await llm_text(system, user, timeout=timeout, temperature=temperature)
    if content is None:
        return None
    try:
        return extract_json_object(content)
    except Exception as exc:  # noqa: BLE001 - a malformed model answer falls back like a failed call
        logger.warning("document_llm_json_invalid error=%s", exc)
        return None
