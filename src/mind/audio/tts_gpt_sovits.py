"""TTS through a running GPT-SoVITS API server.

GPT-SoVITS is a cloning model: the prosody comes from the reference clip, not
from a parameter. Keeping it behind HTTP means the model's PyTorch stack and its
several GB of weights never enter this process.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import httpx

from .wavfile import samples_from_wav_bytes

DEFAULT_URL = "http://127.0.0.1:9880"
DEFAULT_TIMEOUT_S = 120.0


@dataclass(frozen=True)
class Spoken:
    samples: list[float]
    sample_rate: int

    @property
    def duration_s(self) -> float:
        return len(self.samples) / self.sample_rate if self.sample_rate else 0.0


class GptSovitsTTS:
    name = "gpt_sovits"
    # Not measured; trimming an unmeasured engine can cut a word (ADR-0021).
    padding_ms = (0, 0)

    def __init__(
        self,
        *,
        url: str,
        ref_audio: str,
        prompt_text: str,
        prompt_lang: str = "en",
        text_lang: str = "en",
        streaming_mode: int = 0,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        if not ref_audio:
            raise ValueError("gpt_sovits needs a reference audio file; set [audio] gpt_sovits_ref_audio")
        self._url = url.rstrip("/") + "/tts"
        self._ref_audio = str(Path(ref_audio))
        self._prompt_text = prompt_text
        self._prompt_lang = prompt_lang
        self._text_lang = text_lang
        self._streaming = int(streaming_mode)
        self._client = httpx.Client(timeout=timeout_s)

    def warmup(self) -> None:
        """No model lives here; the server is warmed by its own startup."""
        return None

    def synthesize(
        self, text: str, *, language: str | None = None, speaker: int = 0, speed: float = 1.0
    ) -> Spoken:
        text_lang = language if language in ("zh", "en") else self._text_lang
        payload = {
            "text": text,
            "text_lang": text_lang,
            "ref_audio_path": self._ref_audio,
            "prompt_text": self._prompt_text,
            "prompt_lang": self._prompt_lang,
            "text_split_method": "cut5",
            "batch_size": 1,
            "media_type": "wav",
            "streaming_mode": self._streaming,
        }
        response = self._client.post(self._url, json=payload)
        response.raise_for_status()
        samples, rate = samples_from_wav_bytes(response.content)
        if not samples:
            raise RuntimeError("gpt_sovits returned no audio")
        return Spoken(samples, rate)

    def close(self) -> None:
        self._client.close()
