"""Finding a Drive file by name and reading its text through MCP or REST."""

from __future__ import annotations

import io
import zipfile
from typing import Any

import pymupdf

from app.domain.models import ToolContext, ToolExecutionMetadata, ToolInput, ToolResult
from app.domain.models.google.drive import DriveDownloadResult, DriveFile, DriveFilePage
from app.services.drive_files import reader as reader_module
from app.services.drive_files.reader import (
    DriveFileRef,
    DriveReadError,
    McpDriveReader,
    RestDriveReader,
    extract_text,
    name_query,
    pick,
)

GOOGLE_DOC = "application/vnd.google-apps.document"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _ref(file_id: str, name: str, modified: str = "") -> DriveFileRef:
    return DriveFileRef(id=file_id, name=name, modified=modified)


def test_name_query_escapes_quotes() -> None:
    assert name_query("Bob's plan") == "name contains 'Bob\\'s plan'"


def test_pick_prefers_the_newest_file_with_the_same_name() -> None:
    files = [
        _ref("old", "CV.pdf", "2026-01-01T00:00:00Z"),
        _ref("new", "CV.pdf", "2026-06-01T00:00:00Z"),
        _ref("other", "CV cũ.pdf", "2026-12-01T00:00:00Z"),
    ]
    assert pick("cv", files) == (files[1], 2)
    assert pick("CV cũ", files) == (files[2], 1)


def test_pick_takes_a_single_match_and_gives_up_on_several() -> None:
    only = [_ref("a", "Kế hoạch 2027 - bản nháp")]
    assert pick("Kế hoạch 2027", only) == (only[0], 1)
    several = [*only, _ref("b", "Kế hoạch 2027 - bản cuối")]
    assert pick("Kế hoạch 2027", several) == (None, 0)
    assert pick("x", []) == (None, 0)


class FakeMcpTools:
    def __init__(self, outputs: dict[str, ToolResult]) -> None:
        self.outputs = outputs
        self.calls: list[ToolInput] = []

    async def execute(self, tool_input: ToolInput, context: ToolContext) -> ToolResult:
        self.calls.append(tool_input)
        return self.outputs[tool_input.tool_name]


def _result(name: str, output: Any = None, error: str | None = None) -> ToolResult:
    return ToolResult(
        tool_name=name,
        success=error is None,
        output=output,
        error=error,
        metadata=ToolExecutionMetadata(tool_name=name, latency_ms=1.0),
    )


async def test_mcp_reader_searches_and_reads_through_the_mcp_tools() -> None:
    tools = FakeMcpTools(
        {
            "drive.search_files": _result(
                "drive.search_files",
                {
                    "files": [
                        {
                            "id": "f1",
                            "title": "CV.pdf",
                            "mimeType": "application/pdf",
                            "viewUrl": "https://drive.google.com/file/d/f1/view",
                            "modifiedTime": "2026-12-01T00:00:00Z",
                        },
                        {"id": "", "title": "no id"},
                    ],
                    "note": "shared files left out",
                },
            ),
            "drive.download_file": _result("drive.download_file", {"fileContent": "CPA 3.15"}),
        }
    )
    asked: list[str] = []

    async def tools_for(tool_name: str) -> FakeMcpTools:
        asked.append(tool_name)
        return tools

    reader = McpDriveReader(tools_for, "user_a")
    found = await reader.search("CV")
    assert [file.id for file in found.files] == ["f1"]
    assert found.files[0].link == "https://drive.google.com/file/d/f1/view"
    assert found.note == "shared files left out"
    assert tools.calls[0].arguments == {"query": "name contains 'CV'", "page_size": 10}
    content = await reader.read(found.files[0])
    assert content.text == "CPA 3.15"
    assert asked == ["drive.search_files", "drive.download_file"]


async def test_mcp_reader_reports_a_refused_read() -> None:
    tools = FakeMcpTools(
        {
            "drive.download_file": _result(
                "drive.download_file", error="Google asks the user to confirm this read"
            )
        }
    )

    async def tools_for(_tool_name: str) -> FakeMcpTools:
        return tools

    reader = McpDriveReader(tools_for, "user_a")
    try:
        await reader.read(_ref("f1", "x"))
    except DriveReadError as exc:
        assert exc.needs_confirmation
    else:
        raise AssertionError("expected DriveReadError")
    assert not DriveReadError("quota exceeded").needs_confirmation


class FakeRestDrive:
    def __init__(self, files: list[DriveFile], download: DriveDownloadResult) -> None:
        self.files = files
        self.download = download
        self.exports: list[str | None] = []

    async def search_files(self, query: str, page_size: int = 20) -> DriveFilePage:
        return DriveFilePage(items=self.files)

    async def download_file(
        self, file_id: str, export_mime_type: str | None = None
    ) -> DriveDownloadResult:
        self.exports.append(export_mime_type)
        return self.download


def _download(mime: str, *, text: str | None = None, content: bytes = b"") -> DriveDownloadResult:
    return DriveDownloadResult(
        file_id="f1",
        name="f",
        mime_type=mime,
        original_mime_type=mime,
        size_bytes=len(content),
        content_bytes=content,
        text_content=text,
    )


async def test_rest_reader_exports_google_documents_as_text() -> None:
    drive = FakeRestDrive(
        [DriveFile(id="f1", name="Ghi chú", mime_type=GOOGLE_DOC, web_view_link="https://x/f1")],
        _download("text/plain", text="Nội dung ghi chú"),
    )
    reader = RestDriveReader(drive)
    found = await reader.search("Ghi chú")
    assert found.files[0] == DriveFileRef(
        id="f1", name="Ghi chú", mime_type=GOOGLE_DOC, link="https://x/f1", modified=""
    )
    assert (await reader.read(found.files[0])).text == "Nội dung ghi chú"
    assert drive.exports == ["text/plain"]


async def test_rest_reader_extracts_pdf_text_and_reports_files_without_text() -> None:
    document = pymupdf.open()
    document.new_page().insert_text((72, 72), "CPA 3.15")
    pdf = document.tobytes()
    drive = FakeRestDrive([], _download("application/pdf", content=pdf))
    reader = RestDriveReader(drive)
    assert "CPA 3.15" in (await reader.read(_ref("f1", "cv.pdf"))).text
    drive.download = _download("application/zip", content=b"PK")
    empty = await reader.read(_ref("f1", "a.zip"))
    assert empty.text == "" and empty.note
    form = DriveFileRef(id="f2", name="Form", mime_type="application/vnd.google-apps.form")
    assert (await reader.read(form)).text == ""


def test_extract_text_reads_docx_and_ignores_broken_or_oversized_files(
    monkeypatch: Any,
) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "word/document.xml",
            "<w:document><w:body><w:p><w:r><w:t>Dòng 1</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>A &amp; B</w:t><w:tab/><w:t>C</w:t></w:r></w:p></w:body></w:document>",
        )
    assert extract_text(DOCX, buffer.getvalue()) == "Dòng 1\nA & B C"
    assert extract_text(DOCX, b"not a zip") == ""
    assert extract_text("application/pdf", b"") == ""
    monkeypatch.setattr(reader_module, "MAX_DOWNLOAD_BYTES", 1)
    assert extract_text(DOCX, buffer.getvalue()) == ""
