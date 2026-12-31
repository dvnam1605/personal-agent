"""Decode an uploaded recording and cut it into short segments at its quietest points.

No voice-activity detector is used on purpose: on Vietnamese test audio Silero VAD dropped
real speech, most of all from MP3, while cutting at quiet points loses nothing.
"""

from __future__ import annotations

import io
from itertools import chain
from pathlib import Path

import numpy as np

from app.domain.errors import ValidationError

SAMPLE_RATE = 16_000
FRAME = 320  # 20 ms
FRAMES_PER_SECOND = SAMPLE_RATE // FRAME
MIN_SEGMENT_SECONDS = 5
MAX_SEGMENT_SECONDS = 20
SILENT_PEAK = 1e-3
HEAD_BYTES = 16
PLAYBACK_BITRATE = 48_000

UNREADABLE = "Không đọc được đoạn ghi âm này."


def container_format(data: bytes) -> str | None:
    """Name the container from its first bytes, or None when it is not an accepted one.

    The demuxer is then chosen by us and never by FFmpeg's probing, so an upload cannot
    pose as a playlist and make the server open other files or addresses.
    """
    if data[:4] == b"OggS":
        return "ogg"
    if data[:4] == b"\x1a\x45\xdf\xa3":
        return "matroska"
    if data[4:8] == b"ftyp":
        return "mp4"
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "wav"
    if data[:4] == b"fLaC":
        return "flac"
    if data[:5] == b"#!AMR":
        return "amr"
    if len(data) > 1 and data[0] == 0xFF and data[1] & 0xF6 == 0xF0:
        return "aac"
    if data[:3] == b"ID3" or (len(data) > 1 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0):
        return "mp3"
    return None


def decode(source: bytes | Path, max_seconds: int) -> np.ndarray:
    """Decode to mono 16 kHz float samples; reject other formats, silence and long files."""
    import av
    from av.error import FFmpegError

    if isinstance(source, Path):
        with source.open("rb") as handle:
            name = container_format(handle.read(HEAD_BYTES))
        opened: str | io.BytesIO = str(source)
    else:
        name, opened = container_format(source), io.BytesIO(source)
    if name is None:
        raise ValidationError("Định dạng âm thanh không được hỗ trợ.")
    limit, total, parts = max_seconds * SAMPLE_RATE, 0, []
    try:
        with av.open(opened, mode="r", format=name) as container:
            if not container.streams.audio:
                raise ValidationError("Tệp không có âm thanh.")
            resampler = av.AudioResampler(format="flt", layout="mono", rate=SAMPLE_RATE)
            # The closing None flushes the samples still held by the resampler.
            for frame in chain(container.decode(audio=0), [None]):
                for piece in resampler.resample(frame):
                    samples = piece.to_ndarray().reshape(-1)
                    total += samples.size
                    if total > limit:
                        raise ValidationError(f"Đoạn ghi âm dài quá {_length(max_seconds)}.")
                    parts.append(samples)
    except FFmpegError as exc:
        raise ValidationError(UNREADABLE) from exc
    audio = np.concatenate(parts).astype(np.float32) if parts else np.zeros(0, np.float32)
    if audio.size < SAMPLE_RATE // 5 or float(np.abs(audio).max()) < SILENT_PEAK:
        raise ValidationError("Không nghe thấy gì trong đoạn ghi âm.")
    return audio


def _length(seconds: int) -> str:
    return f"{seconds // 60} phút" if seconds >= 600 and seconds % 60 == 0 else f"{seconds} giây"


def segment_bounds(audio: np.ndarray) -> list[tuple[int, int]]:
    """Sample ranges of 5 to 20 seconds covering ``audio``, cut at the quietest 300 ms in range."""
    count = audio.size // FRAME
    energy = (audio[: count * FRAME].reshape(-1, FRAME) ** 2).mean(axis=1)
    smooth = np.convolve(energy, np.ones(15) / 15, "same")
    low, high = MIN_SEGMENT_SECONDS * FRAMES_PER_SECOND, MAX_SEGMENT_SECONDS * FRAMES_PER_SECOND
    cuts, start = [0], 0
    while count - start > high:
        start += low + int(np.argmin(smooth[start + low : start + high]))
        cuts.append(start * FRAME)
    return list(zip(cuts, [*cuts[1:], audio.size], strict=True))


def split_at_quiet(audio: np.ndarray) -> list[np.ndarray]:
    """The segments of ``segment_bounds`` as arrays."""
    return [audio[a:b] for a, b in segment_bounds(audio)]


def write_playback(audio: np.ndarray, target: Path) -> None:
    """Write a compact AAC copy that every browser can play and seek in.

    What a browser records live has no duration or index, and an uploaded WAV can be huge.
    """
    import av

    with av.open(str(target), mode="w", format="mp4", options={"movflags": "faststart"}) as out:
        stream = out.add_stream("aac", rate=SAMPLE_RATE)
        stream.bit_rate = PLAYBACK_BITRATE
        stream.layout = "mono"
        for start in range(0, audio.size, SAMPLE_RATE):
            piece = np.ascontiguousarray(audio[start : start + SAMPLE_RATE])[None]
            frame = av.AudioFrame.from_ndarray(piece, format="fltp", layout="mono")
            frame.sample_rate, frame.pts = SAMPLE_RATE, start
            out.mux(stream.encode(frame))
        out.mux(stream.encode(None))
