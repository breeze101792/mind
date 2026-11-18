"""Edge adapter: request shape, and mp3 → samples through ffmpeg."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from mind.audio.tts_edge import EdgeTTS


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


def test_chinese_text_uses_the_chinese_voice(mp3, monkeypatch):
    seen: dict[str, str] = {}
    tts = EdgeTTS(voice="en-US-GuyNeural", voice_zh="zh-CN-YunxiNeural")

    async def fake_download(text, rate, path, voice=None):
        seen["voice"] = voice or "none"
        path.write_bytes(mp3.read_bytes())

    monkeypatch.setattr(tts, "_download", fake_download)
    tts.synthesize("我查一下建置紀錄")
    assert seen["voice"] == "zh-CN-YunxiNeural"

    tts.synthesize("I will check the logs")
    assert seen["voice"] == "en-US-GuyNeural"
