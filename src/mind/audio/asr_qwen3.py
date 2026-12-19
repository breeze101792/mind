"""Offline Qwen3-ASR through sherpa-onnx.

Selected by `[audio] asr_engine = "qwen3"` with `asr_model_dir` pointing at a
sherpa-onnx export of Qwen3-ASR (`conv_frontend.onnx`, `encoder*.onnx`,
`decoder*.onnx`, `tokenizer/`). The model decodes a whole utterance once, in
`finish()`: there are no partial hypotheses and no endpoint of its own, so the
pipeline endpoints on silence alone and `partial()` always returns "".

`finish()` blocks the caller for the length of the decode. On the capture
thread that means the microphone is not read while it runs; measured cost is
RTF 0.20-0.33 on 4-8 threads (see
`docs/architecture/modules/audio-pipeline.md`).
"""

from __future__ import annotations

from pathlib import Path

from .asr import ModelMissing, Transcript, pick_model_file
from .display import terminal

CONV_FRONTEND_CANDIDATES = ("conv_frontend.onnx",)
ENCODER_CANDIDATES = ("encoder.int8.onnx", "encoder.onnx")
DECODER_CANDIDATES = ("decoder.int8.onnx", "decoder.onnx")
TOKENIZER_DIR = "tokenizer"
TOKENIZER_FILES = ("vocab.json", "merges.txt")
REQUIRED_SAMPLE_RATE = 16000
MS_PER_S = 1000


class Qwen3ASR:
    name = "qwen3"

    def __init__(
        self,
        model_dir: Path,
        *,
        sample_rate: int = REQUIRED_SAMPLE_RATE,
        threads: int = 2,
        max_utterance_s: int = 30,
    ) -> None:
        if sample_rate != REQUIRED_SAMPLE_RATE:
            raise ValueError(
                f"Qwen3-ASR needs {REQUIRED_SAMPLE_RATE} Hz audio, got {sample_rate} Hz"
            )
        import sherpa_onnx

        directory = Path(model_dir)
        conv_frontend = pick_model_file(directory, CONV_FRONTEND_CANDIDATES, "conv_frontend*.onnx")
        encoder = pick_model_file(
            directory, ENCODER_CANDIDATES, "encoder*.int8.onnx", "encoder*.onnx"
        )
        decoder = pick_model_file(
            directory, DECODER_CANDIDATES, "decoder*.int8.onnx", "decoder*.onnx"
        )
        tokenizer = directory / TOKENIZER_DIR
        for name in TOKENIZER_FILES:
            if not (tokenizer / name).exists():
                raise ModelMissing(f"{name} not found in {tokenizer}")
        self._sample_rate = sample_rate
        self._max_samples = sample_rate * max(1, max_utterance_s)
        self._samples: list[float] = []
        self._dropped = 0
        self._started = False
        self._recognizer = sherpa_onnx.OfflineRecognizer.from_qwen3_asr(
            conv_frontend=str(conv_frontend),
            encoder=str(encoder),
            decoder=str(decoder),
            tokenizer=str(tokenizer),
            num_threads=threads,
            sample_rate=sample_rate,
        )

    def start(self) -> None:
        self._samples = []
        self._dropped = 0
        self._started = True

    def accept(self, samples: list[float]) -> None:
        if not self._started:
            raise RuntimeError("call start() first")
        self._samples.extend(samples)
        overflow = len(self._samples) - self._max_samples
        if overflow > 0:
            # One utterance is a few seconds; the cap stops a wedged capture
            # from growing without bound. The newest audio is what finalises an
            # utterance, so the oldest goes first.
            del self._samples[:overflow]
            self._dropped += overflow

    def partial(self) -> str:
        return ""

    def is_endpoint(self) -> bool:
        return False

    def finish(self) -> Transcript:
        if not self._started or not self._samples:
            self._started = False
            return Transcript("", True)
        samples = self._samples
        self._samples = []
        self._started = False
        if self._dropped:
            dropped_ms = self._dropped * MS_PER_S // self._sample_rate
            terminal.line(f"[qwen3] dropped {dropped_ms} ms over the utterance cap", err=True)
        self._dropped = 0
        stream = self._recognizer.create_stream()
        stream.accept_waveform(self._sample_rate, samples)
        self._recognizer.decode_stream(stream)
        return Transcript(stream.result.text.strip(), True)

    def reset(self) -> None:
        self._samples = []
        self._dropped = 0
        self._started = False
