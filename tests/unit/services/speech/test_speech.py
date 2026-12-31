"""Unit tests for speech-to-text: decoding, cutting, punctuation, the route and Telegram voice.

They run without the real models: the recogniser and the punctuation session are faked.
"""

from __future__ import annotations

import io
import json
import wave
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import numpy as np
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.dependencies import get_current_user_id
from app.api.routes.speech import router as speech_router
from app.core.settings.speech import SpeechSettings
from app.core.settings.telegram import TelegramSettings
from app.domain.errors import AppError, ExternalServiceError, ValidationError
from app.integrations.telegram import TelegramClient
from app.services.speech import SpeechTranscriber, Transcript, get_shared_transcriber
from app.services.speech.audio import SAMPLE_RATE, container_format, decode, split_at_quiet
from app.services.speech.punctuation import PunctuationRestorer, _apply_case
from app.services.telegram import bot as bot_module
from app.services.telegram.bot import NO_VOICE, TelegramBot


def tone(seconds: float, rate: int = SAMPLE_RATE, channels: int = 1) -> bytes:
    """A WAV file holding a 220 Hz tone."""
    t = np.arange(int(seconds * rate)) / rate
    samples = (np.sin(2 * np.pi * 220 * t) * 12_000).astype("<i2")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(np.repeat(samples, channels).tobytes())
    return buffer.getvalue()


@pytest.mark.parametrize(
    ("head", "name"),
    [
        (b"OggS", "ogg"),
        (b"\x1a\x45\xdf\xa3", "matroska"),
        (b"\x00\x00\x00\x20ftypM4A ", "mp4"),
        (b"RIFF\x00\x00\x00\x00WAVE", "wav"),
        (b"fLaC", "flac"),
        (b"ID3\x04", "mp3"),
        (b"\xff\xfb\x90", "mp3"),
        (b"#EXTM3U\nfile:///etc/passwd", None),
        (b"", None),
    ],
)
def test_container_is_named_from_the_first_bytes(head: bytes, name: str | None) -> None:
    assert container_format(head) == name


def test_decode_resamples_to_mono_16k() -> None:
    audio = decode(tone(2.0, rate=48_000, channels=2), max_seconds=10)
    assert audio.dtype == np.float32
    assert audio.size == pytest.approx(2 * SAMPLE_RATE, abs=200)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"#EXTM3U\nhttp://127.0.0.1/", "không được hỗ trợ"),
        (b"OggS" + b"\x00" * 200, "Không đọc được"),
        (tone(3.0), "dài quá"),
        (tone(0.05), "Không nghe thấy"),
    ],
)
def test_decode_rejects_bad_recordings(data: bytes, message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        decode(data, max_seconds=2)


def test_split_loses_nothing_and_cuts_at_the_quiet_point() -> None:
    audio = np.random.default_rng(0).normal(0, 0.1, 45 * SAMPLE_RATE).astype(np.float32)
    audio[12 * SAMPLE_RATE : 13 * SAMPLE_RATE] = 0
    parts = split_at_quiet(audio)
    assert np.array_equal(np.concatenate(parts), audio)
    assert 12 <= parts[0].size / SAMPLE_RATE <= 13
    assert all(p.size <= 20 * SAMPLE_RATE + 320 for p in parts)


@pytest.fixture
def restorer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PunctuationRestorer:
    """A restorer whose model puts "?" after "không", "," after "dạ" and capitalises "nam"."""
    words = {"dạ": 1, "anh": 2, "nam": 3, "khỏe": 4, "không": 5}
    vocabulary = tmp_path / "vocab.json"
    vocabulary.write_text(
        json.dumps({"syll": words, "chars": {"a": 1}, "hash_buckets": 8}), encoding="utf-8"
    )

    class Session:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None: ...

        def run(self, _names: list[str], inputs: dict[str, np.ndarray]) -> list[np.ndarray]:
            ids = inputs["syll_ids"][0]
            marks, cases = np.zeros((1, ids.size, 6)), np.zeros((1, ids.size, 5))
            for i, word in enumerate(ids):
                marks[0, i, {1: 1, 5: 4}.get(int(word), 0)] = 1
                cases[0, i, 1 if word == 3 else 0] = 1
            return [marks, cases]

    monkeypatch.setitem(
        __import__("sys").modules,
        "onnxruntime",
        SimpleNamespace(SessionOptions=SimpleNamespace, InferenceSession=Session),
    )
    return PunctuationRestorer(tmp_path / "model.onnx", vocabulary)


def test_punctuation_adds_marks_and_capitals_only(restorer: PunctuationRestorer) -> None:
    assert restorer.restore("dạ anh nam khỏe không anh xyz") == "Dạ, anh Nam khỏe không? Anh xyz."
    assert restorer.restore("") == ""


def test_case_labels() -> None:
    assert [_apply_case("abc", k) for k in range(5)] == ["abc", "Abc", "ABC", "aBc", "ABc"]


def _transcriber(tmp_path: Path, heard: str = "xin chào", **config: Any) -> SpeechTranscriber:
    """A transcriber with placeholder model files and a recogniser that always hears ``heard``."""
    for name in ("encoder.int8", "decoder.int8", "joiner.int8", "cun-capu"):
        (tmp_path / f"{name}.onnx").touch()
    (tmp_path / "tokens.txt").touch()
    (tmp_path / "vocab.json").touch()
    transcriber = SpeechTranscriber(SpeechSettings(model_dir=str(tmp_path), **config))
    stream = SimpleNamespace(accept_waveform=lambda *_: None, result=SimpleNamespace(text=heard))
    recogniser = SimpleNamespace(create_stream=lambda: stream, decode_stream=lambda _: None)
    transcriber._models = (recogniser, SimpleNamespace(restore=lambda t: t.capitalize() + "."))  # type: ignore[assignment]
    return transcriber


async def test_transcribe_returns_text_and_length(tmp_path: Path) -> None:
    result = await _transcriber(tmp_path).transcribe(tone(1.0))
    assert result == Transcript(text="Xin chào.", seconds=1.0)


async def test_transcribe_refuses_missing_models_large_files_and_no_words(tmp_path: Path) -> None:
    with pytest.raises(AppError) as missing:
        await SpeechTranscriber(SpeechSettings(model_dir=str(tmp_path / "none"))).transcribe(b"")
    assert missing.value.status_code == 503
    with pytest.raises(ValidationError, match="quá lớn"):
        await _transcriber(tmp_path, max_bytes=100_000).transcribe(b"x" * 100_001)
    with pytest.raises(ValidationError, match="Không nghe rõ"):
        await _transcriber(tmp_path, heard="").transcribe(tone(1.0))
    assert not _transcriber(tmp_path, enabled=False).available


@pytest.fixture
async def api(tmp_path: Path) -> AsyncIterator[AsyncClient]:
    app = FastAPI()
    app.include_router(speech_router)
    app.dependency_overrides[get_current_user_id] = lambda: "user_a"
    transcriber = _transcriber(tmp_path, max_bytes=100_000)
    app.dependency_overrides[get_shared_transcriber] = lambda: transcriber
    app.add_exception_handler(
        AppError,
        lambda _request, exc: __import__("fastapi").responses.JSONResponse(
            exc.to_dict(),  # type: ignore[attr-defined]
            status_code=exc.status_code,  # type: ignore[attr-defined]
        ),
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def test_route_transcribes_the_raw_body(api: AsyncClient) -> None:
    assert (await api.get("/speech/status")).json() == {"available": True}
    reply = await api.post("/speech/transcribe", content=tone(1.0))
    assert reply.json() == {"text": "Xin chào.", "seconds": 1.0}
    assert (await api.post("/speech/transcribe", content=b"x" * 100_001)).status_code == 422


async def test_models_load_while_the_user_is_still_talking(
    api: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded: list[bool] = []
    monkeypatch.setattr(SpeechTranscriber, "_load", lambda _self: loaded.append(True))
    assert (await api.post("/speech/warm-up")).status_code == 202
    assert loaded == [True]
    await SpeechTranscriber(SpeechSettings(model_dir=str(tmp_path / "none"))).warm_up()
    assert loaded == [True]  # nothing to load without the model files


class FakeClient:
    """Record replies and serve one recording."""

    def __init__(self, data: bytes | Exception) -> None:
        self.data, self.sent = data, []

    async def send_message(self, _chat_id: int, text: str, _buttons: Any = None) -> None:
        self.sent.append(text)

    async def download(self, _file_id: str, _max_bytes: int) -> bytes:
        if isinstance(self.data, Exception):
            raise self.data
        return self.data


@pytest.fixture
def voice_bot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., tuple[TelegramBot, FakeClient, list[str]]]:
    """Build a bot for a linked chat; asked questions are collected instead of answered."""

    def build(
        data: bytes | Exception, *, linked: bool = True, voice: bool = True
    ) -> tuple[TelegramBot, FakeClient, list[str]]:
        asked: list[str] = []

        async def by_chat(*_args: Any) -> Any:
            return SimpleNamespace(user_id="user_a", conversation_id="c1") if linked else None

        async def handle(_session: Any, _user: str, text: str, **_kwargs: Any) -> Any:
            asked.append(text)
            return SimpleNamespace(message="Trả lời", approval_id=None)

        monkeypatch.setattr(bot_module.TelegramLinkService, "by_chat", by_chat)
        client = FakeClient(data)
        bot = TelegramBot(
            client,
            SimpleNamespace(handle=handle),
            None,  # type: ignore[arg-type]
            transcriber=_transcriber(tmp_path) if voice else None,
        )
        return bot, client, asked

    return build


def _voice(**extra: Any) -> dict[str, Any]:
    return {"chat": {"id": 1, "type": "private"}, "voice": {"file_id": "f"}, **extra}


async def test_voice_message_is_shown_then_asked(voice_bot: Any) -> None:
    bot, client, asked = voice_bot(tone(1.0))
    await bot._on_message(None, _voice())
    assert asked == ["Xin chào."]
    assert client.sent == ["🎙 “Xin chào.”", "Trả lời"]


async def test_forwarded_voice_is_only_written_out(voice_bot: Any) -> None:
    bot, client, asked = voice_bot(tone(1.0))
    await bot._on_message(None, _voice(forward_origin={"type": "user"}))
    assert asked == []
    assert client.sent[0] == "🎙 “Xin chào.”" and "không làm theo" in client.sent[1]


async def test_voice_that_cannot_be_used_is_explained(voice_bot: Any) -> None:
    for data, options, reply in (
        (tone(1.0), {"voice": False}, NO_VOICE),
        (ExternalServiceError("Telegram download failed"), {}, NO_VOICE),
        (b"not audio", {}, "Định dạng âm thanh không được hỗ trợ."),
        (tone(1.0), {"linked": False}, bot_module.NOT_LINKED),
    ):
        bot, client, asked = voice_bot(data, **options)
        await bot._on_message(None, _voice())
        assert (client.sent, asked) == ([reply], [])


async def test_download_stops_at_the_limit_and_never_leaks_the_token() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/getFile"):
            return httpx.Response(200, json={"ok": True, "result": {"file_path": "voice/a.oga"}})
        return httpx.Response(200, content=b"x" * 50)

    http = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    client = TelegramClient(TelegramSettings(bot_token="secret-token"), http)
    assert await client.download("f", 50) == b"x" * 50
    with pytest.raises(ExternalServiceError) as error:
        await client.download("f", 49)
    assert "secret-token" not in str(error.value)
