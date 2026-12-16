"""The MCP-backed read tools and their wiring behind ``GOOGLE_MCP__ENABLED``."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from app.core.config import settings
from app.core.settings.google import GoogleMcpSettings
from app.domain.models import ToolContext, ToolInput
from app.harness.tool_executor import default_tool_factories
from app.integrations.google_mcp.client import GoogleMcpClient
from app.tools.google_mcp import GoogleMcpReadTools

CONTEXT = ToolContext(run_id="run-1", user_id="u1")


def _tools(result: dict[str, Any]) -> tuple[GoogleMcpReadTools, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": result})

    mcp = GoogleMcpSettings(enabled=True)
    client = GoogleMcpClient("token", mcp, transport=httpx.MockTransport(handler))
    return GoogleMcpReadTools(client, mcp), seen


@pytest.mark.asyncio
async def test_a_read_returns_the_mcp_payload() -> None:
    tools, seen = _tools({"structuredContent": {"tasks": [{"title": "Nộp báo cáo"}]}})

    result = await tools.execute(ToolInput(tool_name="tasks.list", arguments={}), CONTEXT)

    assert result.success is True
    assert result.output == {"tasks": [{"title": "Nộp báo cáo"}]}
    params = json.loads(seen[0].content)["params"]
    assert params["name"] == "list_tasks"


@pytest.mark.asyncio
async def test_a_read_google_wants_confirmed_fails_without_answering() -> None:
    confirmation = {
        "resultType": "input_required",
        "requestState": "s",
        "inputRequests": {"approval_choice": {"params": {"message": "Mở tệp được chia sẻ?"}}},
    }
    tools, seen = _tools(confirmation)

    result = await tools.execute(
        ToolInput(tool_name="drive.download_file", arguments={"file_id": "f1"}), CONTEXT
    )

    assert result.success is False
    assert "Mở tệp được chia sẻ?" in (result.error or "")
    assert len(seen) == 1


@pytest.mark.asyncio
async def test_a_drive_search_google_wants_confirmed_is_narrowed_to_owned_files() -> None:
    confirmation = {
        "resultType": "input_required",
        "requestState": "s",
        "inputRequests": {"approval_choice": {"params": {"message": "3 external items"}}},
    }
    replies = iter([confirmation, {"structuredContent": {"files": [{"id": "f1"}]}}])
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": next(replies)})

    mcp = GoogleMcpSettings(enabled=True)
    client = GoogleMcpClient("token", mcp, transport=httpx.MockTransport(handler))
    tools = GoogleMcpReadTools(client, mcp)

    result = await tools.execute(
        ToolInput(tool_name="drive.search_files", arguments={"query": "báo cáo"}), CONTEXT
    )

    assert result.success is True
    output = result.output
    assert isinstance(output, dict)
    assert output["files"] == [{"id": "f1"}]
    assert "shared by other people" in output["note"]
    retry = json.loads(seen[1].content)["params"]
    assert retry["arguments"]["query"].endswith("and owner = 'me'")
    assert "requestState" not in retry


@pytest.mark.asyncio
async def test_a_binary_file_answers_with_its_metadata() -> None:
    unsupported = {
        "isError": True,
        "content": [{"type": "text", "text": "unsupported mime type"}],
    }
    metadata = {"structuredContent": {"id": "f1", "mimeType": "application/octet-stream"}}
    replies = iter([unsupported, metadata])
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": next(replies)})

    mcp = GoogleMcpSettings(enabled=True)
    client = GoogleMcpClient("token", mcp, transport=httpx.MockTransport(handler))

    result = await GoogleMcpReadTools(client, mcp).execute(
        ToolInput(tool_name="drive.download_file", arguments={"file_id": "f1"}), CONTEXT
    )

    assert result.success is True
    output = result.output
    assert isinstance(output, dict)
    assert output["file"]["mimeType"] == "application/octet-stream"
    assert output["fileContent"] is None
    assert "unsupported mime type" in output["note"]
    assert json.loads(seen[1].content)["params"]["name"] == "get_file_metadata"


@pytest.mark.asyncio
async def test_bad_arguments_and_tool_errors_are_failures() -> None:
    tools, seen = _tools({"isError": True, "content": [{"type": "text", "text": "Not found"}]})

    missing = await tools.execute(ToolInput(tool_name="gmail.get_message", arguments={}), CONTEXT)
    failed = await tools.execute(
        ToolInput(tool_name="calendar.get_event", arguments={"event_id": "e1"}), CONTEXT
    )

    assert missing.success is False and missing.error == "message_id is required."
    assert failed.success is False and failed.error == "Not found"
    assert len(seen) == 1


class _OAuth:
    def __init__(self) -> None:
        self.scopes: list[list[str]] = []

    async def get_access_token(self, session: Any, user_id: str, required_scopes: Any) -> str:
        del session, user_id
        self.scopes.append(list(required_scopes))
        return "token"


@pytest.mark.asyncio
async def test_reads_go_to_mcp_only_when_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    oauth = _OAuth()
    tasks_factory = default_tool_factories(oauth_service=oauth)["tasks"]

    monkeypatch.setattr(settings.google_mcp, "enabled", True)
    execute = await tasks_factory(object(), "u1", "tasks.list")  # type: ignore[arg-type]
    assert isinstance(getattr(execute, "__self__", None), GoogleMcpReadTools)
    assert oauth.scopes == [["https://www.googleapis.com/auth/tasks"]]

    monkeypatch.setattr(settings.google_mcp, "enabled", False)

    class _RestTools:
        async def execute(self, tool_input: ToolInput, context: ToolContext) -> Any:
            del tool_input, context

    async def rest_for_user(*args: Any, **kwargs: Any) -> _RestTools:
        del args, kwargs
        return _RestTools()

    monkeypatch.setattr("app.tools.google_tasks.GoogleTasksTools.for_user", rest_for_user)
    execute = await tasks_factory(object(), "u1", "tasks.list")  # type: ignore[arg-type]
    assert isinstance(getattr(execute, "__self__", None), _RestTools)


def test_unknown_endpoint_is_rejected() -> None:
    with pytest.raises(ValueError):
        GoogleMcpSettings(endpoint_path="/mcp/v2")
