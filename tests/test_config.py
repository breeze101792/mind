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


def test_the_offline_engine_rejects_another_sample_rate(tmp_path):
    body = BASE + '\n[audio]\nasr_engine = "qwen3"\nsample_rate = 48000\n'
    with pytest.raises(config_module.ConfigError) as exc:
        config_module.load(write(tmp_path, body))
    assert exc.value.code == "ERR-CFG-007"
    assert exc.value.field == "audio.sample_rate"


def test_the_offline_engine_defaults_to_sixteen_kilohertz(tmp_path):
    body = BASE + '\n[audio]\nasr_engine = "qwen3"\n'
    cfg = config_module.load(write(tmp_path, body))
    assert cfg.audio.sample_rate == 16000
    assert cfg.audio.asr_max_utterance_s == 30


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


# T-CTX-03 / ADR-0022: every rejected `[context]` value


def with_sections(tmp_path, context: str, llm: str = ""):
    body = BASE.replace(
        'model = "mock"',
        'model = "mock"\ncontext_budget_tokens = 24000\ncompletion_reserve_tokens = 1024',
    )
    if llm:
        body = body.replace("completion_reserve_tokens = 1024", llm)
    body += "\n[context]\n" + context
    return write(tmp_path, body)


@pytest.mark.parametrize(
    "context,field",
    [
        ("resume_below = 0.0", "context.resume_below"),
        ("compress_at = 0.80\nresume_below = 0.80", "context.compress_at"),
        ("compress_at = 1.2", "context.compress_at"),
        ("compress_first_token_ms = 30000\nsummary_timeout_ms = 30000", "context.compress_first_token_ms"),
        ("fidelity_min = 1.5", "context.fidelity_min"),
        ("fidelity_min = -0.1", "context.fidelity_min"),
        ("memory_ops_max = -1", "context.memory_ops_max"),
        ("min_compress_turns = 0", "context.min_compress_turns"),
        ("min_recent_turns = 0", "context.min_recent_turns"),
        ("summary_max_tokens = 0", "context.summary_max_tokens"),
        ("max_attempts_per_span = 0", "context.max_attempts_per_span"),
        ("max_span_bytes = 0", "context.max_span_bytes"),
        ("max_compress_tokens = 0", "context.max_compress_tokens"),
    ],
)
def test_context_rejects_each_invalid_key(tmp_path, context, field):
    path = with_sections(tmp_path, context)
    with pytest.raises(config_module.ConfigError) as exc:
        config_module.load(path)
    assert exc.value.code == "ERR-CFG-004"
    assert exc.value.field == field


def test_context_unknown_key_is_rejected(tmp_path):
    path = with_sections(tmp_path, "bogus = 1")
    with pytest.raises(config_module.ConfigError) as exc:
        config_module.load(path)
    assert exc.value.code == "ERR-CFG-003"
    assert exc.value.field == "context.bogus"


@pytest.mark.parametrize(
    "context,field",
    [
        ('compress_at = "high"', "context.compress_at"),
        ("min_recent_turns = true", "context.min_recent_turns"),
    ],
)
def test_context_rejects_the_wrong_type(tmp_path, context, field):
    path = with_sections(tmp_path, context)
    with pytest.raises(config_module.ConfigError) as exc:
        config_module.load(path)
    assert exc.value.code == "ERR-CFG-004"
    assert exc.value.field == field


def test_completion_reserve_must_be_below_the_context_budget(tmp_path):
    path = with_sections(tmp_path, "", llm="completion_reserve_tokens = 24000")
    with pytest.raises(config_module.ConfigError) as exc:
        config_module.load(path)
    assert exc.value.code == "ERR-CFG-004"
    assert exc.value.field == "llm.completion_reserve_tokens"
