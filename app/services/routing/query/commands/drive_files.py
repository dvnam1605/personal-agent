"""Questions about one Drive file in chat ("tóm tắt file X trên Google Drive", then
"trong file đó, …")."""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.declarations import KNOWLEDGE_RESEARCH_AGENT_NAME
from app.core.config import settings
from app.core.text import inert_markdown
from app.domain.enums import RouteType
from app.domain.errors import AppError
from app.domain.models.routing.route import RouteDecision
from app.services.drive_files.answer import answer_from_file, not_in_file_message
from app.services.drive_files.reader import (
    DriveFileReader,
    DriveFileRef,
    DriveReadError,
    McpDriveReader,
    RestDriveReader,
    pick,
)
from app.services.drive_files.request import drive_file_name, points_back

from ..conversation_memory import CURRENT_MEMORY, DRIVE_FILE_KEY
from ..models import QueryResult, route_info
from .analysis import AnalysisMixin

logger = logging.getLogger("app.services.routing.query.orchestrator")

_CHOICES_SHOWN = 5
NEEDS_CONFIRMATION_MESSAGE = (
    "Google yêu cầu bạn tự xác nhận trước khi đọc file này (thường là file người khác chia sẻ). "
    "Bạn mở file trực tiếp trên Google Drive nhé."
)
READ_FAILED_MESSAGE = "Không đọc được file từ Google Drive. Bạn thử lại sau ít phút nhé."
SHARED_SKIPPED_NOTE = (
    "Lưu ý: các file người khác chia sẻ không được tìm vì Google cần bạn tự xác nhận."
)


class DriveFileMixin(AnalysisMixin):
    """Read one file from the user's Drive and answer from its text; remember it for follow-ups.

    A first turn must name the file and Drive. The file then becomes the conversation's
    open file (see ``conversation_memory``): the next turn that points back at it or names
    it is answered from the same file, read again so no file text is ever stored. A turn
    that would otherwise go to the knowledge base or need clarifying is only assumed to be
    about the file: it is answered from the file when the file holds the answer, and
    otherwise (or when the file cannot be read) it goes on to normal routing. Any turn
    answered from somewhere else closes the file; after that only a turn that points back
    at it or names it reaches the file, again only assumed to be about it. Reads use Workspace MCP when ``GOOGLE_MCP__ENABLED`` is on, else
    the Drive REST API; both use the read-only scope and nothing is written.
    """

    async def _drive_reader(self, session: AsyncSession, user_id: str) -> DriveFileReader:
        if self._drive_for_user is None and settings.google_mcp.enabled:
            from app.api.routes.google_auth import google_oauth_service
            from app.tools.google_mcp import GoogleMcpReadTools

            oauth = self._oauth_service or google_oauth_service

            async def tools_for(tool_name: str) -> Any:
                return await GoogleMcpReadTools.for_user(
                    oauth, session, user_id, tool_name, settings.google_mcp
                )

            return McpDriveReader(tools_for, user_id)
        return RestDriveReader(await self._drive(session, user_id))

    async def _maybe_handle_drive_file(
        self,
        session: AsyncSession,
        user_id: str,
        query: str,
        run_id: str,
        decision: RouteDecision,
    ) -> QueryResult | None:
        """Answer a question about a Drive file; ``None`` for other turns."""
        if decision.route_type is RouteType.REJECT:
            return None
        name = drive_file_name(query)
        opened = None if name else self._open_drive_file(query, decision)
        if name is None and opened is None:
            return None
        open_file, assumed = opened if opened is not None else (None, False)
        route = route_info(decision)
        note: str | None = None
        try:
            reader = await self._drive_reader(session, user_id)
            if open_file is not None:
                file = open_file
            elif name is not None:
                found = await reader.search(name)
                file, same_named = pick(name, found.files)
                if file is None:
                    return QueryResult(
                        run_id=run_id,
                        status="completed",
                        message=_not_found(name, found.files, found.note),
                        route=route,
                    )
                if same_named > 1:
                    note = (
                        f"Có {same_named} file cùng tên “{inert_markdown(file.name)}”; "
                        "mình đọc bản sửa gần nhất."
                    )
                elif found.note:
                    note = SHARED_SKIPPED_NOTE
            else:
                return None
            content = await reader.read(file)
        except DriveReadError as exc:
            logger.warning("drive_file_read_failed reason=%s", exc.reason)
            if assumed:
                return None
            message = NEEDS_CONFIRMATION_MESSAGE if exc.needs_confirmation else READ_FAILED_MESSAGE
            return QueryResult(run_id=run_id, status="completed", message=message, route=route)
        except AppError:
            # Google not connected or unreachable: a turn only assumed to be about the file
            # goes on to its own route; a turn that named the file is told why it failed.
            if assumed:
                logger.info("drive_file_unavailable_routing_on")
                return None
            raise
        data = {DRIVE_FILE_KEY: _ref_data(file)}
        if not content.text.strip():
            if assumed:
                return None
            message = (
                f"File “{inert_markdown(file.name)}” không có nội dung dạng chữ để đọc "
                "(ví dụ ảnh, file nén). Bạn mở file trực tiếp trên Google Drive nhé."
            )
            return QueryResult(
                run_id=run_id, status="completed", message=message, route=route, data=data
            )
        message = await answer_from_file(query, file, content.text)
        if message is None and assumed:
            logger.info("drive_file_lacks_answer_routing_on file_id=%s", file.id)
            return None
        if message is None:
            message = not_in_file_message(file)
        if note:
            message = f"{message}\n\n{note}"
        return QueryResult(
            run_id=run_id, status="completed", message=message, route=route, data=data
        )

    @staticmethod
    def _open_drive_file(query: str, decision: RouteDecision) -> tuple[DriveFileRef, bool] | None:
        """The open Drive file if this turn may be about it, and whether that is only assumed.

        ``None`` when no file is open or the turn is routed elsewhere (calendar, mail, ...).
        """
        memory = CURRENT_MEMORY.get()
        stored = memory.drive_file if memory is not None else None
        if not stored:
            return None
        file = DriveFileRef(
            id=stored["id"],
            name=stored["name"],
            mime_type=stored.get("mime_type", ""),
            link=stored.get("link") or None,
            modified=stored.get("modified", ""),
        )
        is_open = bool(stored.get("open"))
        if points_back(query, file.name):
            return file, not is_open
        if not is_open:
            return None
        knowledge = (
            decision.route_type is RouteType.DIRECT_SPECIALIST
            and decision.target_agent == KNOWLEDGE_RESEARCH_AGENT_NAME
        )
        if knowledge or decision.route_type is RouteType.CLARIFICATION:
            return file, True
        return None


def _ref_data(file: DriveFileRef) -> dict[str, str]:
    return {
        "id": file.id,
        "name": file.name,
        "mime_type": file.mime_type,
        "link": file.link or "",
        "modified": file.modified,
    }


def _not_found(name: str, files: list[DriveFileRef], note: str | None) -> str:
    """Say no file matched, or list the near matches so the user can name one exactly."""
    shown = inert_markdown(name)
    if not files:
        message = f"Không thấy file nào tên có “{shown}” trong Google Drive của bạn."
    else:
        names = "\n".join(f"- {inert_markdown(file.name)}" for file in files[:_CHOICES_SHOWN])
        message = (
            f"Có nhiều file tên gần giống “{shown}”. Bạn nói rõ tên file muốn đọc nhé:\n{names}"
        )
    return f"{message}\n\n{SHARED_SKIPPED_NOTE}" if note else message


__all__ = ["DriveFileMixin"]
