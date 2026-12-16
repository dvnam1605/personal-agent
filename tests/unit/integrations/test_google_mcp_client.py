"""Wire behaviour of the Google Workspace MCP client against a mocked transport."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from app.core.settings.google import GoogleMcpSettings
from app.domain.errors import AuthenticationError, PermissionDeniedError, RateLimitError
from app.integrations.google_mcp.client import (
    ConfirmationAnswer,
    ConfirmationRequest,
    ConfirmationUnsupportedError,
    GoogleMcpClient,
    ToolCallResult,
)

CONFIRMATION = {
    "resultType": "input_required",
    "requestState": "opaque-state",
    "inputRequests": {
        "approval_choice": {
            "method": "elicitation/create",
            "params": {
                "mode": "form",
                "message": "Gửi email tới a@example.com?",
                "requestedSchema": {
                    "type": "object",
                    "properties": {
                        "approval_choice": {
                            "type": "string",
                            "title": "Cho phép?",
                            "enum": ["ALLOW_ONCE", "DENY_ONCE"],
                            "enumNames": ["Allow once", "Don't allow"],
                        }
                    },
                },
            },
        }
    },
}


def _client(handler: Any, **settings: Any) -> tuple[GoogleMcpClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    client = GoogleMcpClient(
        "token-1", GoogleMcpSettings(**settings), transport=httpx.MockTransport(record)
    )
    return client, seen


def _reply(result: dict[str, Any]) -> httpx.Response:
    return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": result})


@pytest.mark.asyncio
async def test_a_call_carries_token_protocol_and_form_capability() -> None:
    client, seen = _client(lambda _r: _reply({"structuredContent": {"threads": []}}))

    outcome = await client.call_tool("gmail", "search_threads", {"query": "is:unread"})

    assert isinstance(outcome, ToolCallResult)
    assert outcome.content == {"threads": []}
    request = seen[0]
    assert str(request.url) == "https://gmailmcp.googleapis.com/mcp/v1"
    assert request.headers["Authorization"] == "Bearer token-1"
    assert request.headers["MCP-Protocol-Version"] == "2026-07-28"
    assert "text/event-stream" in request.headers["Accept"]
    assert request.headers["Mcp-Method"] == "tools/call"
    assert request.headers["Mcp-Name"] == "search_threads"
    body = json.loads(request.content)
    assert body["method"] == "tools/call"
    assert body["params"]["arguments"] == {"query": "is:unread"}
    meta = body["params"]["_meta"]
    assert meta["io.modelcontextprotocol/clientCapabilities"] == {"elicitation": {"form": {}}}


@pytest.mark.asyncio
async def test_the_fallback_endpoint_is_configurable() -> None:
    client, seen = _client(lambda _r: _reply({"content": []}), endpoint_path="/mcp/v1self")

    await client.call_tool("tasks", "list_tasks", {})

    assert str(seen[0].url) == "https://tasksmcp.googleapis.com/mcp/v1self"


@pytest.mark.asyncio
async def test_an_event_stream_reply_and_text_json_are_decoded() -> None:
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {"content": [{"type": "text", "text": '{"events": [1]}'}]},
    }

    def handler(_r: httpx.Request) -> httpx.Response:
        stream = f"event: message\ndata: {json.dumps(payload)}\n\n"
        return httpx.Response(200, text=stream, headers={"content-type": "text/event-stream"})

    client, _ = _client(handler)

    outcome = await client.call_tool("calendar", "list_events", {})

    assert isinstance(outcome, ToolCallResult)
    assert outcome.content == {"events": [1]}


@pytest.mark.asyncio
async def test_a_confirmation_is_returned_not_answered() -> None:
    client, seen = _client(lambda _r: _reply(CONFIRMATION))

    outcome = await client.call_tool("gmail", "send_message", {"to": ["a@example.com"]})

    assert isinstance(outcome, ConfirmationRequest)
    assert outcome.choices == (("ALLOW_ONCE", "Allow once"), ("DENY_ONCE", "Don't allow"))
    assert outcome.message == "Gửi email tới a@example.com?"
    assert len(seen) == 1


@pytest.mark.asyncio
async def test_an_answer_retries_with_the_same_arguments_and_state() -> None:
    replies = iter([CONFIRMATION, {"resultType": "complete", "content": []}])
    client, seen = _client(lambda _r: _reply(next(replies)))
    arguments = {"to": ["a@example.com"]}
    request = await client.call_tool("gmail", "send_message", arguments)
    assert isinstance(request, ConfirmationRequest)

    await client.call_tool(
        "gmail", "send_message", arguments, answer=ConfirmationAnswer(request, "ALLOW_ONCE")
    )

    params = json.loads(seen[1].content)["params"]
    assert params["requestState"] == "opaque-state"
    assert params["inputResponses"] == {
        "approval_choice": {"action": "accept", "content": {"approval_choice": "ALLOW_ONCE"}}
    }
    with pytest.raises(ValueError):
        await client.call_tool(
            "gmail", "send_message", {"to": ["b@example.com"]}, answer=ConfirmationAnswer(request)
        )
    assert ConfirmationAnswer(request).input_responses() == {
        "approval_choice": {"action": "cancel"}
    }


@pytest.mark.asyncio
async def test_a_missing_capability_error_is_named() -> None:
    error = {"code": -32021, "message": "Action could not be completed."}
    client, _ = _client(
        lambda _r: httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "error": error})
    )

    with pytest.raises(ConfirmationUnsupportedError):
        await client.call_tool("drive", "trash_file", {"fileId": "f1"})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "error"),
    [(401, AuthenticationError), (403, PermissionDeniedError), (429, RateLimitError)],
)
async def test_http_failures_become_domain_errors(status: int, error: type[Exception]) -> None:
    client, _ = _client(lambda _r: httpx.Response(status, json={}))

    with pytest.raises(error):
        await client.call_tool("calendar", "get_event", {"eventId": "e1"})


@pytest.mark.asyncio
async def test_a_tool_error_is_flagged() -> None:
    denied = {"isError": True, "content": [{"type": "text", "text": "Action canceled."}]}
    client, _ = _client(lambda _r: _reply(denied))

    outcome = await client.call_tool("drive", "get_file_metadata", {"fileId": "f1"})

    assert isinstance(outcome, ToolCallResult)
    assert outcome.is_error is True
    assert outcome.text == "Action canceled."


def test_an_empty_token_is_refused() -> None:
    with pytest.raises(AuthenticationError):
        GoogleMcpClient("  ", GoogleMcpSettings())


@pytest.mark.asyncio
async def test_listing_tools_names_only_the_method() -> None:
    client, seen = _client(lambda _r: _reply({"tools": [{"name": "list_events"}, "junk"]}))

    tools = await client.list_tools("calendar")

    assert tools == [{"name": "list_events"}]
    assert seen[0].headers["Mcp-Method"] == "tools/list"
    assert "Mcp-Name" not in seen[0].headers
