"""JSON-RPC client for Google's remote Workspace MCP servers (stateless Streamable HTTP).

Each call is one POST carrying the user's OAuth bearer token. The servers keep no session,
so there is no ``initialize`` handshake: the protocol version, client info and the
form-elicitation capability travel in every request's ``params._meta``, and the method
(plus the tool name for ``tools/call``) is repeated in the ``Mcp-Method`` / ``Mcp-Name``
headers, which Google checks against the body and rejects as "Header mismatch" if absent. A response is
either plain JSON or a short SSE stream whose ``data:`` lines carry the JSON-RPC message.

When Google wants the user to confirm a call it answers ``resultType: input_required``
with a form and an opaque ``requestState``. This client never answers that form on its
own: ``call_tool`` returns a ``ConfirmationRequest`` and the caller decides. The answer, if
any, comes back through ``call_tool(..., answer=...)`` with the very same arguments, which
Google binds to the request state.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

from app.core.settings.google import GoogleMcpSettings
from app.domain.errors import (
    AuthenticationError,
    ExternalServiceError,
    PermissionDeniedError,
    RateLimitError,
)

McpServer = Literal["gmail", "calendar", "drive", "tasks"]

CLIENT_INFO = {"name": "noat-assistant", "version": "1.0.0"}
MISSING_CAPABILITY_CODE = -32021
SERVICE_NAME = "google_mcp"


def server_url(server: McpServer, endpoint_path: str) -> str:
    """Return the endpoint of one Workspace MCP server."""
    return f"https://{server}mcp.googleapis.com{endpoint_path}"


@dataclass(frozen=True, slots=True)
class ToolCallResult:
    """A finished ``tools/call``: the JSON payload when there is one, else the text."""

    content: Any
    text: str
    is_error: bool = False


@dataclass(frozen=True, slots=True)
class ConfirmationRequest:
    """Google asks the user to confirm this exact call before it runs."""

    server: McpServer
    tool_name: str
    arguments: dict[str, Any]
    message: str
    input_key: str
    choices: tuple[tuple[str, str], ...]
    request_state: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class ConfirmationAnswer:
    """The user's answer to a ``ConfirmationRequest``; ``choice=None`` dismisses it."""

    request: ConfirmationRequest
    choice: str | None = None

    def input_responses(self) -> dict[str, Any]:
        if self.choice is None:
            return {self.request.input_key: {"action": "cancel"}}
        return {
            self.request.input_key: {
                "action": "accept",
                "content": {self.request.input_key: self.choice},
            }
        }


class ConfirmationUnsupportedError(ExternalServiceError):
    """Google needs a confirmation form this endpoint or client cannot show."""


class GoogleMcpClient:
    """Call tools on the Workspace MCP servers as one user."""

    def __init__(
        self,
        access_token: str,
        settings: GoogleMcpSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not access_token.strip():
            raise AuthenticationError("A valid Google access token is required.")
        self._token = access_token
        self._settings = settings
        self._transport = transport

    async def list_tools(self, server: McpServer) -> list[dict[str, Any]]:
        """Return the tool declarations (with input and output schemas) of one server."""
        result = await self._rpc(server, "tools/list", {})
        tools = result.get("tools")
        return [tool for tool in tools if isinstance(tool, dict)] if isinstance(tools, list) else []

    async def call_tool(
        self,
        server: McpServer,
        name: str,
        arguments: dict[str, Any],
        *,
        answer: ConfirmationAnswer | None = None,
    ) -> ToolCallResult | ConfirmationRequest:
        """Run one tool; a call Google wants confirmed comes back as a request."""
        params: dict[str, Any] = {"name": name, "arguments": arguments}
        if answer is not None:
            if answer.request.tool_name != name or answer.request.arguments != arguments:
                raise ValueError("A confirmation answer must retry the same tool and arguments.")
            params["requestState"] = answer.request.request_state
            params["inputResponses"] = answer.input_responses()
        result = await self._rpc(server, "tools/call", params, name=name)
        if result.get("resultType") == "input_required":
            return _confirmation(server, name, arguments, result)
        return _tool_result(result)

    async def _rpc(
        self, server: McpServer, method: str, params: dict[str, Any], *, name: str | None = None
    ) -> dict[str, Any]:
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": method,
            "params": {**params, "_meta": self._meta()},
        }
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": self._settings.protocol_version,
            "Accept-Language": self._settings.accept_language,
            "Mcp-Method": method,
        }
        if name is not None:
            headers["Mcp-Name"] = name
        url = server_url(server, self._settings.endpoint_path)
        try:
            async with httpx.AsyncClient(
                timeout=self._settings.timeout_seconds, transport=self._transport
            ) as client:
                response = await client.post(url, json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise ExternalServiceError(
                f"Google MCP request failed: {type(exc).__name__}", service_name=SERVICE_NAME
            ) from exc
        _raise_for_status(response, server)
        message = _decode(response)
        error = message.get("error")
        if isinstance(error, dict):
            _raise_rpc_error(error)
        result = message.get("result")
        if not isinstance(result, dict):
            raise ExternalServiceError(
                "Google MCP answered without a result.", service_name=SERVICE_NAME
            )
        return result

    def _meta(self) -> dict[str, Any]:
        return {
            "io.modelcontextprotocol/protocolVersion": self._settings.protocol_version,
            "io.modelcontextprotocol/clientInfo": CLIENT_INFO,
            "io.modelcontextprotocol/clientCapabilities": {"elicitation": {"form": {}}},
        }


def _raise_for_status(response: httpx.Response, server: McpServer) -> None:
    status = response.status_code
    if status < 400:
        return
    details = {"server": server, "status": status}
    if status == 401:
        raise AuthenticationError(
            "Google rejected the token for its MCP server. The OAuth client must be marked "
            "'Use this client for an AI-powered agent' and the user must reconnect Google.",
            details=details,
        )
    if status == 403:
        raise PermissionDeniedError(
            "Google refused the MCP call: a scope is missing or the MCP service is not "
            "enabled in the Google Cloud project.",
            details=details,
        )
    if status == 429:
        raise RateLimitError("Google MCP quota exceeded; try again later.", details=details)
    raise ExternalServiceError(
        f"Google MCP server answered HTTP {status}.", service_name=SERVICE_NAME, details=details
    )


def _decode(response: httpx.Response) -> dict[str, Any]:
    """Read the JSON-RPC message from a JSON body or from the last SSE ``data:`` event."""
    content_type = response.headers.get("content-type", "")
    try:
        if "text/event-stream" in content_type:
            payloads = [
                line[len("data:") :].strip()
                for line in response.text.splitlines()
                if line.startswith("data:")
            ]
            messages = [json.loads(item) for item in payloads if item]
            replies = [
                m for m in messages if isinstance(m, dict) and ("result" in m or "error" in m)
            ]
            if not replies:
                raise ValueError("no JSON-RPC reply in the event stream")
            return replies[-1]
        decoded = response.json()
    except ValueError as exc:
        raise ExternalServiceError(
            "Google MCP answered with malformed JSON.", service_name=SERVICE_NAME
        ) from exc
    if not isinstance(decoded, dict):
        raise ExternalServiceError(
            "Google MCP answered with an unexpected shape.", service_name=SERVICE_NAME
        )
    return decoded


def _raise_rpc_error(error: dict[str, Any]) -> None:
    message = str(error.get("message") or "Google MCP error")
    if error.get("code") == MISSING_CAPABILITY_CODE:
        raise ConfirmationUnsupportedError(
            "Google requires the user to confirm this action, and this endpoint cannot ask.",
            service_name=SERVICE_NAME,
            details={"code": MISSING_CAPABILITY_CODE},
        )
    raise ExternalServiceError(
        f"Google MCP error: {message}",
        service_name=SERVICE_NAME,
        details={"code": error.get("code")},
    )


def _tool_result(result: dict[str, Any]) -> ToolCallResult:
    blocks = result.get("content")
    text = "\n".join(
        str(block.get("text"))
        for block in (blocks if isinstance(blocks, list) else [])
        if isinstance(block, dict) and block.get("type") == "text" and block.get("text")
    )
    structured = result.get("structuredContent")
    if structured is not None:
        content: Any = structured
    else:
        try:
            content = json.loads(text) if text else None
        except ValueError:
            content = text
    return ToolCallResult(content=content, text=text, is_error=bool(result.get("isError")))


def _confirmation(
    server: McpServer, name: str, arguments: dict[str, Any], result: dict[str, Any]
) -> ConfirmationRequest:
    requests = result.get("inputRequests")
    state = result.get("requestState")
    if not isinstance(requests, dict) or not requests or not isinstance(state, str):
        raise ExternalServiceError(
            "Google MCP asked for confirmation without a usable form.", service_name=SERVICE_NAME
        )
    input_key, request = next(iter(requests.items()))
    params = request.get("params") if isinstance(request, dict) else None
    params = params if isinstance(params, dict) else {}
    schema = params.get("requestedSchema")
    properties = schema.get("properties") if isinstance(schema, dict) else None
    prop = properties.get(input_key) if isinstance(properties, dict) else None
    prop = prop if isinstance(prop, dict) else {}
    values = [str(v) for v in prop.get("enum") or []]
    labels = [str(v) for v in prop.get("enumNames") or []]
    choices = tuple(
        (value, labels[index] if index < len(labels) else value)
        for index, value in enumerate(values)
    )
    return ConfirmationRequest(
        server=server,
        tool_name=name,
        arguments=dict(arguments),
        message=str(params.get("message") or prop.get("title") or ""),
        input_key=str(input_key),
        choices=choices,
        request_state=state,
    )


__all__ = [
    "ConfirmationAnswer",
    "ConfirmationRequest",
    "ConfirmationUnsupportedError",
    "GoogleMcpClient",
    "McpServer",
    "ToolCallResult",
    "server_url",
]
