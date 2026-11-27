"""Edge adapter: request shape, and mp3 → samples through ffmpeg."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from mind.audio.tts_edge import EdgeTTS, _stop_decoder


@pytest.fixture
def mp3(tmp_path):
    """A one-second tone, encoded the way the service returns audio."""
    path = tmp_path / "tone.mp3"
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
         "-ar", "24000", "-ac", "1", str(path)],
        check=True,
        timeout=30,
    )
    return path


def test_rejects_empty_audio(tmp_path, monkeypatch):
    tts = EdgeTTS(voice="en-US-AriaNeural")

    async def fake_download(text, rate, path, voice=None):
        path.write_bytes(b"")

    monkeypatch.setattr(tts, "_download", fake_download)
    with pytest.raises(RuntimeError) as exc:
        tts.synthesize("hello")
    assert "no audio" in str(exc.value)


def test_decodes_mp3_to_samples(mp3, monkeypatch):
    tts = EdgeTTS(voice="en-US-GuyNeural")

    async def fake_download(text, rate, path, voice=None):
        path.write_bytes(mp3.read_bytes())

    monkeypatch.setattr(tts, "_download", fake_download)
    spoken = tts.synthesize("hello")
    assert spoken.sample_rate == 24000
    assert spoken.duration_s == pytest.approx(1.0, abs=0.15)
    assert max(abs(sample) for sample in spoken.samples) > 0.1


def test_rate_follows_speed(mp3, monkeypatch):
    seen: dict[str, str] = {}
    tts = EdgeTTS(voice="en-US-GuyNeural", rate="+0%")

    async def fake_download(text, rate, path, voice=None):
        seen["rate"] = rate
        path.write_bytes(mp3.read_bytes())

    monkeypatch.setattr(tts, "_download", fake_download)
    tts.synthesize("hello", speed=1.2)
    assert seen["rate"] == "+20%"


def test_the_language_picks_the_voice_and_the_text_does_not(mp3, monkeypatch):
    """ADR-0020: the turn decides the voice; the adapter never inspects the text."""
    seen: dict[str, str] = {}
    tts = EdgeTTS(voice="en-US-GuyNeural", voice_zh="zh-CN-YunxiNeural")

    async def fake_download(text, rate, path, voice=None):
        seen["voice"] = voice or "none"
        path.write_bytes(mp3.read_bytes())

    monkeypatch.setattr(tts, "_download", fake_download)
    tts.synthesize("我查一下建置紀錄", language="zh")
    assert seen["voice"] == "zh-CN-YunxiNeural"

    # The same Chinese text under the other language must not switch voices.
    tts.synthesize("我查一下建置紀錄", language="en")
    assert seen["voice"] == "en-US-GuyNeural"

    # No language means the adapter's own default, for one-off commands.
    tts.synthesize("I will check the logs")
    assert seen["voice"] == "en-US-GuyNeural"


def test_the_adapter_declares_the_padding_it_may_add(mp3):
    """ADR-0021: the trimmer needs a per-provider budget, not a fixed cut."""
    tts = EdgeTTS(pad_lead_ms=150, pad_tail_ms=800)
    assert tts.padding_ms == (150, 800)
    assert EdgeTTS().padding_ms == (200, 900)


def _failing_decoder(message: str) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-c", f"import sys; sys.stderr.write({message!r}); sys.exit(1)"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )


def test_a_broken_pipe_from_an_interrupt_is_not_reported(capsys, monkeypatch):
    monkeypatch.setenv("MIND_AUDIO_DEBUG", "1")
    decoder = _failing_decoder("Error submitting a packet to the muxer: Broken pipe")
    # The consumer stopped before the end: ffmpeg failing here is the cancel path.
    _stop_decoder(decoder, completed=False)
    assert "ffmpeg failed" not in capsys.readouterr().err


def test_a_decode_that_fails_on_its_own_is_quiet_without_debug(capsys, monkeypatch):
    monkeypatch.delenv("MIND_AUDIO_DEBUG", raising=False)
    decoder = _failing_decoder("Invalid data found when processing input")
    _stop_decoder(decoder, completed=True)
    assert capsys.readouterr().err == ""


def test_a_decode_that_fails_on_its_own_is_reported_under_debug(capsys, monkeypatch):
    monkeypatch.setenv("MIND_AUDIO_DEBUG", "1")
    decoder = _failing_decoder("Invalid data found when processing input")
    _stop_decoder(decoder, completed=True)
    err = capsys.readouterr().err
    assert "tts: ffmpeg failed" in err
    assert "Invalid data found" in err
