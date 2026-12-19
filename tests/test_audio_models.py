"""Voice tests that need the real models. Run with `-m model`."""

from __future__ import annotations

import math
import subprocess
from pathlib import Path

import pytest

from mind.audio.asr import StreamingASR
from mind.audio.pipeline import VoicePipeline
from mind.audio.tts import KokoroTTS
from mind.audio.vad import EnergyVad, frames
from mind.audio.wavfile import read_wav, write_wav

pytestmark = [pytest.mark.model, pytest.mark.slow]

ENGLISH = "The build finished and the tests passed."
CHINESE = "今天天氣很好"
ESPEAK_WAV = Path("/tmp/opencode/mind-espeak.wav")
QWEN3_DIR = Path(__file__).resolve().parents[1] / ".mind/models/qwen3-asr-0.6B-int8"
QWEN3_WAV = QWEN3_DIR / "test_wavs/fast1.wav"
QWEN3_PARTS = (
    "conv_frontend.onnx",
    "encoder.int8.onnx",
    "decoder.int8.onnx",
    "tokenizer/vocab.json",
    "tokenizer/merges.txt",
)


def _ready(cfg) -> bool:
    return bool(cfg.audio.asr_model_dir and cfg.audio.tts_model_dir) and Path(
        cfg.audio.asr_model_dir
    ).exists() and Path(cfg.audio.tts_model_dir).exists()


@pytest.fixture(scope="module")
def audio_cfg():
    from mind.core import config as config_module

    repo_config = Path(__file__).resolve().parents[1] / "mind.toml"
    if not repo_config.exists():
        pytest.skip("mind.toml with [audio] is missing")
    cfg = config_module.load(repo_config)
    if not cfg.audio.enabled or not _ready(cfg):
        pytest.skip("audio models are not downloaded")
    return cfg


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= char <= "\u9fff" for char in text)


def _words(text: str) -> list[str]:
    return [word for word in text.upper().split() if word.isalpha()]


def test_kokoro_speaks_chinese(audio_cfg, tmp_path):
    tts = KokoroTTS(Path(audio_cfg.audio.tts_model_dir))
    spoken = tts.synthesize(CHINESE)
    assert spoken.duration_s > 0.4
    assert max(abs(sample) for sample in spoken.samples) > 0.05
    out = tmp_path / "tts.wav"
    write_wav(out, spoken.samples, spoken.sample_rate)
    assert out.stat().st_size > 1000


def test_tts_to_asr_roundtrip(audio_cfg, tmp_path):
    # The ASR model is English-only by decision (ADR-0009), so the round trip is
    # measured on English; the Chinese synthesis test above stays separate.
    tts = KokoroTTS(Path(audio_cfg.audio.tts_model_dir))
    spoken = tts.synthesize(ENGLISH)
    path = tmp_path / "roundtrip.wav"
    write_wav(path, spoken.samples, spoken.sample_rate)

    asr = StreamingASR(Path(audio_cfg.audio.asr_model_dir), sample_rate=audio_cfg.audio.sample_rate)
    asr.start()
    samples = read_wav(path, audio_cfg.audio.sample_rate)
    step = int(audio_cfg.audio.sample_rate * audio_cfg.audio.frame_ms / 1000)
    for index in range(0, len(samples), step):
        asr.accept(samples[index : index + step])
    transcript = asr.finish().text
    assert transcript, "the recogniser returned nothing"
    assert len(_words(transcript)) >= 3, transcript


def test_espeak_speech_is_recognised(audio_cfg):
    if not _which("espeak-ng"):
        pytest.skip("espeak-ng is not installed")
    ESPEAK_WAV.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["espeak-ng", "-v", "en", "-s", "150", "-w", str(ESPEAK_WAV), ENGLISH],
        check=True,
        timeout=60,
    )
    samples = read_wav(ESPEAK_WAV, audio_cfg.audio.sample_rate)
    asr = StreamingASR(Path(audio_cfg.audio.asr_model_dir), sample_rate=audio_cfg.audio.sample_rate)
    asr.start()
    step = int(audio_cfg.audio.sample_rate * audio_cfg.audio.frame_ms / 1000)
    for index in range(0, len(samples), step):
        asr.accept(samples[index : index + step])
    transcript = asr.finish().text
    assert len(_words(transcript)) >= 3, transcript


def test_pipeline_splits_a_real_utterance(audio_cfg, tmp_path):
    tts = KokoroTTS(Path(audio_cfg.audio.tts_model_dir))
    spoken = tts.synthesize(ENGLISH)
    path = tmp_path / "pipeline.wav"
    write_wav(path, spoken.samples, spoken.sample_rate)

    vad = EnergyVad(
        sample_rate=audio_cfg.audio.sample_rate,
        frame_ms=audio_cfg.audio.frame_ms,
        threshold=audio_cfg.audio.vad_threshold,
        end_silence_ms=audio_cfg.audio.end_silence_ms,
        min_speech_ms=audio_cfg.audio.min_speech_ms,
    )
    pipeline = VoicePipeline(
        vad=vad,
        asr=StreamingASR(Path(audio_cfg.audio.asr_model_dir), sample_rate=audio_cfg.audio.sample_rate),
        trigger="continuous",
    )
    samples = [0.0] * (audio_cfg.audio.sample_rate // 5) + read_wav(path, audio_cfg.audio.sample_rate)
    samples += [0.0] * int(audio_cfg.audio.sample_rate * (audio_cfg.audio.end_silence_ms + 300) / 1000)
    found = []
    for frame in frames(samples, vad.frame_samples):
        utter = pipeline.feed(frame)
        if utter is not None:
            found.append(utter.text)
    if pipeline.capturing:
        tail = pipeline.finish()
        if tail.text:
            found.append(tail.text)
    assert found and len(_words(found[0])) >= 3, found


def test_silence_produces_no_utterance(audio_cfg):
    vad = EnergyVad(
        sample_rate=audio_cfg.audio.sample_rate,
        frame_ms=audio_cfg.audio.frame_ms,
        threshold=audio_cfg.audio.vad_threshold,
        end_silence_ms=audio_cfg.audio.end_silence_ms,
        min_speech_ms=audio_cfg.audio.min_speech_ms,
    )
    pipeline = VoicePipeline(
        vad=vad,
        asr=StreamingASR(Path(audio_cfg.audio.asr_model_dir), sample_rate=audio_cfg.audio.sample_rate),
        trigger="continuous",
    )
    emitted = [pipeline.feed(frame) for frame in frames([0.0] * audio_cfg.audio.sample_rate, vad.frame_samples)]
    assert all(item is None for item in emitted)


def test_the_offline_engine_decodes_chinese_speech():
    if not all((QWEN3_DIR / part).exists() for part in QWEN3_PARTS) or not QWEN3_WAV.exists():
        pytest.skip("the Qwen3-ASR model is not downloaded")
    from mind.audio.asr_qwen3 import REQUIRED_SAMPLE_RATE, Qwen3ASR

    asr = Qwen3ASR(QWEN3_DIR, sample_rate=REQUIRED_SAMPLE_RATE, threads=4)
    asr.start()
    asr.accept(read_wav(QWEN3_WAV))
    text = asr.finish().text
    assert text
    assert _has_cjk(text), text


def _which(name: str) -> bool:
    from shutil import which

    return which(name) is not None
