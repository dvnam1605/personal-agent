"""Provider-neutral document ingestion domain contracts.

These models define the stable boundary between source discovery, parsing
, chunking, and orchestration. Nothing here knows about
Docling, OCR engines, or storage providers.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

SourceType = Literal["drive", "upload", "local_fixture", "preparsed_markdown"]


class DetectedDocumentType(StrEnum):
    """Document types the V1 pipeline understands."""

    PDF = "pdf"
    DOCX = "docx"
    MARKDOWN = "markdown"
    XLSX = "xlsx"


class DetectionStatus(StrEnum):
    """Typed detection outcome; never raises for unsupported input."""

    SUPPORTED = "SUPPORTED"
    UNSUPPORTED = "UNSUPPORTED"


class IngestDecision(StrEnum):
    """Idempotency state machine outcomes.

    RETRY_AFTER_FAILURE implements the FAILED transition: a previously failed
    candidate is re-ingested while the previous valid ACTIVE version is kept
    searchable until the new candidate succeeds.
    """

    NEW = "NEW"
    UNCHANGED = "UNCHANGED"
    MODIFIED = "MODIFIED"
    DELETED = "DELETED"
    RETRY_AFTER_FAILURE = "RETRY_AFTER_FAILURE"


class SourceDocument(BaseModel):
    """Source-neutral description of one ingestible file.

    ``external_uri`` locates the file in its origin (for the local corpus, its
    path under the corpus root); ``title`` is the human name shown for it when it
    differs from ``filename`` (an OCR'd Markdown file shows its original PDF).
    """

    model_config = ConfigDict(frozen=True)

    source_id: str = Field(min_length=1)
    source_type: SourceType
    filename: str = Field(min_length=1, max_length=512)
    mime_type: str | None = None
    modified_at: datetime | None = None
    size_bytes: int | None = Field(default=None, ge=0)
    checksum: str | None = None
    external_uri: str | None = None
    title: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @property
    def display_title(self) -> str:
        """The title when there is one, else the file name."""
        return self.title or self.filename

    @field_validator("filename")
    @classmethod
    def filename_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("filename must not be blank")
        return value


def _default_parent_target() -> int:
    from app.core.config import get_settings

    return get_settings().chunking.parent_target_tokens


def _default_child_target() -> int:
    from app.core.config import get_settings

    return get_settings().chunking.child_target_tokens


def _default_parent_hard_max() -> int:
    from app.core.config import get_settings

    return get_settings().chunking.parent_hard_max_tokens


def _default_child_hard_max() -> int:
    from app.core.config import get_settings

    return get_settings().chunking.child_hard_max_tokens


class FingerprintInputs(BaseModel):
    """Every input that influences parsed/chunked/embedded identity.

    ``modified_at`` and ``size_bytes`` are carried for provenance only; the
    fingerprint ignores them because the checksum already covers the bytes.
    """

    model_config = ConfigDict(frozen=True)

    source_id: str
    checksum: str | None = None
    modified_at: datetime | None = None
    size_bytes: int | None = None
    parser_version: str = "unknown"
    parent_chunker_version: str = "unknown"
    child_chunker_version: str = "unknown"
    embedding_model: str = "unknown"
    embedding_dimensions: int = 1024
    parent_target_tokens: int = Field(default_factory=_default_parent_target)
    child_target_tokens: int = Field(default_factory=_default_child_target)
    parent_hard_max_tokens: int = Field(default_factory=_default_parent_hard_max)
    child_hard_max_tokens: int = Field(default_factory=_default_child_hard_max)
    ocr_source_checksum: str | None = None
    ocr_engine: str | None = None
    ocr_engine_version: str | None = None
    ocr_device: str | None = None
    document_header: bool = False
    llm_enrichment: bool = False
    profile_extractor_version: str | None = None
    relations_extractor_version: str | None = None
    embedding_revision: str | None = None
    embedding_max_length: int | None = None


class DocumentFingerprint(BaseModel):
    """Stable identity of a source at a point in time."""

    model_config = ConfigDict(frozen=True)

    fingerprint: str = Field(min_length=64, max_length=64)
    inputs: FingerprintInputs


class TypeDetectionResult(BaseModel):
    """Outcome of MIME + extension + content sniffing."""

    model_config = ConfigDict(frozen=True)

    status: DetectionStatus
    document_type: DetectedDocumentType | None = None
    warnings: list[str] = Field(default_factory=list)


class StoredSourceState(BaseModel):
    """What the persistence layer remembers about a previously seen source."""

    model_config = ConfigDict(frozen=True)

    source_id: str
    fingerprint: str
    status: Literal["active", "failed"] = "active"
    deleted: bool = False
