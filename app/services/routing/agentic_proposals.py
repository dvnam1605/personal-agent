"""Turn a specialist's proposed write into an approval proposal the user must confirm.

The agentic run never writes. When a specialist wants to change the user's
Google account it returns a ``proposed_action`` (tool name + arguments). This
module picks the proposal to put in front of the user and rebuilds it through
the same validated constructors the rule pipeline uses, so an agentic calendar
event or task is checked exactly like one typed as a command. Email drafts keep
their own path in the bridge (recipient check and critic). A tool not listed
here is refused, and the caller falls back to the rule pipeline.
"""

from __future__ import annotations

from typing import Any

from app.agents.specialist.calendar import DEFAULT_TIMEZONE, build_event_proposal
from app.domain.enums import ActionRiskLevel
from app.domain.errors import ValidationError
from app.domain.models import ProposedAction
from app.tools.google_tasks import TASKS_COMPLETE, TASKS_CREATE

DRAFT_TOOL = "gmail.create_draft"

CALENDAR_ACTIONS: dict[str, str] = {
    "calendar.create_event": "create_event",
    "calendar.update_event": "update_event",
    "calendar.delete_event": "delete_event",
    "calendar.add_attendee": "add_attendee",
    "calendar.remove_attendee": "remove_attendee",
}
TASK_TOOLS = frozenset({TASKS_CREATE, TASKS_COMPLETE})
SUPPORTED_TOOLS = frozenset({DRAFT_TOOL, *CALENDAR_ACTIONS, *TASK_TOOLS})


def proposed_actions(state: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Every well-formed ``(tool name, arguments)`` the run proposed, in plan order."""
    found: list[tuple[str, dict[str, Any]]] = []
    for entry in state.get("needs_approval") or []:
        proposal = entry.get("proposed_action") if isinstance(entry, dict) else None
        if not isinstance(proposal, dict):
            continue
        tool_name, arguments = proposal.get("tool_name"), proposal.get("arguments")
        if isinstance(tool_name, str) and isinstance(arguments, dict):
            found.append((tool_name, arguments))
    return found


def pick_proposal(state: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """The proposal to ask about: an email draft first, else the first supported write."""
    supported = [item for item in proposed_actions(state) if item[0] in SUPPORTED_TOOLS]
    drafts = [item for item in supported if item[0] == DRAFT_TOOL]
    return (drafts or supported or [None])[0]


def build_proposal(tool_name: str, arguments: dict[str, Any]) -> ProposedAction:
    """A validated calendar or task proposal; raises ``ValidationError`` when incomplete."""
    if tool_name in CALENDAR_ACTIONS:
        return build_event_proposal(
            action_type=CALENDAR_ACTIONS[tool_name],
            summary=_text(arguments.get("summary")),
            start=_text(arguments.get("start")),
            end=_text(arguments.get("end")),
            attendee_emails=_emails(arguments.get("attendees")),
            location=_text(arguments.get("location")),
            description=_text(arguments.get("description")),
            timezone=_text(arguments.get("time_zone") or arguments.get("timezone"))
            or DEFAULT_TIMEZONE,
            event_id=_text(arguments.get("event_id")),
        )
    if tool_name == TASKS_CREATE:
        title = _text(arguments.get("title"))
        if not title:
            raise ValidationError("Task proposal requires a title.", details={"tool": tool_name})
        due = _text(arguments.get("due"))
        when = f" (hạn {due})" if due else ""
        return ProposedAction(
            action_type="create_task",
            description=f"Thêm việc “{title}”{when} vào Google Tasks.",
            tool_name=TASKS_CREATE,
            parameters={"title": title, "due": due},
            risk_level=ActionRiskLevel.LOW_IMPACT_WRITE,
            requires_approval=True,
        )
    if tool_name == TASKS_COMPLETE:
        task_id = _text(arguments.get("task_id"))
        if not task_id:
            raise ValidationError(
                "Task completion requires a task_id.", details={"tool": tool_name}
            )
        title = _text(arguments.get("title")) or task_id
        return ProposedAction(
            action_type="complete_task",
            description=f"Đánh dấu xong việc “{title}” trên Google Tasks.",
            tool_name=TASKS_COMPLETE,
            parameters={"task_id": task_id, "title": title},
            risk_level=ActionRiskLevel.LOW_IMPACT_WRITE,
            requires_approval=True,
        )
    raise ValidationError(f"Unsupported proposal tool {tool_name!r}.", details={"tool": tool_name})


def proposal_message(findings: str, proposal: ProposedAction) -> str:
    """What the user reads above the approval card: what was found, then what will change."""
    lines = [*([findings, ""] if findings else []), f"#### 📝 Đề xuất: {proposal.description}"]
    for key in ("summary", "start", "end", "location", "title", "due"):
        value = proposal.parameters.get(key)
        if value:
            lines.append(f"- **{key}:** {value}")
    attendees = proposal.parameters.get("attendees")
    if attendees:
        lines.append(f"- **attendees:** {', '.join(str(item) for item in attendees)}")
    lines += ["", "> 💡 *Nhấn **Duyệt** để thực hiện, hoặc **Từ chối** để bỏ qua.*"]
    return "\n".join(lines)


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _emails(value: Any) -> list[str] | None:
    """Attendees given as addresses or as ``{"email": ...}`` objects; None when absent."""
    if value is None:
        return None
    items = value if isinstance(value, list) else [value]
    emails = [str(item.get("email") if isinstance(item, dict) else item).strip() for item in items]
    return [email for email in emails if email and email != "None"]
