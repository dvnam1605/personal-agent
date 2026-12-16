"""The longest possible embedding input must fit the configured embedding window."""

from __future__ import annotations

from app.core.config import ChunkingSettings, EmbeddingSettings
from app.services.ingestion.chunking.budget import (
    DOCUMENT_HEADER_ALLOWANCE,
    embedding_input_budget,
)
from app.services.ingestion.chunking.document_header import MAX_HEADER_CHARS
from app.services.ingestion.chunking.tokens import estimate_tokens


def test_default_chunk_budget_fits_the_default_max_length() -> None:
    chunking = ChunkingSettings(document_header=True)
    assert embedding_input_budget(chunking) <= EmbeddingSettings().max_length


def test_header_allowance_covers_a_full_length_header() -> None:
    assert estimate_tokens("Văn bản: " + "x" * MAX_HEADER_CHARS) <= DOCUMENT_HEADER_ALLOWANCE


def test_budget_grows_with_the_child_hard_max_and_the_header() -> None:
    base = ChunkingSettings()
    assert embedding_input_budget(ChunkingSettings(document_header=True)) > (
        embedding_input_budget(base)
    )
    bigger = ChunkingSettings(child_hard_max_tokens=1800, child_target_tokens=1200)
    assert embedding_input_budget(bigger) > EmbeddingSettings().max_length
