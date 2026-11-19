from __future__ import annotations

import tomllib
from pathlib import Path

from mind.audio.calibrate import (
    ERLE_AEC_DB,
    ERLE_TRANSCRIPT_DB,
    VAD_CEILING,
    Calibration,
    decide_barge_in,
    decide_vad_threshold,
    load_overrides,
    write,
)
from mind.core import config as config_module


def test_headphones_need_no_echo_cancellation():
    assert decide_barge_in(1.7, echo_path=False) == "aec"


def test_barge_in_decision_follows_measured_erle():
    assert decide_barge_in(25.0) == "aec"
    assert decide_barge_in(ERLE_AEC_DB) == "aec"
    assert decide_barge_in(10.0) == "transcript"
    assert decide_barge_in(ERLE_TRANSCRIPT_DB) == "transcript"
    assert decide_barge_in(1.7) == "half-duplex"


def test_vad_threshold_scales_with_noise_and_speech():
    assert decide_vad_threshold(0.0005, 0.20) == 0.004
    assert decide_vad_threshold(0.006, 0.10) == 0.036
    # Never above a quarter of the measured speech level; the floor still wins
    # when speech is quiet, so a silent room does not make the VAD trigger-happy.
    assert decide_vad_threshold(0.004, 0.02) == 0.008
    # Never above the ceiling.
    assert decide_vad_threshold(1.0, 10.0) <= VAD_CEILING


def test_calibration_file_roundtrip(tmp_path):
    calibration = Calibration(
        calibrated_at="2026-11-18T20:00:00+08:00",
        noise_floor_rms=0.0005,
        speech_level_rms=0.049,
        echo_erle_db=2.9,
        echo_path=True,
        delay_ms=1203,
        vad_threshold=0.008,
        barge_in="half-duplex",
        playback_buffer_ms=1865,
    )
    path = write(calibration, tmp_path)
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert data["delay_ms"] == 1203
    assert data["barge_in"] == "half-duplex"
    assert data["playback_buffer_ms"] == 1865
    assert data["schema_version"] == 1


def test_overrides_skip_metadata(tmp_path):
    path = tmp_path / "calibration.toml"
    path.write_text(
        'schema_version = 1\ncalibrated_at = "x"\ndelay_ms = 900\nbarge_in = "aec"\n', encoding="utf-8"
    )
    overrides = load_overrides(path)
    assert overrides == {"delay_ms": 900, "barge_in": "aec"}


def test_config_merges_calibration_over_audio_section(tmp_path):
    (tmp_path / "mind.toml").write_text(
        """\
schema_version = 1
[daemon]
data_dir = ".mind"
[llm]
provider = "mock"
model = "mock"
[narration]
ack_threshold_ms = 100
progress_threshold_ms = 200
progress_interval_ms = 300
[permissions]
default = "deny"
[audio]
enabled = true
vad_threshold = 0.05
aec_delay_ms = 100
""",
        encoding="utf-8",
    )
    data = tmp_path / ".mind"
    data.mkdir()
    (data / "calibration.toml").write_text(
        'schema_version = 1\nvad_threshold = 0.012\ndelay_ms = 1234\nbarge_in = "transcript"\n',
        encoding="utf-8",
    )
    cfg = config_module.load(tmp_path / "mind.toml")
    assert cfg.audio.vad_threshold == 0.012
    assert cfg.audio.aec_delay_ms == 1234
    assert cfg.barge_in == "transcript"


def test_missing_calibration_keeps_config_values(tmp_path):
    (tmp_path / "mind.toml").write_text(
        """\
schema_version = 1
[llm]
provider = "mock"
model = "mock"
[narration]
ack_threshold_ms = 100
progress_threshold_ms = 200
progress_interval_ms = 300
[permissions]
default = "deny"
[audio]
enabled = true
vad_threshold = 0.05
""",
        encoding="utf-8",
    )
    cfg = config_module.load(tmp_path / "mind.toml")
    assert cfg.audio.vad_threshold == 0.05
    assert cfg.barge_in == "half-duplex"
