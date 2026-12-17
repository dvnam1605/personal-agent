"""``ingest_corpus.py --prune``: lists on a dry run, archives otherwise, never on an empty walk."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from app.services.ingestion.maintenance.prune import StoredSource
from tests.unit.services.ingestion.test_prune_sources import _Index, _Tx

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "ingestion" / "ingest_corpus.py"


@pytest.fixture
def cli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location("scripts.ingest_corpus_prune", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(spec.name, None)
    monkeypatch.setattr(module, "DATA_ROOT", tmp_path)
    return module


def _index() -> _Index:
    return _Index(
        [
            StoredSource("ldg-kept", "QuyetDinh/kept.md", "kept.pdf"),
            StoredSource("ldg-gone", "QuyetDinh/gone.md", "gone.pdf"),
            StoredSource("ldg-other", "CV/other.md"),
        ]
    )


def _walk(tmp_path: Path) -> list[Path]:
    path = tmp_path / "QuyetDinh" / "kept.md"
    path.parent.mkdir(parents=True)
    path.write_text("# kept", encoding="utf-8")
    return [path]


async def _run(cli: ModuleType, index: _Index, **kwargs: Any) -> None:
    await cli._prune(index, _Tx(), **kwargs)


async def test_dry_run_lists_only(
    cli: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    index = _index()
    files = _walk(tmp_path)
    await _run(cli, index, data_dir=tmp_path / "QuyetDinh", files=files, dry_run=True)
    out = capsys.readouterr().out
    assert "would archive: QuyetDinh/gone.md (gone.pdf)" in out
    assert "other.md" not in out
    assert index.archived == []


async def test_prune_archives_unseen_documents_under_root(
    cli: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    index = _index()
    files = _walk(tmp_path)
    await _run(cli, index, data_dir=tmp_path, files=files, dry_run=False)
    assert sorted(index.archived) == ["ldg-gone", "ldg-other"]
    assert "2 document(s) archived." in capsys.readouterr().out


async def test_empty_walk_or_outside_root_never_prunes(
    cli: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    index = _index()
    await _run(cli, index, data_dir=tmp_path, files=[], dry_run=False)
    outside = tmp_path.parent / "elsewhere.md"
    await _run(cli, index, data_dir=outside, files=[outside], dry_run=False)
    assert index.archived == []
    out = capsys.readouterr().out
    assert "nothing is pruned" in out and "outside" in out
