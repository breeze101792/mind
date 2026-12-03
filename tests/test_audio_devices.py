"""Backend selection and `mind-audio devices` (ADR-0023, REQ-VOICE-027).

The platform is a module constant, so both directions are testable on either
host: naming the other platform's backend must be refused, and the listing must
print what the fake backend returns without opening a device.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mind.audio import app
from mind.audio import player as port
from mind.core import config

CONFIG = """\
schema_version = 1
[daemon]
data_dir = ".mind"
[llm]
provider = "mock"
model = "mock"
[permissions]
default = "deny"
[audio]
enabled = true
player = "{player}"
"""


def _load(tmp_path: Path, player: str):
    path = tmp_path / f"mind-{player or 'auto'}.toml"
    path.write_text(CONFIG.format(player=player), encoding="utf-8")
    return config.load(path)


# T-AUD-107
@pytest.mark.parametrize("platform_player, missing", [("alsa", "miniaudio"), ("miniaudio", "alsa")])
def test_the_other_platforms_backend_is_refused_at_load(monkeypatch, tmp_path, platform_player, missing):
    monkeypatch.setattr(config, "PLATFORM_PLAYER", platform_player)
    with pytest.raises(config.ConfigError) as info:
        _load(tmp_path, missing)
    assert info.value.code == "ERR-CFG-004"
    assert info.value.field == "audio.player", "the message names the key"
    assert missing in info.value.reason
    assert "not available on this platform" in info.value.reason


def test_a_name_outside_the_choice_list_is_refused(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "PLATFORM_PLAYER", "alsa")
    with pytest.raises(config.ConfigError) as info:
        _load(tmp_path, "pulseaudio")
    assert info.value.code == "ERR-CFG-004"
    assert info.value.field == "audio.player"


def test_auto_and_this_platforms_backend_are_accepted(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "PLATFORM_PLAYER", "alsa")
    assert _load(tmp_path, "auto").audio.player == "auto"
    assert _load(tmp_path, "alsa").audio.player == "alsa"


def test_select_backend_reads_the_platform_at_call_time(monkeypatch):
    """One rule: `player` asks `config`, so there is no second platform table to drift."""
    monkeypatch.setattr(config, "PLATFORM_PLAYER", "alsa")
    assert port.select_backend("auto") == "alsa"
    assert port.select_backend("alsa") == "alsa"
    with pytest.raises(config.ConfigError) as info:
        port.select_backend("miniaudio")
    assert info.value.field == "audio.player"


# T-AUD-108
def test_devices_prints_every_device_and_marks_the_default(cfg, monkeypatch, capsys):
    outputs = [port.DeviceInfo(kind="output", index=0, name="Speakers", default=True)]
    inputs = [
        port.DeviceInfo(kind="input", index=0, name="Headset Mic", default=False),
        port.DeviceInfo(kind="input", index=1, name="Built-in Mic", default=True),
    ]
    monkeypatch.setattr(port, "list_devices", lambda backend: (outputs, inputs))

    assert app._devices(cfg) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        "output 0: Speakers (default)",
        "input 0: Headset Mic",
        "input 1: Built-in Mic (default)",
    ]


def test_devices_says_so_when_the_backend_reports_nothing(cfg, monkeypatch, capsys):
    monkeypatch.setattr(port, "list_devices", lambda backend: ([], []))

    assert app._devices(cfg) == 1
    err = capsys.readouterr().err
    assert "no audio devices" in err
    assert port.select_backend(cfg.audio.player) in err, "the message names the backend it asked"


def test_devices_reports_a_backend_failure_without_a_traceback(cfg, monkeypatch, capsys):
    def boom(backend):
        raise OSError("cannot init the miniaudio context")

    monkeypatch.setattr(port, "list_devices", boom)

    assert app._devices(cfg) == 1
    err = capsys.readouterr().err
    assert "ERR-AUD-001" in err
    assert "cannot init" in err


# ERR-AUD-001: the probe names the backend and the device, not a traceback.
def test_the_probe_names_the_backend_and_the_device(cfg, monkeypatch):
    def refuse(*args, **kwargs):
        raise OSError("device busy")

    monkeypatch.setattr(app, "_open_player", refuse)

    message = app._probe_audio(cfg, speaker=True, capture=False)

    assert message is not None
    assert port.select_backend(cfg.audio.player) in message, "the backend is named"
    assert (cfg.audio.output_device or "default") in message, "the device is named"
    assert "device busy" in message, "the cause is named"


def test_the_probe_reports_a_capture_failure(cfg, monkeypatch):
    def refuse(**kwargs):
        raise OSError("no microphone")

    monkeypatch.setattr(app, "open_capture", refuse)

    message = app._probe_audio(cfg, speaker=False, capture=True)

    assert message is not None
    assert "input device" in message
    assert "no microphone" in message


def test_a_failed_probe_ends_the_session_with_a_message(cfg, monkeypatch, capsys):
    monkeypatch.setattr(app, "_probe_audio", lambda cfg, **kwargs: "cannot open the miniaudio input device")

    assert app._session(cfg) == 1
    err = capsys.readouterr().err
    assert "ERR-AUD-001" in err
    assert "cannot open the miniaudio input device" in err
