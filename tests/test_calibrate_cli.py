"""`mind-audio calibrate`: which steps run, what they may overwrite, what is said.

No audio and no TTS: every measurement is replaced here. What is locked down is
the plumbing a regression would break quietly — the step split, the rule that a
run only rewrites the fields it measured, and the lines the user reads.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from mind.audio import app, calibrate
from mind.core import config


@pytest.fixture
def cfg(tmp_path):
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
""",
        encoding="utf-8",
    )
    return config.load(tmp_path / "mind.toml")


@pytest.fixture
def measured(monkeypatch, tmp_path):
    """Replace every measurement; records which ones were asked for."""
    calls: list[str] = []

    def noise(ports=None):
        calls.append("noise")
        return {"noise_floor_rms": 0.001}

    def echo(stimulus, ports=None):
        calls.append("echo")
        return {
            "delay_ms": 1200,
            "speech_level_rms": 0.04,
            "echo_residual_rms": 0.01,
            "echo_erle_db": 1.7,
        }

    def buffer(ports=None):
        calls.append("buffer")
        return {"playback_buffer_ms": 1900}

    monkeypatch.setattr(calibrate, "measure_noise", noise)
    monkeypatch.setattr(calibrate, "measure_echo", echo)
    monkeypatch.setattr(calibrate, "measure_buffer", buffer)
    monkeypatch.setattr(
        calibrate, "build_stimulus", lambda tts, out, **kwargs: tmp_path / "stimulus.wav"
    )
    monkeypatch.setattr(app, "_probe_audio", lambda cfg, **kwargs: None)
    monkeypatch.setattr(app, "_tts", lambda loaded: object())
    return calls


# CAL-01
def test_all_three_steps_run_by_default_and_report_their_number(cfg, measured, capsys):
    assert app._calibrate(cfg, yes=True, dry_run=False, steps=[]) == 0

    out = capsys.readouterr().out
    assert "[1/3 noise]" in out
    assert "[2/3 echo]" in out
    assert "[3/3 buffer]" in out
    assert measured == ["noise", "echo", "buffer"]

    written = calibrate.load_calibration(calibrate.calibration_path(cfg.data_dir))
    assert written["noise_floor_rms"] == pytest.approx(0.001)
    assert written["delay_ms"] == 1200
    assert written["playback_buffer_ms"] == 1900
    assert written["barge_in"] == "door"
    assert written["barge_in_door"] == pytest.approx(0.01 * calibrate.DOOR_RESIDUAL_MARGIN)


# CAL-02
def test_one_step_only_overwrites_the_fields_it_measured(cfg, measured, monkeypatch):
    calibrate.write_values(
        {
            "noise_floor_rms": 0.0005,
            "speech_level_rms": 0.05,
            "echo_erle_db": 20.0,
            "delay_ms": 900,
            "playback_buffer_ms": 1500,
            "barge_in": "aec",
        },
        cfg.data_dir,
    )
    monkeypatch.setattr(
        calibrate,
        "measure_echo",
        lambda stimulus, ports=None: {
            "delay_ms": 1200,
            "speech_level_rms": 0.04,
            "echo_residual_rms": 0.01,
            "echo_erle_db": 1.7,
        },
    )

    assert app._calibrate(cfg, yes=True, dry_run=False, steps=["2"]) == 0

    written = calibrate.load_calibration(calibrate.calibration_path(cfg.data_dir))
    assert written["delay_ms"] == 1200
    assert written["echo_erle_db"] == pytest.approx(1.7)
    assert written["noise_floor_rms"] == pytest.approx(0.0005), "step 2 must not touch the noise floor"
    assert written["playback_buffer_ms"] == 1500
    # The fresh ERLE decides the mode again, and the door follows the echo.
    assert written["barge_in"] == "door"
    assert written["barge_in_door"] == pytest.approx(0.01 * calibrate.DOOR_RESIDUAL_MARGIN)


# CAL-03
def test_a_dry_run_writes_nothing(cfg, measured):
    path = calibrate.calibration_path(cfg.data_dir)
    assert app._calibrate(cfg, yes=True, dry_run=True, steps=[]) == 0
    assert not path.exists()


# CAL-04
def test_a_dry_run_leaves_an_existing_file_untouched(cfg, measured):
    path = calibrate.write_values({"delay_ms": 900}, cfg.data_dir)
    before = path.read_bytes()
    assert app._calibrate(cfg, yes=True, dry_run=True, steps=[]) == 0
    assert path.read_bytes() == before


# CAL-05
def test_an_unknown_step_is_refused_before_anything_runs(cfg, measured, capsys):
    assert app._calibrate(cfg, yes=True, dry_run=False, steps=["9"]) == 2
    assert measured == []
    err = capsys.readouterr().err
    assert "unknown calibration step" in err
    assert "noise, echo, buffer" in err


# CAL-06
def test_missing_yes_refuses_before_measuring(cfg, measured, capsys):
    assert app._calibrate(cfg, yes=False, dry_run=False, steps=[]) == 2
    assert measured == []
    assert "Re-run with --yes" in capsys.readouterr().err


# CAL-07
def test_step_two_reports_the_door_and_the_derived_values(cfg, measured, capsys):
    calibrate.write_values({"noise_floor_rms": 0.001, "speech_level_rms": 0.05, "barge_in": "aec"}, cfg.data_dir)

    assert app._calibrate(cfg, yes=True, dry_run=False, steps=["2"]) == 0

    # Column padding is not the contract; the words are.
    out = " ".join(capsys.readouterr().out.split())
    door = 0.01 * calibrate.DOOR_RESIDUAL_MARGIN
    assert f"barge-in door: {door:.5f}" in out
    assert "echo residual: 0.01000" in out
    assert "barge-in mode : door (updated)" in out
    assert f"door threshold: {door:g} (updated)" in out


# CAL-08
def test_a_corrupt_file_is_replaced_instead_of_crashing(cfg, measured):
    path = calibrate.calibration_path(cfg.data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not toml at all", encoding="utf-8")

    assert app._calibrate(cfg, yes=True, dry_run=False, steps=["1"]) == 0
    assert calibrate.load_calibration(path)["noise_floor_rms"] == pytest.approx(0.001)


# CAL-10
def test_a_mode_that_needs_a_missing_input_is_reported_as_unknown(cfg, measured, capsys):
    # No noise floor anywhere: the echo path, and therefore the mode, cannot be decided.
    assert app._calibrate(cfg, yes=True, dry_run=False, steps=["2"]) == 0

    out = " ".join(capsys.readouterr().out.split())
    assert "barge-in mode : unknown; run steps 1 and 2" in out
    written = calibrate.load_calibration(calibrate.calibration_path(cfg.data_dir))
    assert "barge_in" not in written
    assert written["barge_in_door"] == pytest.approx(0.01 * calibrate.DOOR_RESIDUAL_MARGIN), (
        "the door only needs the measured residual"
    )


# CAL-11
def test_a_hand_judged_mode_survives_a_run_that_did_not_measure_the_echo(cfg, measured, capsys):
    # The file says half-duplex because a person decided that after hearing the
    # room; a stale 21 dB ERLE is still in it. Re-measuring the noise floor must
    # not flip the mode back to aec.
    calibrate.write_values(
        {"noise_floor_rms": 0.0005, "speech_level_rms": 0.05, "echo_erle_db": 21.0, "barge_in": "half-duplex"},
        cfg.data_dir,
    )

    assert app._calibrate(cfg, yes=True, dry_run=False, steps=["1"]) == 0

    written = calibrate.load_calibration(calibrate.calibration_path(cfg.data_dir))
    assert written["barge_in"] == "half-duplex"
    assert written["echo_erle_db"] == pytest.approx(21.0)
    out = " ".join(capsys.readouterr().out.split())
    assert "barge-in mode : half-duplex (kept from calibration.toml)" in out


# CAL-09
def test_step_numbers_and_names_select_the_same_step(cfg, measured):
    assert app._calibrate(cfg, yes=True, dry_run=True, steps=["echo"]) == 0
    assert measured == ["echo"]
    measured.clear()
    assert app._calibrate(cfg, yes=True, dry_run=True, steps=["2"]) == 0
    assert measured == ["echo"]


class _ProbePlayer:
    """A player that accepts everything at once, like a backend with no buffer."""

    rate = calibrate.PLAYBACK_RATE

    def __init__(self) -> None:
        self.written = 0
        self.closed = False
        self.error = None

    def write(self, samples, *, cancel=None, pause=None) -> int:
        self.written += len(samples)
        return len(samples)

    def abort(self) -> None:
        pass

    def close(self, drain: bool = True) -> None:
        self.closed = True

    def take_underrun(self) -> bool:
        return False


# CAL-12
def test_calibration_reads_and_plays_through_the_port(monkeypatch, tmp_path, capsys):
    calls: list[str] = []
    stimulus = tmp_path / "stimulus.wav"
    far = [0.0] * (calibrate.RATE // 2) + [0.4] * (calibrate.RATE // 2)
    calibrate.write_wav(stimulus, far, calibrate.RATE)
    player = _ProbePlayer()

    lead = int(calibrate.LEAD_SECONDS * calibrate.RATE)
    ports = calibrate.Ports(
        capture=lambda seconds: np.full(int(seconds * calibrate.RATE), 0.01, dtype=np.float32),
        # Faithful to the port contract: the capture starts `LEAD_SECONDS`
        # before the stimulus. The stored delay must leave that lead out.
        play_and_capture=lambda path: np.asarray(
            [0.0] * (lead + calibrate.RATE // 10) + far, dtype=np.float32
        ),
        open_speaker=lambda: calls.append("speaker") or player,
    )

    def no_shell(*args, **kwargs):
        raise AssertionError("calibration must not spawn a player or a recorder")

    monkeypatch.setattr(calibrate.subprocess, "run", no_shell)
    monkeypatch.setattr(calibrate.subprocess, "Popen", no_shell)

    values = {}
    values.update(calibrate.measure_noise(ports))
    values.update(calibrate.measure_echo(stimulus, ports))
    values.update(calibrate.measure_buffer(ports))

    assert calls == ["speaker"], "the buffer step opens the port's player"
    assert player.written == int(calibrate.PLAYBACK_RATE * calibrate.PLAYBACK_PROBE_SECONDS)
    assert player.closed
    assert values["delay_ms"] == pytest.approx(100, abs=2), "the port's own delay is enough"
    assert values["noise_floor_rms"] == pytest.approx(0.01, abs=0.001)
    assert values["playback_buffer_ms"] > 0

    written = calibrate.load_calibration(
        calibrate.write_values(values, tmp_path / "data")
    )
    assert written["playback_buffer_ms"] == values["playback_buffer_ms"]

