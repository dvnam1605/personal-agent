"""How the agentic path's read-only Google tools map onto Google's MCP tools.

The specialists keep calling the app's own tool names and argument shapes; each route
here names the MCP server and tool that answers it and turns the arguments into what
that tool documents (camelCase names, local times without offsets, Drive's structured
query syntax). Tools without a faithful MCP counterpart — free/busy and free-slot search,
which ``suggest_time`` only approximates — stay on REST and are simply not listed.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.domain.errors import ValidationError
from app.integrations.google_calendar import CALENDAR_READONLY_SCOPE
from app.integrations.google_drive.parsing import DRIVE_READONLY_SCOPE
from app.integrations.google_gmail.adapter import GMAIL_READ_SCOPE
from app.integrations.google_mcp.client import McpServer
from app.integrations.google_tasks import TASKS_SCOPE

ArgumentBuilder = Callable[[dict[str, Any], str], dict[str, Any]]

GMAIL_PAGE_LIMIT = 50
CALENDAR_SEARCH_PAGE_LIMIT = 50
_MESSAGE_FORMATS = {"minimal": "MINIMAL", "metadata": "METADATA_ONLY", "raw": "RAW"}
_DRIVE_ORDER_FIELDS = ("modifiedTime", "viewedByMeTime")
_NAME_TERM = re.compile(r"\bname\s*(contains|!=|=)", re.IGNORECASE)
_PARENTS_TERM = re.compile(r"'([^'\\]+)'\s+in\s+parents", re.IGNORECASE)
# A Drive query names a field and compares it ("name contains '…'", "'id' in parents");
# plain words such as "rock and roll" or "tips in Excel" are a full-text search.
_QUERY_TERM = re.compile(
    r"\b(?:name|title|fulltext|mimetype|modifiedtime|createdtime|viewedbymetime|trashed"
    r"|starred|sharedwithme|owner|parentid|visibility|properties|appproperties)\s*"
    r"(?:contains\b|!=|<=|>=|=|<|>)"
    r"|'[^']*'\s+in\s+(?:parents|owners|writers|readers)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class McpRoute:
    """The MCP tool answering one app tool, with the scope its token needs."""

    server: McpServer
    tool: str
    scope: str
    build: ArgumentBuilder


def _put(target: dict[str, Any], key: str, value: Any) -> None:
    if value is not None and value != "":
        target[key] = value


def _page_size(value: Any, limit: int) -> int | None:
    if value is None:
        return None
    try:
        return max(1, min(int(value), limit))
    except (TypeError, ValueError) as exc:
        raise ValidationError("page_size must be an integer.") from exc


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValidationError(f"Unknown time zone: {name}") from exc


def local_time(value: Any, zone: str) -> str:
    """Turn a date or RFC 3339 datetime into the offset-free local time MCP expects."""
    text = str(value).strip()
    try:
        if len(text) == 10:
            return f"{date.fromisoformat(text).isoformat()}T00:00:00"
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValidationError(f"Invalid date or datetime: {text}") from exc
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(_zone(zone)).replace(tzinfo=None)
    return parsed.isoformat(timespec="seconds")


def _calendar_range(args: dict[str, Any], default_zone: str) -> dict[str, Any]:
    zone = str(args.get("time_zone") or default_zone)
    out: dict[str, Any] = {"timeZone": zone}
    if args.get("time_min"):
        out["startTime"] = local_time(args["time_min"], zone)
    if args.get("time_max"):
        out["endTime"] = local_time(args["time_max"], zone)
    return out


def _list_events(args: dict[str, Any], default_zone: str) -> dict[str, Any]:
    out = _calendar_range(args, default_zone)
    _put(out, "calendarId", args.get("calendar_id"))
    _put(out, "pageSize", _page_size(args.get("page_size"), 250))
    _put(out, "pageToken", args.get("page_token"))
    _put(out, "fullText", args.get("query"))
    return out


def _search_events(args: dict[str, Any], default_zone: str) -> dict[str, Any]:
    query = str(args.get("query") or "").strip()
    if not query:
        raise ValidationError("query is required.")
    out: dict[str, Any] = {"query": query}
    _put(out, "pageSize", _page_size(args.get("page_size"), CALENDAR_SEARCH_PAGE_LIMIT))
    _put(out, "pageToken", args.get("page_token"))
    return out


def _get_event(args: dict[str, Any], default_zone: str) -> dict[str, Any]:
    del default_zone
    event_id = str(args.get("event_id") or "").strip()
    if not event_id:
        raise ValidationError("event_id is required.")
    out: dict[str, Any] = {"eventId": event_id}
    _put(out, "calendarId", args.get("calendar_id"))
    return out


def _search_threads(args: dict[str, Any], default_zone: str) -> dict[str, Any]:
    del default_zone
    out: dict[str, Any] = {"view": "THREAD_VIEW_METADATA_ONLY"}
    _put(out, "query", args.get("query"))
    _put(out, "pageSize", _page_size(args.get("page_size"), GMAIL_PAGE_LIMIT))
    _put(out, "pageToken", args.get("page_token"))
    if args.get("include_spam_trash"):
        out["includeTrash"] = True
    return out


def _message_format(args: dict[str, Any]) -> str:
    return _MESSAGE_FORMATS.get(str(args.get("format") or "").lower(), "PLAIN_TEXT")


def _get_message(args: dict[str, Any], default_zone: str) -> dict[str, Any]:
    del default_zone
    message_id = str(args.get("message_id") or "").strip()
    if not message_id:
        raise ValidationError("message_id is required.")
    return {"messageId": message_id, "messageFormat": _message_format(args)}


def _get_thread(args: dict[str, Any], default_zone: str) -> dict[str, Any]:
    del default_zone
    thread_id = str(args.get("thread_id") or "").strip()
    if not thread_id:
        raise ValidationError("thread_id is required.")
    return {"threadId": thread_id, "messageFormat": _message_format(args)}


def _quoted(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def drive_query(query: str | None, *, folder_id: str | None, include_trashed: bool) -> str:
    """Rewrite a Drive v3 ``q`` (or plain words) into the MCP structured query syntax."""
    clauses: list[str] = []
    text = (query or "").strip()
    if text:
        if _QUERY_TERM.search(text):
            text = _NAME_TERM.sub(lambda m: f"title {m.group(1)}", text)
            text = _PARENTS_TERM.sub(lambda m: f"parentId = '{m.group(1)}'", text)
            clauses.append(f"({text})")
        else:
            clauses.append(f"fullText contains {_quoted(text)}")
    if folder_id and folder_id.strip():
        clauses.append(f"parentId = {_quoted(folder_id.strip())}")
    if not include_trashed:
        clauses.append("trashed = false")
    return " and ".join(clauses)


def owned_only(arguments: dict[str, Any]) -> dict[str, Any]:
    """Limit a ``search_files`` call to files the user owns.

    Google asks for the user's confirmation before an agent reads files shared by other
    people; restricting the search to owned files is the only way to answer without it.
    """
    query = str(arguments.get("query") or "").strip()
    owned = f"({query}) and owner = 'me'" if query else "owner = 'me'"
    return {**arguments, "query": owned}


def _drive_order(value: Any) -> str | None:
    text = str(value or "").strip()
    return text if text.split(" ", 1)[0] in _DRIVE_ORDER_FIELDS else None


def _search_files(args: dict[str, Any], default_zone: str) -> dict[str, Any]:
    del default_zone
    out: dict[str, Any] = {
        "query": drive_query(
            args.get("query"),
            folder_id=args.get("folder_id"),
            include_trashed=bool(args.get("include_trashed")),
        )
    }
    _put(out, "pageSize", _page_size(args.get("page_size"), 100))
    _put(out, "pageToken", args.get("page_token"))
    _put(out, "orderBy", _drive_order(args.get("order_by")))
    return out


def _list_folder(args: dict[str, Any], default_zone: str) -> dict[str, Any]:
    folder = str(args.get("folder_id") or "root")
    return _search_files({**args, "query": None, "folder_id": folder}, default_zone)


def _file_id(args: dict[str, Any]) -> str:
    file_id = str(args.get("file_id") or "").strip()
    if not file_id:
        raise ValidationError("file_id is required.")
    return file_id


def _get_metadata(args: dict[str, Any], default_zone: str) -> dict[str, Any]:
    del default_zone
    return {"fileId": _file_id(args), "excludeContentSnippets": True}


def _read_file(args: dict[str, Any], default_zone: str) -> dict[str, Any]:
    del default_zone
    return {"fileId": _file_id(args)}


def _list_tasks(args: dict[str, Any], default_zone: str) -> dict[str, Any]:
    del default_zone
    state = "ALL" if args.get("show_completed") else "UNCOMPLETED"
    return {"filter": {"taskListId": "~default", "state": state}}


READ_ROUTES: dict[str, McpRoute] = {
    "calendar.list_events": McpRoute(
        "calendar", "list_events", CALENDAR_READONLY_SCOPE, _list_events
    ),
    "calendar.search_events": McpRoute(
        "calendar", "search_events", CALENDAR_READONLY_SCOPE, _search_events
    ),
    "calendar.get_event": McpRoute("calendar", "get_event", CALENDAR_READONLY_SCOPE, _get_event),
    "gmail.search_messages": McpRoute("gmail", "search_threads", GMAIL_READ_SCOPE, _search_threads),
    "gmail.list_threads": McpRoute("gmail", "search_threads", GMAIL_READ_SCOPE, _search_threads),
    "gmail.get_message": McpRoute("gmail", "get_message", GMAIL_READ_SCOPE, _get_message),
    "gmail.get_thread": McpRoute("gmail", "get_thread", GMAIL_READ_SCOPE, _get_thread),
    "drive.search_files": McpRoute("drive", "search_files", DRIVE_READONLY_SCOPE, _search_files),
    "drive.list_folder": McpRoute("drive", "search_files", DRIVE_READONLY_SCOPE, _list_folder),
    "drive.get_metadata": McpRoute(
        "drive", "get_file_metadata", DRIVE_READONLY_SCOPE, _get_metadata
    ),
    "drive.download_file": McpRoute("drive", "read_file_content", DRIVE_READONLY_SCOPE, _read_file),
    "tasks.list": McpRoute("tasks", "list_tasks", TASKS_SCOPE, _list_tasks),
}


def route_for(tool_name: str, arguments: dict[str, Any]) -> McpRoute | None:
    """Pick the MCP route for one call, or ``None`` to keep it on REST.

    ``calendar.search_events`` with a time window becomes ``list_events`` with
    ``fullText``, because the MCP ``search_events`` has no time bounds.
    """
    if tool_name == "calendar.search_events" and (
        arguments.get("time_min") or arguments.get("time_max") or arguments.get("calendar_id")
    ):
        return READ_ROUTES["calendar.list_events"]
    return READ_ROUTES.get(tool_name)


__all__ = ["READ_ROUTES", "McpRoute", "drive_query", "local_time", "owned_only", "route_for"]
