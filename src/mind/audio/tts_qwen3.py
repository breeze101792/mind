"""TTS through a running speech.cpp server (Qwen3-TTS).

speech.cpp runs the model as its own process on a GPU and speaks OpenAI's
`/v1/audio/speech`, so the ggml runtime and the 1.2-2.3 GB weights never enter
this process. `response_format = "pcm"` returns raw 16-bit mono audio as the
model makes it: on the target host, 2.4 s of speech arrive 0.12 s after the
request.

Qwen3-TTS has no `speed` option and speech.cpp refuses a member the model does
not take, so `speed` is accepted and ignored here; the pace is the voice's own.
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from .wavfile import _decode_pcm16

DEFAULT_URL = "http://127.0.0.1:8080"
DEFAULT_VOICE_EN = "ryan"
DEFAULT_VOICE_ZH = "dylan"
DEFAULT_MAX_SECONDS = 30.0
DEFAULT_TIMEOUT_S = 60.0
# Qwen3-TTS synthesises at 24 kHz and pads 81-96 ms in front and 13-84 ms at the
# end (measured 2026-12-19, Qwen3-TTS-12Hz-1.7B Q8_0 on an RTX 2070). The lead
# is only the window the trimmer keeps until the first word arrives (ADR-0021).
STREAM_RATE = 24000
PADDING_MS = (200, 150)
CHUNK_BYTES = 8192


@dataclass(frozen=True)
class Spoken:
    samples: list[float]
    sample_rate: int

    @property
    def duration_s(self) -> float:
        return len(self.samples) / self.sample_rate if self.sample_rate else 0.0


class Qwen3TTS:
    name = "qwen3_tts"
    stream_rate = STREAM_RATE
    padding_ms = PADDING_MS

    def __init__(
        self,
        *,
        url: str = DEFAULT_URL,
        voice: str = DEFAULT_VOICE_EN,
        voice_zh: str = DEFAULT_VOICE_ZH,
        max_seconds: float = DEFAULT_MAX_SECONDS,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        if not url:
            raise ValueError("qwen3_tts needs a server URL; set [audio] qwen3_tts_url")
        self._url = url.rstrip("/") + "/v1/audio/speech"
        self._voice = voice
        self._voice_zh = voice_zh
        self._max_seconds = float(max_seconds)
        self._client = httpx.Client(timeout=timeout_s)

    def _voice_for(self, language: str | None) -> str:
        """`language` is decided once per turn; the adapter never reads the text."""
        return self._voice_zh if language == "zh" else self._voice

    def _payload(self, text: str, language: str | None) -> dict[str, object]:
        return {
            "input": text,
            "voice": self._voice_for(language),
            "language": language if language in ("zh", "en") else "auto",
            "response_format": "pcm",
            # Without a cap a sampled take can run away: one take in ten on the
            # 1.7B model took 12.5 s to finish a 2 s sentence.
            "max_seconds": self._max_seconds,
        }

    def warmup(self) -> None:
        """No model lives here; the server warms itself when it starts."""
        return None

    def stream(self, text: str, *, language: str | None = None, speed: float = 1.0):
        """Yield samples while the server is still making the rest.

        `speed` is ignored: Qwen3-TTS takes no speed option.
        """
        payload = self._payload(text, language)
        with self._client.stream("POST", self._url, json=payload) as response:
            if response.status_code != 200:
                response.read()
                raise RuntimeError(
                    f"speech.cpp answered {response.status_code}: {response.text[:200]}"
                )
            pending = b""
            for raw in response.iter_bytes(CHUNK_BYTES):
                pending += raw
                usable = len(pending) - len(pending) % 2
                if not usable:
                    continue
                block, pending = pending[:usable], pending[usable:]
                samples = _decode_pcm16(block, 1)
                if samples:
                    yield samples

    def synthesize(
        self, text: str, *, language: str | None = None, speaker: int = 0, speed: float = 1.0
    ) -> Spoken:
        samples = [sample for chunk in self.stream(text, language=language) for sample in chunk]
        if not samples:
            raise RuntimeError("speech.cpp returned no audio")
        return Spoken(samples, STREAM_RATE)

    def close(self) -> None:
        self._client.close()
