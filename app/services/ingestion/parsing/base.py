"""DocumentParser Protocol and the parse_source entry point.

Detect -> parse -> quality gate; documents without enough useful text come back
as typed NEEDS_OCR for the offline OCR path. Adapters are imported lazily so
this module stays free of engine dependencies.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from app.core.config import ParsingSettings
from app.core.config import settings as app_settings
from app.domain.models.ingestion.documents import (
    DetectedDocumentType,
    SourceDocument,
)
from app.domain.models.ingestion.parsed_document import (
    ParsedDocument,
    ParseResult,
    ParseStatus,
)
from app.services.ingestion.parsing.quality import evaluate_parse_quality
from app.services.ingestion.type_detection import detect_document_type

if TYPE_CHECKING:  # pragma: no cover - typing only
    from app.services.ingestion.parsing.docling_parser import DoclingDocumentParser
    from app.services.ingestion.parsing.markdown_parser import MarkdownDocumentParser
    from app.services.ingestion.parsing.pymupdf_parser import PyMuPDFDocumentParser
    from app.services.ingestion.parsing.xlsx_parser import XlsxDocumentParser


class ParserUnavailableError(RuntimeError):
    """Raised when a parser's engine dependency is not installed."""


class DocumentParseError(RuntimeError):
    """Raised when an engine fails to convert one document (becomes a CORRUPT result)."""


@runtime_checkable
class DocumentParser(Protocol):
    """Provider-neutral parsing boundary."""

    async def parse(
        self,
        source: SourceDocument,
        content: bytes,
    ) -> ParsedDocument: ...


def build_parser_for_type(
    document_type: DetectedDocumentType | None,
    *,
    source_type: str,
    content: bytes | None = None,
    settings: ParsingSettings | None = None,
) -> DoclingDocumentParser | MarkdownDocumentParser | PyMuPDFDocumentParser | XlsxDocumentParser:
    """Pick the adapter for a detected type; preparsed_markdown always MD.

    PDFs with a text layer may go to PyMuPDF (see ``ParsingSettings.pdf_engine``);
    that needs ``content`` to inspect the file.
    """
    from app.services.ingestion.parsing.docling_parser import DoclingDocumentParser
    from app.services.ingestion.parsing.markdown_parser import MarkdownDocumentParser

    if document_type is DetectedDocumentType.MARKDOWN or source_type == "preparsed_markdown":
        return MarkdownDocumentParser()
    if document_type is DetectedDocumentType.XLSX:
        from app.services.ingestion.parsing.xlsx_parser import XlsxDocumentParser

        return XlsxDocumentParser()
    if document_type is DetectedDocumentType.PDF and content is not None:
        from app.services.ingestion.parsing.pymupdf_parser import (
            PyMuPDFDocumentParser,
            prefer_pymupdf,
        )

        settings = settings or app_settings.parsing
        if prefer_pymupdf(
            content, engine=settings.pdf_engine, min_pages=settings.pymupdf_min_pages
        ):
            return PyMuPDFDocumentParser()
    return DoclingDocumentParser()


@dataclass(frozen=True)
class ParserChoice:
    """The parser picked for one source, decided once and reused for its identity and its parse.

    Picking a PDF engine reads every page's text layer, so the orchestrator
    decides once per file and hands the choice to ``parse_source``. ``parser`` is
    None for an unsupported input.
    """

    parser: DocumentParser | None
    name: str
    version: str
    document_type: DetectedDocumentType | None


def _identity_of(parser: object) -> tuple[str, str]:
    kind = type(parser).__name__
    if kind == "MarkdownDocumentParser":
        from app.services.ingestion.parsing.markdown_parser import MARKDOWN_PARSER_VERSION

        return "markdown", MARKDOWN_PARSER_VERSION
    if kind == "XlsxDocumentParser":
        from app.services.ingestion.parsing.xlsx_parser import openpyxl_version

        return "openpyxl", openpyxl_version()
    if kind == "PyMuPDFDocumentParser":
        from app.services.ingestion.parsing.pymupdf_parser import pymupdf_version

        return "pymupdf", pymupdf_version()
    from app.services.ingestion.parsing.docling_parser import docling_version

    return "docling", docling_version()


def choose_parser(
    source: SourceDocument, content: bytes, *, settings: ParsingSettings | None = None
) -> ParserChoice:
    """Detect the type and pick the adapter (and PDF engine) for one source."""
    if source.source_type == "preparsed_markdown":
        parser = build_parser_for_type(None, source_type=source.source_type)
        return ParserChoice(parser, *_identity_of(parser), document_type=None)
    detection = detect_document_type(source.filename, source.mime_type, content[:64])
    if detection.document_type is None:
        from app.services.ingestion.parsing.docling_parser import docling_version

        return ParserChoice(None, "docling", docling_version(), document_type=None)
    parser = build_parser_for_type(
        detection.document_type,
        source_type=source.source_type,
        content=content,
        settings=settings or app_settings.parsing,
    )
    return ParserChoice(parser, *_identity_of(parser), document_type=detection.document_type)


def parser_identity(
    source: SourceDocument, content: bytes, *, settings: ParsingSettings | None = None
) -> tuple[str, str]:
    """(parser name, version) that ``parse_source`` will use; part of the fingerprint."""
    choice = choose_parser(source, content, settings=settings)
    return choice.name, choice.version


async def parse_source(
    source: SourceDocument,
    content: bytes,
    *,
    settings: ParsingSettings | None = None,
    choice: ParserChoice | None = None,
) -> ParseResult:
    """Detect -> parse -> quality-gate one source into a typed ParseResult.

    ``choice`` reuses a parser already picked by ``choose_parser`` for the same
    source and content, so the PDF engine is not decided twice.
    """
    settings = settings or app_settings.parsing
    choice = choice or choose_parser(source, content, settings=settings)
    if choice.parser is None:
        return ParseResult(
            status=ParseStatus.UNSUPPORTED,
            source_id=source.source_id,
            failure_reason=f"unsupported input: {source.filename}",
        )

    try:
        parsed = await choice.parser.parse(source, content)
    except DocumentParseError as exc:
        return ParseResult(
            status=ParseStatus.CORRUPT,
            source_id=source.source_id,
            failure_reason=str(exc),
        )
    except Exception as exc:  # noqa: BLE001 - per-file isolation is the contract
        return ParseResult(
            status=ParseStatus.CORRUPT,
            source_id=source.source_id,
            failure_reason=f"{type(exc).__name__}: {exc}",
        )

    report, status, failure_reason = evaluate_parse_quality(
        parsed,
        source_size_bytes=len(content),
        settings=settings,
        ocr_capable_parse=choice.document_type is DetectedDocumentType.PDF,
    )
    if status is ParseStatus.NEEDS_OCR:
        if settings.ocr_fallback_enabled:
            warnings = (
                *report.parse_warnings,
                "ocr_fallback_enabled=true has no effect yet: no inline OCR adapter "
                "exists in the runtime; the engine ships with the offline path",
            )
        else:
            warnings = (*report.parse_warnings, "queued for offline OCR path")
        report = report.model_copy(update={"parse_warnings": warnings})

    return ParseResult(
        status=status,
        source_id=source.source_id,
        document=parsed,
        quality=report,
        failure_reason=failure_reason if status is not ParseStatus.PARSED else None,
    )


__all__ = [
    "DocumentParseError",
    "DocumentParser",
    "ParserChoice",
    "ParserUnavailableError",
    "build_parser_for_type",
    "choose_parser",
    "parser_identity",
    "parse_source",
]
