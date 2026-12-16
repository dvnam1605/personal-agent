"""Fingerprint inputs, parser choice, re-ingest after pruning and stage durations."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.core.config import ChunkingSettings, get_settings
from app.domain.models.ingestion import IngestionStatus
from app.services.ingestion import orchestrator as orchestrator_module
from app.services.ingestion.embedding import EmbeddingContract, LocalEmbeddingService
from app.services.ingestion.fingerprint import compute_fingerprint
from app.services.ingestion.orchestrator import IngestionOrchestrator
from app.services.ingestion.parsing import base as parsing_base
from tests.unit.services.ingestion.test_ingestion_orchestrator import (
    MD_FIXTURE,
    FakeBackend,
    InMemoryRepository,
    NullTx,
    make_source,
)


class _Profile:
    doc_category = type("Category", (), {"value": "administrative"})()
    entities: list[dict[str, Any]] = []


class _Profiler:
    use_llm = False

    async def aprofile(self, tree: Any, *, overrides: dict[str, Any]) -> _Profile:
        await asyncio.sleep(0.01)
        return _Profile()


class _ProfileStore:
    async def overrides_for(self, logical_id: str) -> dict[str, Any]:
        return {}

    async def save(self, session: object, **kwargs: Any) -> None:
        return None


class _RelationExtractor:
    use_llm = False

    async def aextract(self, text: str, **kwargs: Any) -> list[Any]:
        await asyncio.sleep(0.01)
        return []


class _RelationStore:
    async def replace(self, session: object, **kwargs: Any) -> None:
        return None


def _orchestrator(**kwargs: Any) -> tuple[IngestionOrchestrator, InMemoryRepository]:
    repository = InMemoryRepository()
    embedding = LocalEmbeddingService(FakeBackend(), contract=EmbeddingContract("fake", 8))
    orchestrator = IngestionOrchestrator(
        repository=repository, transaction=NullTx(), embedding=embedding, **kwargs
    )
    return orchestrator, repository


def _fingerprint(orchestrator: IngestionOrchestrator) -> str:
    return compute_fingerprint(orchestrator._fingerprint_inputs(make_source())).fingerprint


def test_enrichment_header_and_max_length_reach_the_fingerprint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plain, _ = _orchestrator()
    base = _fingerprint(plain)
    with_formulas, _ = _orchestrator(formula_rebuilder=object())
    assert _fingerprint(with_formulas) != base
    with_header, _ = _orchestrator(chunking_settings=ChunkingSettings(document_header=True))
    assert _fingerprint(with_header) != base
    profiled, _ = _orchestrator(profiler=_Profiler(), profile_store=_ProfileStore())
    assert _fingerprint(profiled) != base

    embedding = get_settings().embedding
    monkeypatch.setattr(embedding, "max_length", embedding.max_length * 2)
    assert _fingerprint(plain) != base


async def test_pruned_document_is_ingested_again_when_its_file_returns() -> None:
    orchestrator, repository = _orchestrator()
    content = MD_FIXTURE.read_bytes()
    first = await orchestrator.ingest_source(make_source(), content)
    assert first.status is IngestionStatus.COMPLETED
    assert (await orchestrator.ingest_source(make_source(), content)).status is (
        IngestionStatus.SKIPPED
    )

    assert await orchestrator.deactivate_source("md-src-1") is True
    again = await orchestrator.ingest_source(make_source(), content)
    assert again.status is IngestionStatus.COMPLETED
    assert again.document_version == 2
    assert again.document_id is not None and repository.documents[again.document_id].is_active


async def test_parser_is_chosen_once_per_file(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    original = parsing_base.choose_parser

    def counting(*args: Any, **kwargs: Any) -> parsing_base.ParserChoice:
        calls.append("choose")
        return original(*args, **kwargs)

    monkeypatch.setattr(parsing_base, "choose_parser", counting)
    monkeypatch.setattr(orchestrator_module, "choose_parser", counting)
    orchestrator, _ = _orchestrator()
    obs = await orchestrator.ingest_source(make_source(), MD_FIXTURE.read_bytes())
    assert obs.status is IngestionStatus.COMPLETED
    assert calls == ["choose"]


async def test_profile_and_relation_durations_are_kept() -> None:
    orchestrator, _ = _orchestrator(
        profiler=_Profiler(),
        profile_store=_ProfileStore(),
        relation_extractor=_RelationExtractor(),
        relation_store=_RelationStore(),
    )
    obs = await orchestrator.ingest_source(make_source(), MD_FIXTURE.read_bytes())
    assert obs.status is IngestionStatus.COMPLETED
    assert obs.profile_duration_seconds >= 0.01
    assert obs.relations_duration_seconds >= 0.01
    assert obs.total_duration_seconds >= (
        obs.profile_duration_seconds + obs.relations_duration_seconds
    )
