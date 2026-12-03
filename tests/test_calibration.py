from __future__ import annotations

import tomllib

import pytest

from mind.audio.calibrate import (
    DOOR_RESIDUAL_MARGIN,
    ERLE_AEC_DB,
    STEP_BUFFER,
    STEP_ECHO,
    STEP_NOISE,
    STEPS,
    VAD_CEILING,
    barge_in_door,
    decide_barge_in,
    decide_vad_threshold,
    derive,
    load_calibration,
    load_overrides,
    resolve_steps,
    write_values,
)
from mind.core import config as config_module


def test_headphones_need_no_echo_cancellation():
    assert decide_barge_in(1.7, echo_path=False) == "aec"


def test_barge_in_decision_follows_measured_erle():
    assert decide_barge_in(ERLE_AEC_DB + 5.0) == "aec"
    assert decide_barge_in(ERLE_AEC_DB) == "aec"
    # Below the residual gate the echo is still measurable, so level alone decides.
    assert decide_barge_in(10.0) == "door"
    assert decide_barge_in(1.7) == "door"


def test_vad_threshold_scales_with_noise_and_speech():
    assert decide_vad_threshold(0.0005, 0.20) == 0.004
    assert decide_vad_threshold(0.006, 0.10) == 0.036
    # Never above a quarter of the measured speech level; the floor still wins
    # when speech is quiet, so a silent room does not make the VAD trigger-happy.
    assert decide_vad_threshold(0.004, 0.02) == 0.008
    # Never above the ceiling.
    assert decide_vad_threshold(1.0, 10.0) <= VAD_CEILING


def test_steps_are_accepted_by_number_and_name():
    assert resolve_steps([]) == STEPS
    assert resolve_steps(["3"]) == (STEP_BUFFER,)
    assert resolve_steps(["echo", "1"]) == (STEP_NOISE, STEP_ECHO)
    assert resolve_steps(["2", "2"]) == (STEP_ECHO,)
    with pytest.raises(ValueError):
        resolve_steps(["nonsense"])
    # Only three steps exist now; four was an interactive probe that was never kept.
    with pytest.raises(ValueError):
        resolve_steps(["4"])


def test_the_barge_in_door_is_the_residual_times_its_margin():
    door = barge_in_door({"echo_residual_rms": 0.011406})
    assert door == pytest.approx(0.011406 * DOOR_RESIDUAL_MARGIN, rel=1e-6)
    # Without a residual there is nothing to clear.
    assert barge_in_door({}) is None
    assert barge_in_door({"speech_level_rms": 0.045623}) is None
    assert barge_in_door({"echo_residual_rms": 0.0}) is None


def test_a_partial_run_keeps_the_fields_it_did_not_measure(tmp_path):
    write_values(
        {
            "noise_floor_rms": 0.00102,
            "speech_level_rms": 0.045623,
            "echo_erle_db": 42.68,
            "delay_ms": 1153,
            "vad_threshold": 0.0061,
            "barge_in": "half-duplex",
        },
        tmp_path,
    )
    values = load_calibration(tmp_path / "calibration.toml")
    values.update({"playback_buffer_ms": 1865})
    write_values(values, tmp_path)
    again = load_calibration(tmp_path / "calibration.toml")

    assert again["playback_buffer_ms"] == 1865
    assert again["delay_ms"] == 1153
    assert again["barge_in"] == "half-duplex"
    assert again["noise_floor_rms"] == pytest.approx(0.00102)


def test_the_file_says_when_it_was_written(tmp_path):
    path = write_values({"delay_ms": 1203}, tmp_path)
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    assert data["calibrated_at"]
    assert data["sample_rate"] == 16000


def test_derived_values_are_skipped_when_an_input_is_missing():
    assert derive({}) == {}
    assert derive({"noise_floor_rms": 0.001}) == {}
    # Without the noise floor there is no echo_path, so barge-in cannot follow.
    assert derive({"echo_erle_db": 2.0}) == {}


def test_derived_values_follow_the_measurements():
    derived = derive(
        {
            "noise_floor_rms": 0.00102,
            "speech_level_rms": 0.045623,
            "echo_residual_rms": 0.011406,
            "echo_erle_db": 1.7,
        }
    )
    assert derived["echo_path"] is True
    assert derived["vad_threshold"] == decide_vad_threshold(0.00102, 0.045623)
    assert derived["barge_in"] == "door"
    assert derived["barge_in_door"] == barge_in_door({"echo_residual_rms": 0.011406})


def test_a_hand_judged_barge_in_mode_survives_an_unrelated_step():
    values = {
        "noise_floor_rms": 0.00102,
        "speech_level_rms": 0.045623,
        "echo_erle_db": 42.68,
        "barge_in": "half-duplex",
    }
    # Step 1 alone must not re-enable barge-in from a stale ERLE.
    assert "barge_in" not in derive(values, fresh=frozenset({"noise_floor_rms"}))
    # A fresh echo measurement does decide it again.
    assert derive(values, fresh=frozenset({"echo_erle_db"}))["barge_in"] == "aec"


def test_a_fresh_speech_level_moves_the_threshold_to_the_new_ceiling():
    # Stored: noise 0.003, speech 0.10 -> threshold 0.018 (6x the noise).
    # A quieter measurement of the same voice must lower it, or the VAD goes deaf.
    values = {"noise_floor_rms": 0.003, "speech_level_rms": 0.03, "vad_threshold": 0.018}
    assert derive(values, fresh=frozenset({"speech_level_rms"}))["vad_threshold"] == 0.012


def test_a_fresh_residual_moves_the_door():
    values = {"echo_residual_rms": 0.02, "barge_in_door": 0.04}
    assert "barge_in_door" not in derive(values, fresh=frozenset({"speech_level_rms"}))
    assert derive(values, fresh=frozenset({"echo_residual_rms"}))["barge_in_door"] == pytest.approx(
        0.02 * DOOR_RESIDUAL_MARGIN
    )


def test_echo_path_follows_the_same_refresh_rule():
    values = {"noise_floor_rms": 0.001, "speech_level_rms": 0.05, "echo_path": True}
    assert "echo_path" not in derive(values, fresh=frozenset({"playback_buffer_ms"}))
    assert derive(values, fresh=frozenset({"noise_floor_rms"}))["echo_path"] is True


def test_an_unreadable_calibration_file_is_ignored_and_rewritten(tmp_path):
    path = tmp_path / "calibration.toml"
    path.write_text("this is not toml", encoding="utf-8")
    assert load_calibration(path) == {}
    write_values({"delay_ms": 900}, tmp_path)
    assert load_calibration(path)["delay_ms"] == 900


def test_a_table_in_the_file_is_not_written_back(tmp_path):
    path = write_values({"delay_ms": 900, "hand_added": {"a": 1}}, tmp_path)
    assert "hand_added" not in path.read_text(encoding="utf-8")


def test_a_silent_room_has_no_echo_path():
    derived = derive({"noise_floor_rms": 0.01, "speech_level_rms": 0.02, "echo_erle_db": 1.0})
    assert derived["echo_path"] is False
    # No echo to cancel means listening freely, whatever the ERLE says.
    assert derived["barge_in"] == "aec"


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
        'schema_version = 1\nvad_threshold = 0.012\ndelay_ms = 1234\n'
        'barge_in = "door"\necho_residual_rms = 0.035\nbarge_in_door = 0.07\n',
        encoding="utf-8",
    )
    cfg = config_module.load(tmp_path / "mind.toml")
    assert cfg.audio.vad_threshold == 0.012
    assert cfg.audio.aec_delay_ms == 1234
    assert cfg.barge_in == "door"
    assert cfg.barge_in_door == pytest.approx(0.07)
    assert cfg.echo_residual_rms == pytest.approx(0.035)


# T-AUD-32
def test_door_without_a_usable_threshold_falls_back_to_half_duplex(tmp_path, caplog):
    for value in ('', 'barge_in_door = 0\n', 'barge_in_door = -0.1\n', 'barge_in_door = inf\n',
                  'barge_in_door = "loud"\n', 'barge_in_door = true\n'):
        mind = _write_minimal_config(tmp_path)
        data = tmp_path / ".mind"
        data.mkdir(exist_ok=True)
        (data / "calibration.toml").write_text(
            'schema_version = 1\nbarge_in = "door"\n' + value, encoding="utf-8"
        )
        with caplog.at_level("WARNING"):
            cfg = config_module.load(mind)
        assert cfg.barge_in == "half-duplex", value
        assert cfg.barge_in_door == 0.0, value
        assert "without barge_in_door" in caplog.text, value
        caplog.clear()


# T-AUD-33
def test_door_written_before_the_residual_falls_back_to_half_duplex(tmp_path, caplog):
    """An older file has a threshold but no residual; the gate cannot judge it."""
    mind = _write_minimal_config(tmp_path)
    data = tmp_path / ".mind"
    data.mkdir(exist_ok=True)
    (data / "calibration.toml").write_text(
        'schema_version = 1\nbarge_in = "door"\nbarge_in_door = 0.16\n',
        encoding="utf-8",
    )
    with caplog.at_level("WARNING"):
        cfg = config_module.load(mind)
    assert cfg.barge_in == "half-duplex"
    assert "without echo_residual_rms" in caplog.text
    assert cfg.echo_residual_rms == 0.0


def test_a_removed_mode_falls_back_to_half_duplex(tmp_path, caplog):
    mind = _write_minimal_config(tmp_path)
    data = tmp_path / ".mind"
    data.mkdir()
    (data / "calibration.toml").write_text(
        'schema_version = 1\nbarge_in = "transcript"\n', encoding="utf-8"
    )
    with caplog.at_level("WARNING"):
        cfg = config_module.load(mind)
    assert cfg.barge_in == "half-duplex"
    assert "transcript" in caplog.text


def test_a_dead_mode_in_the_file_is_rewritten_by_any_step():
    values = {
        "noise_floor_rms": 0.001,
        "speech_level_rms": 0.04,
        "echo_erle_db": 1.7,
        "barge_in": "transcript",
    }
    # Nothing measured this run, but the mode is not one this build knows.
    assert derive(values, fresh=frozenset({"playback_buffer_ms"}))["barge_in"] == "door"


def _write_minimal_config(tmp_path):
    mind = tmp_path / "mind.toml"
    mind.write_text(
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
""",
        encoding="utf-8",
    )
    return mind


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


def test_the_stored_delay_leaves_out_the_measurement_lead(tmp_path):
    """The capture starts LEAD_SECONDS before the stimulus; that is not the session's delay."""
    import numpy as np

    from mind.audio.calibrate import LEAD_SECONDS, Ports, live_delay_samples, measure_echo
    from mind.audio.wavfile import write_wav

    rate = 16000
    t = np.arange(int(1.5 * rate)) / rate
    far = ((0.6 * np.sin(2 * np.pi * 190 * t) + 0.3 * np.sin(2 * np.pi * 640 * t)) * (np.sin(2 * np.pi * 2.2 * t) > -0.3)).astype(np.float32)
    path = tmp_path / "stimulus.wav"
    write_wav(path, [float(v) for v in far], rate)

    air = 0.2
    near = np.concatenate([np.zeros(int((LEAD_SECONDS + air) * rate)), far, np.zeros(rate // 2)]).astype(np.float32)
    ports = Ports(
        capture=lambda seconds: np.zeros(rate, dtype=np.float32),
        play_and_capture=lambda stimulus: near,
        open_speaker=lambda: (_ for _ in ()).throw(AssertionError("measure_echo must not open a player")),
    )

    measured = measure_echo(path, ports)
    assert 160 <= measured["delay_ms"] <= 240, measured["delay_ms"]
    # The residual and the ERLE come from one canceller run over one window:
    # residual = near / 10^(ERLE/20), within the rounding of both numbers.
    expected = measured["speech_level_rms"] / 10 ** (measured["echo_erle_db"] / 20)
    assert measured["echo_residual_rms"] == pytest.approx(expected, rel=0.01)
    assert live_delay_samples(int(0.5 * rate)) == 0, "a peak inside the lead cannot produce a negative delay"
