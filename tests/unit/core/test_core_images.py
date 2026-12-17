"""Where the document image store lives on disk."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.core.images import images_dir
from app.core.settings.paths import PROJECT_ROOT


def test_default_images_dir_is_anchored_at_the_project_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("DOC_IMAGES_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    assert images_dir() == PROJECT_ROOT / "storage" / "doc_images"


def test_relative_override_is_anchored_and_absolute_kept(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DOC_IMAGES_DIR", "custom/images")
    assert images_dir() == PROJECT_ROOT / "custom" / "images"
    monkeypatch.setenv("DOC_IMAGES_DIR", str(tmp_path))
    assert images_dir() == tmp_path


def test_images_and_descriptions_are_written_whole(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from app.core.images import cache_description, cached_description, save_image

    monkeypatch.setenv("DOC_IMAGES_DIR", str(tmp_path / "images"))
    key = "ab" * 12
    path = save_image(key, b"\x89PNG data", "png")
    assert path.read_bytes() == b"\x89PNG data"
    assert save_image(key, b"other", "png").read_bytes() == b"\x89PNG data"
    cache_description(key, "Sơ đồ tổ chức")
    assert cached_description(key) == "Sơ đồ tổ chức"
    assert sorted(p.name for p in (tmp_path / "images").iterdir()) == [f"{key}.json", f"{key}.png"]


def test_failed_write_leaves_no_partial_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import os

    from app.core.images import save_image

    monkeypatch.setenv("DOC_IMAGES_DIR", str(tmp_path))

    def broken_replace(src: str, dst: str) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", broken_replace)
    with pytest.raises(OSError):
        save_image("cd" * 12, b"data", "png")
    assert list(tmp_path.iterdir()) == []
