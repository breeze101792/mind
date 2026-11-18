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

    def synthesize(self, text: str, *, speaker: int = 0, speed: float = 1.0) -> Any: ...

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


register_tts("kokoro", _kokoro)
register_asr("sherpa", _sherpa)
