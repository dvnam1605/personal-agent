"""Argument translation from the app's read tools to Google's MCP tools."""

from __future__ import annotations

import pytest

from app.domain.errors import ValidationError
from app.harness.runtime import build_first_party_tool_registry
from app.integrations.google_mcp.read_tools import (
    READ_ROUTES,
    drive_query,
    local_time,
    owned_only,
    route_for,
)
from app.tools.google_tasks import MUTATION_TOOLS as TASK_WRITES

ZONE = "Asia/Ho_Chi_Minh"


def test_only_read_tools_are_routed() -> None:
    registered = {d.name: d for d in build_first_party_tool_registry().list()}
    for name in READ_ROUTES:
        assert name not in TASK_WRITES
        if name in registered:
            assert registered[name].is_mutation is False


def test_times_become_offset_free_local_times() -> None:
    assert local_time("2026-12-14T03:00:00Z", ZONE) == "2026-12-14T10:00:00"
    assert local_time("2026-12-14T10:00:00+07:00", ZONE) == "2026-12-14T10:00:00"
    assert local_time("2026-12-14", ZONE) == "2026-12-14T00:00:00"
    assert local_time("2026-12-14T08:30:00", ZONE) == "2026-12-14T08:30:00"
    with pytest.raises(ValidationError):
        local_time("tomorrow", ZONE)


def test_list_events_arguments() -> None:
    route = route_for("calendar.list_events", {})
    assert route is not None
    built = route.build(
        {"time_min": "2026-12-14T00:00:00Z", "calendar_id": "primary", "page_size": 999}, ZONE
    )
    assert built == {
        "timeZone": ZONE,
        "startTime": "2026-12-14T07:00:00",
        "calendarId": "primary",
        "pageSize": 250,
    }


def test_a_time_bounded_search_uses_list_events_full_text() -> None:
    arguments = {"query": "họp", "time_min": "2026-12-14", "time_zone": "UTC"}
    route = route_for("calendar.search_events", arguments)
    assert route is not None and route.tool == "list_events"
    assert route.build(arguments, ZONE)["fullText"] == "họp"
    plain = route_for("calendar.search_events", {"query": "họp"})
    assert plain is not None and plain.tool == "search_events"


def test_gmail_reads() -> None:
    search = READ_ROUTES["gmail.search_messages"].build({"query": "from:a", "page_size": 80}, ZONE)
    assert search == {"view": "THREAD_VIEW_METADATA_ONLY", "query": "from:a", "pageSize": 50}
    message = READ_ROUTES["gmail.get_message"].build(
        {"message_id": "m1", "format": "metadata"}, ZONE
    )
    assert message == {"messageId": "m1", "messageFormat": "METADATA_ONLY"}
    with pytest.raises(ValidationError):
        READ_ROUTES["gmail.get_thread"].build({}, ZONE)


def test_drive_queries_are_rewritten() -> None:
    assert drive_query("báo cáo", folder_id=None, include_trashed=False) == (
        "fullText contains 'báo cáo' and trashed = false"
    )
    assert (
        drive_query(
            "name contains 'kế hoạch' and 'f1' in parents", folder_id="f2", include_trashed=True
        )
        == "(title contains 'kế hoạch' and parentId = 'f1') and parentId = 'f2'"
    )
    assert drive_query("O'Brien", folder_id=None, include_trashed=True) == (
        "fullText contains 'O\\'Brien'"
    )
    assert drive_query("rock and roll in Excel", folder_id=None, include_trashed=True) == (
        "fullText contains 'rock and roll in Excel'"
    )
    assert drive_query("owner = 'me'", folder_id=None, include_trashed=True) == "(owner = 'me')"


def test_list_folder_defaults_to_my_drive() -> None:
    built = READ_ROUTES["drive.list_folder"].build({}, ZONE)
    assert built["query"] == "parentId = 'root' and trashed = false"


def test_tasks_filter() -> None:
    assert READ_ROUTES["tasks.list"].build({"show_completed": True}, ZONE) == {
        "filter": {"taskListId": "~default", "state": "ALL"}
    }


def test_owned_only_wraps_the_query() -> None:
    assert owned_only({"query": "a or b", "pageSize": 3}) == {
        "query": "(a or b) and owner = 'me'",
        "pageSize": 3,
    }
    assert owned_only({"query": ""})["query"] == "owner = 'me'"
