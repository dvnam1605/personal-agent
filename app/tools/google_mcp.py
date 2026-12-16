"""Read-only Google tools answered by Google's Workspace MCP servers.

Used by the agentic path when ``GOOGLE_MCP__ENABLED`` is on, in place of the REST-backed
tool classes for the calls listed in ``READ_ROUTES``. It runs reads only: writes are
refused earlier by ``LiveToolExecutor`` and still go through the app's approval and
``ApprovalExecutionService``.

If Google asks the user to confirm a read (for example content shared by other people),
nothing here answers its confirmation form, so no consent is ever given on the user's
behalf. A Drive search is retried once limited to files the user owns, with a note that
shared files were left out; any other read fails with Google's request spelled out.

``read_file_content`` has no text for binary files (archives, packs, ...). Like the REST
download, which returns metadata with empty text, such a read answers with the file's
metadata and Google's reason instead of failing.
"""

from __future__ import annotations

import time
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings.google import GoogleMcpSettings
from app.domain.errors import ValidationError
from app.domain.models import ToolContext, ToolExecutionMetadata, ToolInput, ToolResult
from app.integrations.google_mcp.client import ConfirmationRequest, GoogleMcpClient
from app.integrations.google_mcp.read_tools import READ_ROUTES, owned_only, route_for

SHARED_SKIPPED_NOTE = (
    "Files shared by other people were left out: Google requires the user's confirmation "
    "to read them. The user can open them in Google Drive directly."
)


class GoogleMcpReadTools:
    """Run one app read tool through the matching Workspace MCP tool."""

    def __init__(self, client: GoogleMcpClient, settings: GoogleMcpSettings) -> None:
        self.client = client
        self.settings = settings

    @classmethod
    async def for_user(
        cls,
        oauth_service: Any,
        session: AsyncSession,
        user_id: str,
        tool_name: str,
        settings: GoogleMcpSettings,
    ) -> GoogleMcpReadTools:
        """Build the tools with a token limited to the scope ``tool_name`` needs."""
        route = READ_ROUTES.get(tool_name)
        if route is None:
            raise ValidationError(f"Tool '{tool_name}' has no MCP route.")
        token = await oauth_service.get_access_token(
            session, user_id, required_scopes=[route.scope]
        )
        return cls(GoogleMcpClient(token, settings), settings)

    async def execute(self, tool_input: ToolInput, context: ToolContext) -> ToolResult:
        """Call the MCP tool; provider errors propagate to the executor as ``AppError``."""
        del context
        started = time.perf_counter()
        name = tool_input.tool_name
        arguments = dict(tool_input.arguments)
        route = route_for(name, arguments)
        if route is None:
            return _result(name, started, error=f"Tool '{name}' has no MCP route.")
        try:
            mcp_arguments = route.build(arguments, self.settings.default_time_zone)
        except ValidationError as exc:
            return _result(name, started, error=exc.message)
        outcome = await self.client.call_tool(route.server, route.tool, mcp_arguments)
        narrowed = isinstance(outcome, ConfirmationRequest) and route.tool == "search_files"
        if narrowed:
            outcome = await self.client.call_tool(
                route.server, route.tool, owned_only(mcp_arguments)
            )
        if isinstance(outcome, ConfirmationRequest):
            return _result(
                name,
                started,
                error=(
                    "Google asks the user to confirm this read before it runs "
                    f"({outcome.message or route.tool}). Confirmation cannot be given here; "
                    "tell the user to open the item in Google directly."
                ),
            )
        if outcome.is_error and route.tool == "read_file_content":
            fallback = await self._metadata_only(mcp_arguments, outcome.text)
            if fallback is not None:
                return _result(name, started, output=fallback)
        if outcome.is_error:
            return _result(name, started, error=outcome.text or f"Google MCP {route.tool} failed.")
        content = outcome.content
        if narrowed and isinstance(content, dict):
            content = {**content, "note": SHARED_SKIPPED_NOTE}
        return _result(name, started, output=content)

    async def _metadata_only(self, arguments: dict[str, Any], reason: str) -> dict[str, Any] | None:
        """Describe a file whose content Google cannot turn into text, or ``None``."""
        metadata = await self.client.call_tool(
            "drive",
            "get_file_metadata",
            {"fileId": arguments["fileId"], "excludeContentSnippets": True},
        )
        if isinstance(metadata, ConfirmationRequest) or metadata.is_error:
            return None
        if not isinstance(metadata.content, dict):
            return None
        return {
            "file": metadata.content,
            "fileContent": None,
            "note": f"No text content: {reason or 'Google cannot read this file as text.'}",
        }


def _result(
    name: str, started: float, *, output: Any = None, error: str | None = None
) -> ToolResult:
    return ToolResult(
        tool_name=name,
        success=error is None,
        output=output if error is None else None,
        error=error,
        metadata=ToolExecutionMetadata(
            tool_name=name, latency_ms=(time.perf_counter() - started) * 1000.0
        ),
    )


__all__ = ["GoogleMcpReadTools"]
