"""Streaming speech recognition through sherpa-onnx."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

ENCODER_CANDIDATES = ("encoder-epoch-99-avg-1.int8.onnx", "encoder-epoch-99-avg-1.onnx")
DECODER_CANDIDATES = ("decoder-epoch-99-avg-1.onnx", "decoder-epoch-99-avg-1.int8.onnx")
JOINER_CANDIDATES = ("joiner-epoch-99-avg-1.int8.onnx", "joiner-epoch-99-avg-1.onnx")


class ModelMissing(RuntimeError):
    pass


@dataclass
class Transcript:
    text: str
    is_endpoint: bool


class StreamingASR:
    """Wraps one `OnlineRecognizer`; each utterance gets its own stream."""

    def __init__(self, model_dir: Path, *, sample_rate: int = 16000, threads: int = 2) -> None:
        import sherpa_onnx

        directory = Path(model_dir)
        encoder = pick_model_file(directory, ENCODER_CANDIDATES, "encoder*.int8.onnx", "encoder*.onnx")
        decoder = pick_model_file(directory, DECODER_CANDIDATES, "decoder*.int8.onnx", "decoder*.onnx")
        joiner = pick_model_file(directory, JOINER_CANDIDATES, "joiner*.int8.onnx", "joiner*.onnx")
        tokens = directory / "tokens.txt"
        if not tokens.exists():
            raise ModelMissing(f"tokens.txt not found in {directory}")
        self._sample_rate = sample_rate
        self._recognizer = sherpa_onnx.OnlineRecognizer.from_transducer(
            tokens=str(tokens),
            encoder=str(encoder),
            decoder=str(decoder),
            joiner=str(joiner),
            num_threads=threads,
            sample_rate=sample_rate,
            feature_dim=80,
            decoding_method="greedy_search",
            provider="cpu",
        )
        self._stream = None

    def start(self) -> None:
        self._stream = self._recognizer.create_stream()

    def accept(self, samples: list[float]) -> None:
        if self._stream is None:
            raise RuntimeError("call start() first")
        self._stream.accept_waveform(self._sample_rate, samples)
        while self._recognizer.is_ready(self._stream):
            self._recognizer.decode_stream(self._stream)

    def is_endpoint(self) -> bool:
        if self._stream is None:
            return False
        return bool(self._recognizer.is_endpoint(self._stream))

    def partial(self) -> str:
        if self._stream is None:
            return ""
        return self._recognizer.get_result(self._stream)

    def finish(self) -> Transcript:
        if self._stream is None:
            return Transcript("", True)
        self._stream.input_finished()
        while self._recognizer.is_ready(self._stream):
            self._recognizer.decode_stream(self._stream)
        text = self._recognizer.get_result(self._stream).strip()
        self._recognizer.reset(self._stream)
        self._stream = None
        return Transcript(text, True)

    def reset(self) -> None:
        if self._stream is not None:
            self._recognizer.reset(self._stream)
        self._stream = None


def pick_model_file(directory: Path, candidates: tuple[str, ...], *patterns: str) -> Path:
    for name in candidates:
        path = directory / name
        if path.exists():
            return path
    for pattern in patterns:
        matches = sorted(directory.glob(pattern))
        if matches:
            return matches[0]
    raise ModelMissing(f"none of {candidates} found in {directory}")
