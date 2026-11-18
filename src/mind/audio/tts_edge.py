"""TTS through Edge's read-aloud service.

Free and keyless, but it is an unofficial channel: plain text only, no SSML
styles, and Microsoft can change or close it without notice. Voices are Azure
neural voices, which is why it sounds better than its price suggests.
"""

from __future__ import annotations

import asyncio
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .wavfile import samples_from_wav_bytes

DEFAULT_VOICE = "en-US-AriaNeural"
DEFAULT_VOICE_ZH = "zh-CN-YunxiNeural"
DEFAULT_RATE = "+0%"
DEFAULT_PITCH = "+0Hz"
CONVERT_RATE = 24000


@dataclass(frozen=True)
class Spoken:
    samples: list[float]
    sample_rate: int

    @property
    def duration_s(self) -> float:
        return len(self.samples) / self.sample_rate if self.sample_rate else 0.0


class EdgeTTS:
    name = "edge"

    def __init__(
        self,
        *,
        voice: str = DEFAULT_VOICE,
        voice_zh: str = DEFAULT_VOICE_ZH,
        rate: str = DEFAULT_RATE,
        pitch: str = DEFAULT_PITCH,
        timeout_s: float = 60.0,
    ) -> None:
        self._voice = voice
        self._voice_zh = voice_zh
        self._rate = rate
        self._pitch = pitch
        self._timeout_s = timeout_s

    def warmup(self) -> None:
        return None

    def synthesize(self, text: str, *, speaker: int = 0, speed: float = 1.0) -> Spoken:
        rate = self._rate if speed == 1.0 else f"{(speed - 1.0) * 100:+.0f}%"
        # One fixed voice cannot read both scripts: an English voice mangles CJK.
        voice = self._voice_zh if any("\u4e00" <= ch <= "\u9fff" for ch in text) else self._voice
        with tempfile.TemporaryDirectory() as directory:
            media = Path(directory) / "speech.mp3"
            asyncio.run(self._download(text, rate, media, voice))
            if not media.exists() or media.stat().st_size == 0:
                raise RuntimeError("edge-tts returned no audio")
            wav = Path(directory) / "speech.wav"
            self._to_wav(media, wav)
            samples, sample_rate = samples_from_wav_bytes(wav.read_bytes())
        if not samples:
            raise RuntimeError("edge-tts audio decoded to nothing")
        return Spoken(samples, sample_rate)

    async def _download(self, text: str, rate: str, path: Path, voice: str | None = None) -> None:
        import edge_tts

        communicate = edge_tts.Communicate(text, voice or self._voice, rate=rate, pitch=self._pitch)
        await asyncio.wait_for(communicate.save(str(path)), timeout=self._timeout_s)

    @staticmethod
    def _to_wav(source: Path, target: Path) -> None:
        import subprocess

        subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-y", "-i", str(source), "-ar", str(CONVERT_RATE), "-ac", "1", str(target)],
            check=True,
            timeout=60,
        )
