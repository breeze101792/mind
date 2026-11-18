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

    def stream(self, text: str, *, speed: float = 1.0):
        """Yield samples as they arrive instead of waiting for the whole clip.

        The mp3 is piped straight into ffmpeg and the PCM is read back in
        chunks, so playback can start after the first few hundred milliseconds
        rather than after the full sentence has been downloaded and decoded.
        """
        import subprocess
        import threading

        rate = self._rate if speed == 1.0 else f"{(speed - 1.0) * 100:+.0f}%"
        voice = self._voice_zh if any("\u4e00" <= ch <= "\u9fff" for ch in text) else self._voice
        decoder = subprocess.Popen(
            ["ffmpeg", "-loglevel", "error", "-i", "pipe:0", "-f", "s16le", "-ar", str(CONVERT_RATE),
             "-ac", "1", "pipe:1"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
        assert decoder.stdin is not None and decoder.stdout is not None

        async def feed() -> None:
            import edge_tts

            communicate = edge_tts.Communicate(text, voice, rate=rate, pitch=self._pitch)
            try:
                async for chunk in communicate.stream():
                    if chunk.get("type") == "audio" and chunk.get("data"):
                        decoder.stdin.write(chunk["data"])
                        decoder.stdin.flush()
            finally:
                try:
                    decoder.stdin.close()
                except OSError:
                    pass

        def run_feed() -> None:
            try:
                asyncio.run(feed())
            except Exception:
                pass

        feeder = threading.Thread(target=run_feed, daemon=True)
        feeder.start()
        try:
            while True:
                raw = decoder.stdout.read(8192)
                if not raw:
                    break
                samples = [value / 32768.0 for value in _decode16(raw)]
                if samples:
                    yield samples
        finally:
            decoder.stdout.close()
            decoder.wait(timeout=10)
            feeder.join(timeout=2)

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


def _decode16(raw: bytes):
    import array
    import sys

    values = array.array("h")
    values.frombytes(raw[: len(raw) // 2 * 2])
    if sys.byteorder == "big":
        values.byteswap()
    return values
