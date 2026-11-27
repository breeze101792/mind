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


def test_a_new_asr_engine_needs_no_core_change(cfg):
    engines.register_asr("fake", lambda _cfg: _FakeASR())
    chosen = replace(cfg, audio=replace(cfg.audio, asr_engine="fake"))
    engine = engines.create_asr(chosen)
    assert engine.finish().text == ""
