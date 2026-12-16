"""Find a Drive file by name and read its text, through Workspace MCP or the REST API.

Both readers expose the same two calls, ``search(name)`` and ``read(file)``, over the
read-only Drive scope. The MCP reader goes through ``GoogleMcpReadTools``, so a search that
Google wants the user to confirm (files shared by others) is narrowed to the user's own
files and no confirmation is ever answered on their behalf; Google turns PDF, Office and
Google formats into text itself. The REST reader exports Google formats to text and
extracts PDF (PyMuPDF) and DOCX text locally.

``pick`` chooses among the matches: a file whose name equals the request wins (the most
recently modified one when several share it), a single match is taken, and otherwise the
caller asks the user which file they meant.
"""

from __future__ import annotations

import html
import io
import logging
import re
import zipfile
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from app.domain.models import ToolContext, ToolInput

from .request import same_name

logger = logging.getLogger(__name__)

MAX_DOCUMENT_CHARS = 60_000
MAX_DOWNLOAD_BYTES = 25 * 1024 * 1024
SEARCH_PAGE_SIZE = 10
_GOOGLE_EXPORTS = {
    "application/vnd.google-apps.document": "text/plain",
    "application/vnd.google-apps.presentation": "text/plain",
    "application/vnd.google-apps.spreadsheet": "text/csv",
}
_PDF = "application/pdf"
_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_PARAGRAPH_END = re.compile(r"</w:p>|<w:br/>")
_TAB = re.compile(r"<w:tab/>")
_XML_TAG = re.compile(r"<[^>]+>")


class DriveReadError(Exception):
    """Drive refused a search or read; ``needs_confirmation`` when Google wants the user's OK."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
        self.needs_confirmation = "confirm" in reason.casefold()


@dataclass(frozen=True)
class DriveFileRef:
    """One Drive file as the chat needs it: id, name, type, link and last change."""

    id: str
    name: str
    mime_type: str = ""
    link: str | None = None
    modified: str = ""


@dataclass(frozen=True)
class DriveText:
    """The text read from a file (empty when it has none) and any note about the read."""

    text: str
    note: str | None = None


@dataclass(frozen=True)
class DriveMatches:
    """The files a name search found, and a note when shared files were left out."""

    files: list[DriveFileRef]
    note: str | None = None


class DriveFileReader(Protocol):
    """Find files by name and read one file's text."""

    async def search(self, name: str) -> DriveMatches: ...

    async def read(self, file: DriveFileRef) -> DriveText: ...


def name_query(name: str) -> str:
    """A Drive query for files whose name contains ``name`` (quotes escaped).

    Both search paths add ``trashed = false`` themselves.
    """
    escaped = name.replace("\\", "\\\\").replace("'", "\\'")
    return f"name contains '{escaped}'"


def pick(name: str, files: list[DriveFileRef]) -> tuple[DriveFileRef | None, int]:
    """The file meant by ``name`` and how many files share its name; ``None`` if unclear."""
    exact = [file for file in files if same_name(file.name, name)]
    if exact:
        newest = max(exact, key=lambda file: file.modified)
        return newest, len(exact)
    if len(files) == 1:
        return files[0], 1
    return None, 0


class McpDriveReader:
    """Read Drive through Google's Workspace MCP server (``GoogleMcpReadTools``)."""

    def __init__(self, tools_for: Any, user_id: str) -> None:
        """``tools_for(tool_name)`` returns the MCP tools holding a token for that tool."""
        self._tools_for = tools_for
        self._context = ToolContext(run_id="drive-file-chat", user_id=user_id)

    async def _run(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        tools = await self._tools_for(tool_name)
        result = await tools.execute(
            ToolInput(tool_name=tool_name, arguments=arguments), self._context
        )
        if not result.success:
            raise DriveReadError(result.error or f"Google Drive {tool_name} failed.")
        return result.output if isinstance(result.output, dict) else {}

    async def search(self, name: str) -> DriveMatches:
        output = await self._run(
            "drive.search_files", {"query": name_query(name), "page_size": SEARCH_PAGE_SIZE}
        )
        files = [
            DriveFileRef(
                id=str(item.get("id") or ""),
                name=str(item.get("title") or ""),
                mime_type=str(item.get("mimeType") or ""),
                link=item.get("viewUrl") or None,
                modified=str(item.get("modifiedTime") or ""),
            )
            for item in output.get("files") or []
            if isinstance(item, dict) and item.get("id") and item.get("title")
        ]
        note = output.get("note")
        return DriveMatches(files=files, note=str(note) if note else None)

    async def read(self, file: DriveFileRef) -> DriveText:
        output = await self._run("drive.download_file", {"file_id": file.id})
        text = str(output.get("fileContent") or "")
        note = output.get("note")
        return DriveText(text=text[:MAX_DOCUMENT_CHARS], note=str(note) if note else None)


class RestDriveReader:
    """Read Drive through the REST API (``DriveService``), extracting text locally."""

    def __init__(self, drive: Any) -> None:
        self._drive = drive

    async def search(self, name: str) -> DriveMatches:
        page = await self._drive.search_files(name_query(name), page_size=SEARCH_PAGE_SIZE)
        files = [
            DriveFileRef(
                id=item.id,
                name=item.name,
                mime_type=getattr(item, "mime_type", "") or "",
                link=getattr(item, "web_view_link", None),
                modified=_iso(getattr(item, "modified_at", None)),
            )
            for item in list(getattr(page, "items", None) or [])
        ]
        return DriveMatches(files=files)

    async def read(self, file: DriveFileRef) -> DriveText:
        if (getattr(file, "mime_type", "") or "").startswith("application/vnd.google-apps.") and (
            file.mime_type not in _GOOGLE_EXPORTS
        ):
            return DriveText(text="", note="Google cannot export this kind of file as text.")
        result = await self._drive.download_file(
            file.id, export_mime_type=_GOOGLE_EXPORTS.get(file.mime_type)
        )
        text = getattr(result, "text_content", None) or ""
        if not text:
            text = extract_text(
                getattr(result, "mime_type", file.mime_type),
                getattr(result, "content_bytes", b"") or b"",
            )
        if not text:
            return DriveText(text="", note="No text could be read from this file.")
        return DriveText(text=text[:MAX_DOCUMENT_CHARS])


def extract_text(mime_type: str, content: bytes) -> str:
    """Text of a PDF or DOCX file; empty for other types, oversized or unreadable files."""
    if not content or len(content) > MAX_DOWNLOAD_BYTES:
        return ""
    try:
        if mime_type == _PDF:
            import pymupdf

            with pymupdf.open(stream=content, filetype="pdf") as document:
                return "\n".join(str(page.get_text()) for page in document).strip()
        if mime_type == _DOCX:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                xml = archive.read("word/document.xml").decode("utf-8", errors="replace")
            text = _XML_TAG.sub("", _PARAGRAPH_END.sub("\n", _TAB.sub(" ", xml)))
            return html.unescape(text).strip()
    except Exception:  # noqa: BLE001 - a malformed file means "no text", not a failed turn
        logger.warning("drive_file_text_extraction_failed mime=%s", mime_type, exc_info=True)
    return ""


def _iso(value: datetime | None) -> str:
    return value.isoformat() if value is not None else ""


__all__ = [
    "MAX_DOCUMENT_CHARS",
    "DriveFileReader",
    "DriveFileRef",
    "DriveReadError",
    "DriveMatches",
    "DriveText",
    "McpDriveReader",
    "RestDriveReader",
    "extract_text",
    "name_query",
    "pick",
]
