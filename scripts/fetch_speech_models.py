"""Fetch the speech models into ``models/speech`` (about 280 MB, never committed).

Every file is pinned to a revision or release and checked against its SHA-256, so what runs
is exactly what was tested. Files already in place and intact are skipped.

    uv run python scripts/fetch_speech_models.py

Voice messages need Gipformer 1.5 (CC BY-NC 4.0, non-commercial use only) and CunCAPU
(CC BY-SA 4.0). Recordings also need Nemotron-3-Diarization (OpenMDW 1.1), run by
NeMo-Speech.cpp (Linux only), and ERes2NetV2 from 3D-Speaker (Apache 2.0).
"""

from __future__ import annotations

import hashlib
import sys
import tarfile
from pathlib import Path, PurePosixPath

import httpx

from app.core.config import settings
from app.core.settings.paths import resolve_project_path

HUGGING_FACE = "https://huggingface.co"
GIPFORMER = (
    f"{HUGGING_FACE}/g-group-ai-lab/gipformer1.5-68M-rnnt/resolve/"
    "c9afce3d7b1920daf60b32685e7aa3dca2c6fe52"
)
CUNCAPU = f"{HUGGING_FACE}/cun-research/CunCAPU/resolve/d3fec560170e45cfe664f763dff2c54002f9f80b"
NEMOTRON = (
    f"{HUGGING_FACE}/nvidia/Nemotron-3-Diarization/resolve/52a432672732425e4c19765b9fec9b5810e6f4ba"
)
SHERPA_MODELS = "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models"
NEMO_RELEASE = "https://github.com/NVIDIA/NeMo-Speech.cpp/releases/download/v0.4.0"
FILES = {
    "encoder.int8.onnx": (
        f"{GIPFORMER}/encoder.int8.onnx",
        "b528768939c7711a889be81a718ea7f2ee50d0d2d384d53f399e15b44bd9408c",
    ),
    "decoder.int8.onnx": (
        f"{GIPFORMER}/decoder.int8.onnx",
        "e0a156b5454722a524230f9e35d5d928cfcdd3723437b418e5bd5e04f1c3a101",
    ),
    "joiner.int8.onnx": (
        f"{GIPFORMER}/joiner.int8.onnx",
        "12636559d135315f002a1e1b477077d415e888477378db0fd450aee5b21ac551",
    ),
    "tokens.txt": (
        f"{GIPFORMER}/tokens.txt",
        "f536d03c2e95ebd2930cf0abec88e823bd17d3c1933da7ae6a82db3b80605e15",
    ),
    "cun-capu.onnx": (
        f"{CUNCAPU}/cun-capu.onnx",
        "cae5909f7febba8faf24235cceeabe3426d7cbb1465e063fd57a9595a62833b5",
    ),
    "vocab.json": (
        f"{CUNCAPU}/vocab.json",
        "b86c7377dcc268bad8e8ff4fd8e7324ec38787e1c7f98576cecb034d495fc894",
    ),
    "nemotron-diarization.q8_0.gguf": (
        f"{NEMOTRON}/Nemotron-3-Diarization.q8_0.gguf",
        "08456d9e22cd9a323c0364d98375f3746d6e68507ebb705cd46438c534c7a3a1",
    ),
    "eres2netv2.onnx": (
        f"{SHERPA_MODELS}/3dspeaker_speech_eres2netv2_sv_zh-cn_16k-common.onnx",
        "eda0bf86422a9725a3523d5a1d3d75dedf340664e0ba65cfc1c7b2a78b6cf0b5",
    ),
    "nemo-speech.tar.gz": (
        f"{NEMO_RELEASE}/nemo-speech-0.4.0-linux-x86_64-cpu.tar.gz",
        "1cb7836283671914dc3148dba30ddf56a213a02309db26441856643fa4e82739",
    ),
}
ARCHIVE = "nemo-speech.tar.gz"
# The diarization library and what it links to, by the names the loader looks for. Links in
# the archive are written as plain files because Windows drives cannot hold them.
LIBRARIES = (
    "libnemo_speech_asr_c.so.3",
    "libnemo_speech_asr.so",
    "libnemo_speech_speechlm.so",
    "libnemo_speech_text_normalization.so",
    "libllama.so.1",
    "libggml.so.1",
    "libggml-base.so.1",
    "libggml-cpu.so.1",
    "libgomp.so.1",
    "libgcc_s.so.1",
    "libstdc++.so.6",
)


def digest(path: Path) -> str:
    """SHA-256 of a file on disk."""
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def fetch(client: httpx.Client, folder: Path, name: str) -> None:
    """Download one file next to its final name and move it in only when the hash matches."""
    url, expected = FILES[name]
    target = folder / name
    if target.is_file() and digest(target) == expected:
        print(f"ok        {name}")
        return
    partial = target.with_suffix(target.suffix + ".part")
    with client.stream("GET", url) as response:
        response.raise_for_status()
        with partial.open("wb") as handle:
            for chunk in response.iter_bytes():
                handle.write(chunk)
    if digest(partial) != expected:
        partial.unlink()
        sys.exit(f"SHA-256 mismatch: {name}")
    partial.replace(target)
    print(f"fetched   {name}")


def unpack_libraries(archive: Path, folder: Path) -> None:
    """Copy the needed libraries and the licences out of the release archive."""
    folder.mkdir(exist_ok=True)
    with tarfile.open(archive) as release:
        members = {PurePosixPath(m.name).parts[1:]: m for m in release.getmembers()}
        wanted = {("lib", name): name for name in LIBRARIES}
        wanted |= {
            parts: parts[-1]
            for parts, member in members.items()
            if parts[:2] == ("share", "licenses") and len(parts) == 4 and member.isfile()
        }
        for parts, name in wanted.items():
            content = release.extractfile(members[parts])
            if content is None:
                sys.exit(f"missing in the archive: {name}")
            (folder / name).write_bytes(content.read())
    print(f"unpacked  {len(wanted)} files")


def main() -> None:
    """Fetch every model file and unpack the diarization library."""
    folder = resolve_project_path(settings.speech.model_dir)
    folder.mkdir(parents=True, exist_ok=True)
    with httpx.Client(follow_redirects=True, timeout=60.0) as client:
        for name in FILES:
            fetch(client, folder, name)
    unpack_libraries(folder / ARCHIVE, folder / "nemo-speech")


if __name__ == "__main__":
    main()
