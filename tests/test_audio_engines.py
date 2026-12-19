"""The engine seam: swap a speech engine without touching the turn loop."""

from __future__ import annotations

from dataclasses import replace

import pytest

from mind.audio import engines


class _FakeTTS:
    name = "fake"

    def __init__(self) -> None:
        self.spoken: list[tuple[str, int, float]] = []

    def synthesize(self, text: str, *, language: str | None = None, speaker: int = 0, speed: float = 1.0):
        self.spoken.append((text, speaker, speed))
        return type("Spoken", (), {"samples": [0.0], "sample_rate": 16000, "duration_s": 0.0})()

    def warmup(self) -> None:
        pass


class _FakeASR:
    name = "fake"

    def start(self) -> None: ...
    def accept(self, samples: list[float]) -> None: ...
    def partial(self) -> str:
        return ""
    def is_endpoint(self) -> bool:
        return False
    def finish(self):
        from mind.audio.asr import Transcript

        return Transcript("", True)
    def reset(self) -> None: ...


def test_registering_an_engine_makes_it_selectable(cfg):
    marker = _FakeTTS()
    engines.register_tts("fake", lambda _cfg: marker)
    chosen = replace(cfg, audio=replace(cfg.audio, tts_engine="fake"))
    assert engines.create_tts(chosen) is marker


def test_unknown_engine_names_are_rejected_clearly(cfg):
    broken = replace(cfg, audio=replace(cfg.audio, tts_engine="does-not-exist"))
    with pytest.raises(ValueError) as exc:
        engines.create_tts(broken)
    assert "does-not-exist" in str(exc.value)
    assert "kokoro" in str(exc.value), "the error should list what is available"


def test_both_default_engines_are_registered():
    assert "kokoro" in engines.TTS_FACTORIES
    assert "sherpa" in engines.ASR_FACTORIES


def test_the_offline_engine_is_registered():
    assert "qwen3" in engines.ASR_FACTORIES


def test_the_offline_engine_names_the_file_it_cannot_find(tmp_path):
    from mind.audio.asr import ModelMissing
    from mind.audio.asr_qwen3 import Qwen3ASR

    with pytest.raises(ModelMissing) as exc:
        Qwen3ASR(tmp_path)
    assert "conv_frontend" in str(exc.value)


def test_the_offline_engine_rejects_another_sample_rate(tmp_path):
    from mind.audio.asr_qwen3 import Qwen3ASR

    with pytest.raises(ValueError) as exc:
        Qwen3ASR(tmp_path, sample_rate=48000)
    assert "16000" in str(exc.value)


def test_the_offline_engine_caps_one_utterance_and_says_so(tmp_path, monkeypatch, capsys):
    import sherpa_onnx

    from mind.audio.asr_qwen3 import Qwen3ASR

    for name in ("conv_frontend.onnx", "encoder.int8.onnx", "decoder.int8.onnx"):
        (tmp_path / name).write_bytes(b"")
    (tmp_path / "tokenizer").mkdir()
    for name in ("vocab.json", "merges.txt"):
        (tmp_path / "tokenizer" / name).write_bytes(b"")

    class _FakeStream:
        def __init__(self) -> None:
            self.samples: list[float] = []
            self.result = type("Result", (), {"text": ""})()

        def accept_waveform(self, rate: int, samples: list[float]) -> None:
            self.samples = samples

    stream = _FakeStream()

    class _FakeRecognizer:
        def create_stream(self) -> _FakeStream:
            return stream

        def decode_stream(self, one: _FakeStream) -> None:
            pass

    monkeypatch.setattr(
        sherpa_onnx.OfflineRecognizer,
        "from_qwen3_asr",
        lambda *args, **kwargs: _FakeRecognizer(),
    )
    asr = Qwen3ASR(tmp_path, max_utterance_s=1)
    asr.start()
    asr.accept([0.0] * 16000 * 3)
    assert asr.finish().text == ""
    assert len(stream.samples) == 16000, "the oldest audio goes, not the newest"
    assert "dropped" in capsys.readouterr().err


def test_a_new_asr_engine_needs_no_core_change(cfg):
    engines.register_asr("fake", lambda _cfg: _FakeASR())
    chosen = replace(cfg, audio=replace(cfg.audio, asr_engine="fake"))
    engine = engines.create_asr(chosen)
    assert engine.finish().text == ""
