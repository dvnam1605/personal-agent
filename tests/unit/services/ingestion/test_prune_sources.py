"""Pruning archives only active corpus documents under the walked folder whose file is gone."""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncIterator
from pathlib import Path

from app.services.ingestion.maintenance.prune import (
    StoredSource,
    prune_unseen,
    stale_sources,
    uri_under,
)
from app.services.ingestion.source import build_local_source_document, corpus_uri


class _Index:
    def __init__(self, sources: list[StoredSource]) -> None:
        self.sources = sources
        self.archived: list[str] = []

    async def active_sources(self) -> list[StoredSource]:
        return [s for s in self.sources if s.logical_document_id not in self.archived]

    async def deactivate_logical_document(self, session: object, logical_document_id: str) -> bool:
        self.archived.append(logical_document_id)
        return True


class _Tx:
    @contextlib.asynccontextmanager
    async def transaction(self) -> AsyncIterator[object]:
        yield object()


STORED = [
    StoredSource("ldg-a", "QuyetDinh/a.md"),
    StoredSource("ldg-b", "QuyetDinh/sub/b.md"),
    StoredSource("ldg-c", "QuyetDinhKhac/c.md"),
    StoredSource("ldg-d", "CV/d.pdf"),
    StoredSource("ldg-web", "https://example.org/QuyetDinh/x"),
]


def test_uri_under_matches_folder_boundaries() -> None:
    assert uri_under("QuyetDinh/a.md", "QuyetDinh")
    assert uri_under("QuyetDinh/a.md", "QuyetDinh/a.md")
    assert not uri_under("QuyetDinhKhac/c.md", "QuyetDinh")
    assert uri_under("CV/d.pdf", "")
    assert not uri_under("https://example.org/QuyetDinh/x", "")


def test_only_unseen_sources_under_the_root_are_stale() -> None:
    stale = stale_sources(STORED, prefix="QuyetDinh", seen_uris={"QuyetDinh/a.md"})
    assert [s.logical_document_id for s in stale] == ["ldg-b"]
    everything = stale_sources(STORED, prefix="", seen_uris={"QuyetDinh/a.md"})
    assert [s.uri for s in everything] == [
        "CV/d.pdf",
        "QuyetDinh/sub/b.md",
        "QuyetDinhKhac/c.md",
    ]


async def test_dry_run_lists_without_archiving() -> None:
    index = _Index(list(STORED))
    stale = await prune_unseen(index, _Tx(), prefix="QuyetDinh", seen_uris=set(), apply=False)
    assert [s.uri for s in stale] == ["QuyetDinh/a.md", "QuyetDinh/sub/b.md"]
    assert index.archived == []


async def test_apply_archives_the_stale_sources() -> None:
    index = _Index(list(STORED))
    stale = await prune_unseen(
        index, _Tx(), prefix="QuyetDinh", seen_uris={"QuyetDinh/a.md"}, apply=True
    )
    assert [s.logical_document_id for s in stale] == ["ldg-b"]
    assert index.archived == ["ldg-b"]


def test_corpus_uri_is_relative_with_forward_slashes(tmp_path: Path) -> None:
    root = tmp_path / "data"
    path = root / "QuyetDinh" / "Sub" / "a b.md"
    path.parent.mkdir(parents=True)
    path.write_text("# x", encoding="utf-8")
    assert corpus_uri(path, root) == "QuyetDinh/Sub/a b.md"
    assert corpus_uri(tmp_path / "other.md", root) is None
    assert corpus_uri(root, root) is None


def test_source_carries_uri_and_sidecar_title(tmp_path: Path) -> None:
    root = tmp_path / "data"
    path = root / "QuyetDinh" / "50QD.md"
    path.parent.mkdir(parents=True)
    path.write_text("# Quyết định", encoding="utf-8")
    sidecar = {
        "source_file": "QuyetDinh/50QD_23_04_2026.pdf",
        "source_checksum": "ab" * 32,
        "engine": "paddleocr_vl_1_6",
        "device": "cuda:0",
    }
    path.with_suffix(".ocr.json").write_text(json.dumps(sidecar), encoding="utf-8")
    source = build_local_source_document(path, source_type="preparsed_markdown", corpus_root=root)
    assert source.external_uri == "QuyetDinh/50QD.md"
    assert source.title == "50QD_23_04_2026.pdf"
    assert source.display_title == "50QD_23_04_2026.pdf"

    plain = build_local_source_document(path, corpus_root=None)
    assert plain.external_uri is None
