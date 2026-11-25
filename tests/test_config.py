from __future__ import annotations

import os

import pytest

from mind.core import config as config_module

BASE = """\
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
"""


def write(tmp_path, body: str):
    path = tmp_path / "mind.toml"
    path.write_text(body, encoding="utf-8")
    return path


def test_unknown_key_is_rejected(tmp_path):
    path = write(tmp_path, BASE.replace("[daemon]\n", "[daemon]\nbogus = 1\n"))
    with pytest.raises(config_module.ConfigError) as exc:
        config_module.load(path)
    assert exc.value.code == "ERR-CFG-003"
    assert exc.value.field == "daemon.bogus"


def test_missing_file(tmp_path):
    with pytest.raises(config_module.ConfigError) as exc:
        config_module.load(tmp_path / "nope.toml")
    assert exc.value.code == "ERR-CFG-001"


def test_last_rule_wins(tmp_path):
    body = BASE + '\n[permissions.rules]\n"t.fs_*" = "allow"\n"t.fs_read" = "deny"\n'
    cfg = config_module.load(write(tmp_path, body))
    assert cfg.decision_for("t", "fs_read", {}).action == "deny"
    assert cfg.decision_for("t", "fs_list", {}).action == "allow"


def test_unlisted_tool_is_denied(tmp_path):
    cfg = config_module.load(write(tmp_path, BASE))
    assert cfg.decision_for("s", "x", {}).action == "deny"


def test_env_expansion(tmp_path, monkeypatch):
    monkeypatch.setenv("MIND_TEST_ROOT", str(tmp_path))
    body = BASE.replace('[daemon]', '[daemon]\nsocket_path = "${MIND_TEST_ROOT}/s.sock"')
    cfg = config_module.load(write(tmp_path, body))
    assert str(cfg.socket_path) == os.path.join(str(tmp_path), "s.sock")


def test_empty_env_var_fails(tmp_path, monkeypatch):
    monkeypatch.delenv("MIND_ABSENT", raising=False)
    body = BASE.replace('[daemon]', '[daemon]\nsocket_path = "${MIND_ABSENT}/s.sock"')
    with pytest.raises(config_module.ConfigError) as exc:
        config_module.load(write(tmp_path, body))
    assert exc.value.code == "ERR-CFG-005"


def test_threshold_order(tmp_path):
    body = BASE.replace("ack_threshold_ms = 100", "ack_threshold_ms = 5000")
    with pytest.raises(config_module.ConfigError):
        config_module.load(write(tmp_path, body))


def test_data_dir_is_relative_to_config(tmp_path):
    cfg = config_module.load(write(tmp_path, BASE))
    assert cfg.data_dir == tmp_path / ".mind"


def test_socket_defaults_to_runtime_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    cfg = config_module.load(write(tmp_path, BASE))
    assert cfg.socket_path.parent == tmp_path / "run"
    assert cfg.socket_path.name.startswith("mind-")


def test_invalid_action(tmp_path):
    body = BASE + '\n[permissions.rules]\n"t.x" = "maybe"\n'
    with pytest.raises(config_module.ConfigError) as exc:
        config_module.load(write(tmp_path, body))
    assert exc.value.code == "ERR-CFG-007"


def test_reports_default_max_chars(tmp_path):
    cfg = config_module.load(write(tmp_path, BASE))
    assert cfg.reports.max_chars == 4096


def test_reports_max_chars_is_parsed(tmp_path):
    body = BASE + "\n[reports]\nmax_chars = 8192\n"
    cfg = config_module.load(write(tmp_path, body))
    assert cfg.reports.max_chars == 8192


@pytest.mark.parametrize("max_chars", [512, 100000])
def test_reports_max_chars_out_of_range(tmp_path, max_chars):
    body = BASE + f"\n[reports]\nmax_chars = {max_chars}\n"
    with pytest.raises(config_module.ConfigError) as exc:
        config_module.load(write(tmp_path, body))
    assert exc.value.code == "ERR-CFG-004"
    assert exc.value.field == "reports.max_chars"


def test_reports_unknown_key_is_rejected(tmp_path):
    body = BASE + "\n[reports]\nbogus = 1\n"
    with pytest.raises(config_module.ConfigError) as exc:
        config_module.load(write(tmp_path, body))
    assert exc.value.code == "ERR-CFG-003"
    assert exc.value.field == "reports.bogus"


# T-CFG-10
def test_report_hold_max_ms_zero_loads(tmp_path):
    body = BASE.replace("progress_interval_ms = 300", "progress_interval_ms = 300\nreport_hold_max_ms = 0")
    cfg = config_module.load(write(tmp_path, body))
    assert cfg.narration.report_hold_max_ms == 0


# T-CFG-11
@pytest.mark.parametrize("value", ["-1", '"5000"'])
def test_report_hold_max_ms_must_be_a_non_negative_integer(tmp_path, value):
    body = BASE.replace(
        "progress_interval_ms = 300", f"progress_interval_ms = 300\nreport_hold_max_ms = {value}"
    )
    with pytest.raises(config_module.ConfigError) as exc:
        config_module.load(write(tmp_path, body))
    assert exc.value.code == "ERR-CFG-004"
    assert exc.value.field == "narration.report_hold_max_ms"
