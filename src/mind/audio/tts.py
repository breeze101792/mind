"""Speech synthesis through sherpa-onnx Kokoro (multi-language)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

MODEL_NAME = "model.onnx"
VOICES_NAME = "voices.bin"
TOKENS_NAME = "tokens.txt"
DATA_DIR_NAME = "espeak-ng-data"
DEFAULT_THREADS = 2
DEFAULT_LANGUAGE = "en"
PADDING_MS = (0, 0)

LANGUAGES = {
    "zh": {
        "lexicon": "lexicon-zh.txt",
        "lang": "zh",
        "rules": ("date-zh.fst", "number-zh.fst", "phone-zh.fst"),
    },
    "en": {
        "lexicon": "lexicon-us-en.txt",
        "lang": "en-us",
        "rules": (),
    },
}


@dataclass(frozen=True)
class Spoken:
    samples: list[float]
    sample_rate: int

    @property
    def duration_s(self) -> float:
        return len(self.samples) / self.sample_rate if self.sample_rate else 0.0


class KokoroTTS:
    """One engine per language; the multi-language model needs a lexicon and FST rules."""

    def __init__(self, model_dir: Path, *, threads: int = DEFAULT_THREADS, silence_scale: float = 1.0) -> None:
        directory = Path(model_dir)
        for name in (MODEL_NAME, VOICES_NAME, TOKENS_NAME):
            if not (directory / name).exists():
                raise FileNotFoundError(f"{name} not found in {directory}")
        self._dir = directory
        self._threads = threads
        self._silence_scale = silence_scale
        self._engines: dict[str, object] = {}
        # Kokoro does not pad the clip; its inter-sentence pauses are
        # `silence_scale`, which is prosody and not silence (ADR-0021).
        self.padding_ms = PADDING_MS

    def _engine(self, language: str):
        if language not in self._engines:
            self._engines[language] = self._build(language)
        return self._engines[language]

    def _build(self, language: str):
        import sherpa_onnx

        spec = LANGUAGES[language]
        lexicon = self._dir / spec["lexicon"]
        rules = [str(self._dir / name) for name in spec["rules"] if (self._dir / name).exists()]
        config = sherpa_onnx.OfflineTtsConfig(
            model=sherpa_onnx.OfflineTtsModelConfig(
                kokoro=sherpa_onnx.OfflineTtsKokoroModelConfig(
                    model=str(self._dir / MODEL_NAME),
                    voices=str(self._dir / VOICES_NAME),
                    tokens=str(self._dir / TOKENS_NAME),
                    lexicon=str(lexicon) if lexicon.exists() else "",
                    data_dir=str(self._dir / DATA_DIR_NAME) if (self._dir / DATA_DIR_NAME).exists() else "",
                    lang=spec["lang"],
                ),
                num_threads=self._threads,
                provider="cpu",
            ),
            rule_fsts=",".join(rules) if rules else "",
            silence_scale=self._silence_scale,
        )
        return sherpa_onnx.OfflineTts(config)

    def warmup(self) -> None:
        """Build the engine before the first real reply is waiting on it."""
        self.synthesize("ok")

    def synthesize(
        self, text: str, *, language: str | None = None, speaker: int = 0, speed: float = 1.0
    ) -> Spoken:
        # One engine per language; the language is decided once per turn.
        language = language if language in LANGUAGES else DEFAULT_LANGUAGE
        engine = self._engine(language)
        audio = engine.generate(text, sid=speaker, speed=speed)
        if audio.sample_rate == 0 or not audio.samples:
            raise RuntimeError(f"speech synthesis failed for language {language!r}")
        return Spoken(list(audio.samples), audio.sample_rate)


def _has_cjk(text: str) -> bool:
    """Still used by callers that have no turn: `say`, `compare`, calibration."""
    return any("\u4e00" <= char <= "\u9fff" for char in text)
