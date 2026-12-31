"""Unit tests for conversations by speaker: assignment of words, voice checks and turns.

The native diarization library and the embedding model are replaced by simple fakes.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from app.domain.errors import ValidationError
from app.services.speech import dialogue as dialogue_module
from app.services.speech import job as job_module
from app.services.speech.audio import SAMPLE_RATE, container_format, decode, write_playback
from app.services.speech.dialogue import Dialogue, Turn, build_turns, transcribe_dialogue
from app.services.speech.diarization import DiarizationError, assign_speakers
from app.services.speech.recogniser import Word, timed_words
from app.services.speech.voices import TWO_VOICES, VoicePrints

STEP = 0.01


def words_at(*said: tuple[str, float, float]) -> list[Word]:
    return [Word(*item) for item in said]


def activity(length: float, *spans: tuple[int, float, float], speakers: int = 4) -> np.ndarray:
    """Probabilities where each (speaker, start, end) span is certain."""
    frames = np.full((int(length / STEP), speakers), 0.02, np.float32)
    for speaker, start, end in spans:
        frames[int(start / STEP) : int(end / STEP), speaker] = 0.95
    return frames


@pytest.fixture
def voice_prints(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Build prints whose embedding is the voice "painted" on the audio as a constant level."""
    noise = np.random.default_rng(0)
    voices = np.eye(16, dtype=np.float32)

    class Extractor:
        def __init__(self, _config: Any) -> None: ...

        def create_stream(self) -> Any:
            stream = SimpleNamespace(clip=None, input_finished=lambda: None)
            stream.accept_waveform = lambda _rate, clip: setattr(stream, "clip", clip)
            return stream

        def compute(self, stream: Any) -> np.ndarray:
            return voices[round(float(np.median(stream.clip)))] + noise.normal(0, 0.05, 16)

    monkeypatch.setitem(
        sys.modules,
        "sherpa_onnx",
        SimpleNamespace(
            SpeakerEmbeddingExtractor=Extractor,
            SpeakerEmbeddingExtractorConfig=lambda **_kwargs: None,
        ),
    )

    def build(words: list[Word], voice_of: Any) -> VoicePrints:
        audio = np.zeros(int((words[-1].end + 1) * SAMPLE_RATE), np.float32)
        for word in words:
            audio[int(word.start * SAMPLE_RATE) : int(word.end * SAMPLE_RATE) + 1] = voice_of(word)
        return VoicePrints(Path("voices.onnx"), audio, words, 2)

    return build


def speech(blocks: int, seconds: float = 3.0, pause: float = 1.0) -> list[Word]:
    """``blocks`` stretches of half-second words with a pause between them."""
    words, at = [], 0.0
    for _ in range(blocks):
        for _ in range(int(seconds / 0.5)):
            words.append(Word("lời", at, at + 0.5))
            at += 0.5
        at += pause
    return words


def test_words_are_joined_from_pieces_with_times_of_the_whole_recording() -> None:
    result = SimpleNamespace(
        tokens=["\u2581XIN", "\u2581CH", "ÀO", "\u2581"], timestamps=[0.1, 0.4, 0.5, 0.9]
    )
    heard = timed_words(result, 10.0)
    assert [w.text for w in heard] == ["xin", "chào"]
    assert heard[1].start == pytest.approx(10.4) and heard[1].end == pytest.approx(10.58)


def test_speakers_are_numbered_by_first_word_and_strays_absorbed(voice_prints: Any) -> None:
    words = words_at(
        ("xin", 0.0, 0.4), ("chào", 0.5, 0.9), ("bác", 1.0, 1.4),
        ("vâng", 2.0, 2.2),
        ("tôi", 3.0, 3.4), ("ờm", 3.45, 3.6), ("nghe", 3.7, 4.2),
    )  # fmt: skip
    frames = activity(5, (2, 0, 1.6), (0, 1.8, 2.5), (2, 2.8, 3.42), (3, 3.42, 3.63), (2, 3.63, 5))
    who = assign_speakers(words, frames, STEP, voice_prints(words, lambda _w: 1))
    # "vâng" is an answer of the other person; the stray "ờm" goes to who is talking.
    assert who == [0, 0, 0, 1, 0, 0, 0]
    assert assign_speakers([], frames, STEP, voice_prints(words, lambda _w: 1)) == []


def test_a_speaker_holding_two_voices_is_split(voice_prints: Any) -> None:
    words = speech(10)
    switch = words[len(words) // 2].start

    def voice(word: Word) -> int:
        return 1 if word.start < switch else 5

    frames = activity(words[-1].end + 1, (0, 0, 100))
    who = assign_speakers(words, frames, STEP, voice_prints(words, voice))
    assert who == [0] * (len(words) // 2) + [1] * (len(words) // 2)
    one = assign_speakers(words, frames, STEP, voice_prints(words, lambda _w: 1))
    assert set(one) == {0}


def test_a_given_number_of_speakers_joins_the_closest_voices(voice_prints: Any) -> None:
    words = speech(9)
    third = len(words) // 3
    starts = [words[0].start, words[third].start, words[2 * third].start, words[-1].end + 1]
    frames = activity(starts[-1], *((i, starts[i], starts[i + 1]) for i in range(3)))

    def voice(word: Word) -> int:  # the first and the last part are the same person
        return 5 if starts[1] <= word.start < starts[2] else 1

    who = assign_speakers(words, frames, STEP, voice_prints(words, voice), wanted=2)
    assert who == [0] * third + [1] * third + [0] * third


def test_short_or_similar_speech_is_not_split(voice_prints: Any) -> None:
    words = speech(2)
    split = voice_prints(words, lambda w: 1 if w.start < 3 else 5).two_voices(np.arange(len(words)))
    assert not split.divided and split.apart < TWO_VOICES
    # A given number that cannot be reached comes back with fewer speakers.
    frames = activity(words[-1].end + 1, (0, 0, 100))
    who = assign_speakers(words, frames, STEP, voice_prints(words, lambda _w: 1), wanted=3)
    assert set(who) == {0}


class EchoRestorer:
    """Ends every tenth word as a sentence and keeps the words."""

    def restore_turns(self, turns: list[str]) -> list[list[str]]:
        return [
            [w + "." if i % 10 == 9 else w for i, w in enumerate(turn.split())] for turn in turns
        ]


def test_turns_follow_the_speakers_and_long_speeches_are_cut_at_sentences() -> None:
    words = [Word(f"w{i}", i * 1.0, i + 0.8) for i in range(75)]
    turns = build_turns(words, [0] * 70 + [1] * 5, EchoRestorer())  # type: ignore[arg-type]
    assert [(t.speaker, len(t.text.split())) for t in turns] == [(0, 40), (0, 30), (1, 5)]
    assert turns[0].text.endswith("w39.") and turns[1].start == 40.0
    assert " ".join(t.text for t in turns).replace(".", "").split() == [w.text for w in words]


def test_a_speech_without_sentence_ends_is_still_cut() -> None:
    words = [Word("ờ", i * 1.0, i + 0.8) for i in range(130)]
    plain = SimpleNamespace(restore_turns=lambda turns: [t.split() for t in turns])
    turns = build_turns(words, [0] * 130, plain)  # type: ignore[arg-type]
    assert len(turns) == 3 and all(t.end - t.start < 62 for t in turns)


def test_playback_copy_is_small_and_decodes_again(tmp_path: Path) -> None:
    t = np.arange(3 * SAMPLE_RATE) / SAMPLE_RATE
    audio = (np.sin(2 * np.pi * 220 * t) * 0.4).astype(np.float32)
    target = tmp_path / "copy.m4a"
    write_playback(audio, target)
    assert container_format(target.read_bytes()[:16]) == "mp4"
    assert decode(target, 10).size == pytest.approx(audio.size, abs=4096)
    assert target.stat().st_size < 40_000


@pytest.mark.parametrize(
    ("head", "name"), [(b"#!AMR\n", "amr"), (b"\xff\xf1\x50", "aac"), (b"\xff\xfb\x90", "mp3")]
)
def test_phone_formats_are_recognised(head: bytes, name: str) -> None:
    assert container_format(head) == name


@pytest.fixture
def pipeline(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    """The pipeline with fake models; returns the arguments to call it with."""
    source = tmp_path / "in.m4a"
    write_playback(np.full(2 * SAMPLE_RATE, 0.1, np.float32), source)
    heard = SimpleNamespace(tokens=["\u2581a", "\u2581b"], timestamps=[0.2, 1.0], text="a b")
    monkeypatch.setattr(dialogue_module, "load_recogniser", lambda _folder: object())
    monkeypatch.setattr(dialogue_module, "recognise", lambda _model, _segment: heard)
    monkeypatch.setattr(dialogue_module, "PunctuationRestorer", lambda *_files: EchoRestorer())
    return {
        "source": source,
        "models": tmp_path,
        "playback": None,
        "max_seconds": 60,
        "workers": 1,
        "progress": lambda *_: None,
    }


def test_pipeline_keeps_the_words_when_speakers_cannot_be_told_apart(
    pipeline: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: Any) -> list[int]:
        raise DiarizationError("no library")

    monkeypatch.setattr(dialogue_module, "_separate", broken)
    result = transcribe_dialogue(**pipeline)
    assert not result.separated and [t.text for t in result.turns] == ["a b"]
    # One known speaker needs no separation at all.
    assert transcribe_dialogue(**pipeline, speakers=1).separated


def test_pipeline_separates_and_reports_progress(
    pipeline: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dialogue_module, "_separate", lambda *_args: [0, 1])
    steps: list[int] = []
    pipeline["progress"] = lambda percent, _step: steps.append(percent)
    result = transcribe_dialogue(**pipeline)
    assert [t.speaker for t in result.turns] == [0, 1] and steps == sorted(steps)


def test_pipeline_refuses_a_recording_without_words(
    pipeline: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    silent = SimpleNamespace(tokens=[], timestamps=[], text="")
    monkeypatch.setattr(dialogue_module, "recognise", lambda *_: silent)
    with pytest.raises(ValidationError, match="Không nghe rõ"):
        transcribe_dialogue(**pipeline)


def test_job_writes_the_result_or_says_why_not(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    result = tmp_path / "out.json"
    monkeypatch.setattr(sys, "argv", ["job", "in.wav", str(result), "--speakers", "2"])

    def run(source: Path, *, speakers: int, progress: Any, **_kwargs: Any) -> Dialogue:
        assert (source.name, speakers) == ("in.wav", 2)
        progress(5, "Đang đọc")
        return Dialogue(seconds=1, turns=[Turn(start=0, end=1, speaker=0, text="A.")])

    monkeypatch.setattr(job_module, "transcribe_dialogue", run)
    assert job_module.main() == 0
    assert Dialogue.model_validate_json(result.read_text(encoding="utf-8")).turns[0].text == "A."
    assert json.loads(capsys.readouterr().out) == {"percent": 5, "step": "Đang đọc"}

    def reject(*_args: Any, **_kwargs: Any) -> Dialogue:
        raise ValidationError("Không nghe thấy gì.")

    monkeypatch.setattr(job_module, "transcribe_dialogue", reject)
    assert job_module.main() == job_module.REJECTED
    assert json.loads(capsys.readouterr().out) == {"error": "Không nghe thấy gì."}
