"""Engine registry for speech, so the core never names a model.

The daemon and the frontend talk to `create_tts()` and `create_asr()`; adding an
engine means writing one adapter and registering it. Switching the default is a
configuration change, not a code change, which is the point: an engine that
sounds better should be measurable against the current one without touching the
turn loop.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Protocol

from ..core.config import Config


class TTSEngine(Protocol):
    name: str
    # Optional, read with `getattr(tts, "padding_ms", (0, 0))`: how much silence
    # this provider may pad around a clip. `(0, 0)` means "not measured, do not
    # trim"; an engine that pads declares what it measured (ADR-0021).
    # `stream_rate` is optional in the same way: the rate `stream()` yields, when
    # it is not the 24 kHz every current engine converts to.

    def synthesize(
        self, text: str, *, language: str | None = None, speaker: int = 0, speed: float = 1.0
    ) -> Any: ...

    def warmup(self) -> None: ...


class ASREngine(Protocol):
    name: str

    def start(self) -> None: ...

    def accept(self, samples: list[float]) -> None: ...

    def partial(self) -> str: ...

    def is_endpoint(self) -> bool: ...

    def finish(self) -> Any: ...

    def reset(self) -> None: ...


TTS_FACTORIES: dict[str, Callable[[Config], TTSEngine]] = {}
ASR_FACTORIES: dict[str, Callable[[Config], ASREngine]] = {}


def register_tts(name: str, factory: Callable[[Config], TTSEngine]) -> None:
    TTS_FACTORIES[name] = factory


def register_asr(name: str, factory: Callable[[Config], ASREngine]) -> None:
    ASR_FACTORIES[name] = factory


def create_tts(cfg: Config) -> TTSEngine:
    kind = cfg.audio.tts_engine
    if kind not in TTS_FACTORIES:
        raise ValueError(f"unknown tts engine {kind!r}; available: {sorted(TTS_FACTORIES)}")
    return TTS_FACTORIES[kind](cfg)


def create_asr(cfg: Config) -> ASREngine:
    kind = cfg.audio.asr_engine
    if kind not in ASR_FACTORIES:
        raise ValueError(f"unknown asr engine {kind!r}; available: {sorted(ASR_FACTORIES)}")
    return ASR_FACTORIES[kind](cfg)


def _kokoro(cfg: Config) -> TTSEngine:
    from .tts import KokoroTTS

    return KokoroTTS(
        Path(cfg.audio.tts_model_dir),
        threads=cfg.audio.tts_threads,
        silence_scale=cfg.audio.tts_silence_scale,
    )


def _sherpa(cfg: Config) -> ASREngine:
    from .asr import StreamingASR

    return StreamingASR(
        Path(cfg.audio.asr_model_dir),
        sample_rate=cfg.audio.sample_rate,
        threads=cfg.audio.asr_threads,
    )


def _qwen3(cfg: Config) -> ASREngine:
    from .asr_qwen3 import Qwen3ASR

    return Qwen3ASR(
        Path(cfg.audio.asr_model_dir),
        sample_rate=cfg.audio.sample_rate,
        threads=cfg.audio.asr_threads,
        max_utterance_s=cfg.audio.asr_max_utterance_s,
    )


def _gpt_sovits(cfg: Config) -> TTSEngine:
    from .tts_gpt_sovits import GptSovitsTTS

    return GptSovitsTTS(
        url=cfg.audio.gpt_sovits_url,
        ref_audio=cfg.audio.gpt_sovits_ref_audio,
        prompt_text=cfg.audio.gpt_sovits_prompt_text,
        prompt_lang=cfg.audio.gpt_sovits_prompt_lang,
        text_lang=cfg.audio.gpt_sovits_text_lang,
        streaming_mode=cfg.audio.gpt_sovits_streaming,
    )


def _edge(cfg: Config) -> TTSEngine:
    from .tts_edge import EdgeTTS

    return EdgeTTS(
        voice=cfg.audio.edge_voice,
        voice_zh=cfg.audio.edge_voice_zh,
        rate=cfg.audio.edge_rate,
        pitch=cfg.audio.edge_pitch,
        pad_lead_ms=cfg.audio.edge_pad_lead_ms,
        pad_tail_ms=cfg.audio.edge_pad_tail_ms,
    )


def _qwen3_tts(cfg: Config) -> TTSEngine:
    from .tts_qwen3 import Qwen3TTS

    return Qwen3TTS(
        url=cfg.audio.qwen3_tts_url,
        voice=cfg.audio.qwen3_tts_voice,
        voice_zh=cfg.audio.qwen3_tts_voice_zh,
        max_seconds=cfg.audio.qwen3_tts_max_seconds,
    )


register_tts("kokoro", _kokoro)
register_tts("edge", _edge)
register_tts("gpt_sovits", _gpt_sovits)
register_tts("qwen3_tts", _qwen3_tts)
register_asr("sherpa", _sherpa)
register_asr("qwen3", _qwen3)
