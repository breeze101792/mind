"""Starting, stopping and restarting the daemon: the pid file is the only handle."""

from __future__ import annotations

import dataclasses
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from mind.__main__ import _status
from mind.daemon import main as daemon_main

FAKE_DAEMON = ["bash", "-c", "exec -a mind sleep 30"]
FOREIGN_ARGV = ["sleep", "30"]
MIND_ARGV = ["mind", "daemon"]
NAME_WAIT_S = 2.0
STOPPED_WAIT_S = 5.0
FAKE_PS_MODE = 0o755
CLI_EXIT_FAILURE = 1
CLI_SOCKET = "daemon.sock"

# The CLI loads a real config, so the socket path must live in tmp_path rather
# than the shared runtime directory.
CLI_CONFIG = """\
schema_version = 1

[daemon]
socket_path = "{socket}"

[llm]
provider = "mock"
model = "mock"
"""

# A fake `ps` replaces the platform reader at the source: the macOS reader runs
# the ps on PATH, so the end-to-end test drives the whole reader, not a stub.
FAKE_PS_SCRIPT = """\
#!/bin/sh
{body}
"""


def _spawn(argv: list[str]) -> subprocess.Popen[bytes]:
    """A stand-in daemon: `exec -a mind` renames it to mind once the exec happens."""
    proc = subprocess.Popen(argv, start_new_session=True)
    threading.Thread(target=proc.wait, daemon=True).start()
    return proc


def _wait_for_name(proc: subprocess.Popen[bytes]) -> None:
    """Bash has not exec'd yet when Popen returns; the name must turn into mind first."""
    deadline = time.monotonic() + NAME_WAIT_S
    while time.monotonic() < deadline:
        if daemon_main._is_daemon_process(proc.pid) is True:
            return
        time.sleep(0.01)
    raise AssertionError(f"pid {proc.pid} never looked like mind")


def _with_socket(cfg, tmp_path):
    return dataclasses.replace(cfg, socket_path=tmp_path / CLI_SOCKET)


def _dead_pid() -> int:
    proc = subprocess.Popen(["true"])
    proc.wait()
    return proc.pid


def _stub_argv(monkeypatch, argv: list[str] | None) -> None:
    """Stand in for the platform reader with what a fake `ps` line would parse to."""
    monkeypatch.setattr(daemon_main, "_read_argv", lambda pid: argv)


def _fake_ps(tmp_path, body: str) -> str:
    """Install a `ps` that answers with `body`, and return the PATH to prepend."""
    directory = tmp_path / "bin"
    directory.mkdir(exist_ok=True)
    script = directory / "ps"
    script.write_text(FAKE_PS_SCRIPT.format(body=body), encoding="utf-8")
    script.chmod(FAKE_PS_MODE)
    return f"{directory}{os.pathsep}{os.environ['PATH']}"


def _run_stop_cli(config_path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "mind", "--config", str(config_path), "daemon", "--stop"],
        capture_output=True,
        text=True,
        check=False,
    )


def test_stop_without_a_pid_file_is_a_no_op(cfg, tmp_path):
    assert daemon_main.stop(_with_socket(cfg, tmp_path)) == "daemon is not running"


def test_stop_terminates_the_recorded_daemon(cfg, tmp_path):
    stopped = _with_socket(cfg, tmp_path)
    proc = _spawn(FAKE_DAEMON)
    _wait_for_name(proc)
    try:
        daemon_main.pid_file(stopped).write_text(str(proc.pid), encoding="utf-8")
        assert daemon_main.stop(stopped) == f"stopped daemon {proc.pid}"
        assert proc.poll() is not None
        assert daemon_main.running_pid(stopped) is None
    finally:
        proc.kill()


def test_stop_reports_a_stale_pid_file(cfg, tmp_path):
    stopped = _with_socket(cfg, tmp_path)
    daemon_main.pid_file(stopped).write_text(str(_dead_pid()), encoding="utf-8")
    assert daemon_main.stop(stopped) == "daemon is not running"


def test_stop_refuses_a_pid_that_is_not_the_daemon(cfg, tmp_path):
    stopped = _with_socket(cfg, tmp_path)
    proc = _spawn(FOREIGN_ARGV)
    try:
        daemon_main.pid_file(stopped).write_text(str(proc.pid), encoding="utf-8")
        with pytest.raises(SystemExit, match="is not mind"):
            daemon_main.stop(stopped)
        assert proc.poll() is None, "an unrelated process must not be signalled"
    finally:
        proc.kill()


def test_stop_refuses_a_live_socket_without_a_pid_file(cfg, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # AF_UNIX allows 104 bytes; tmp_path is longer
    stopped = dataclasses.replace(cfg, socket_path=Path(CLI_SOCKET))
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        listener.bind(CLI_SOCKET)
        listener.listen(1)
        with pytest.raises(SystemExit, match="is served but"):
            daemon_main.stop(stopped)
    finally:
        listener.close()


def test_stop_waits_for_the_process_to_exit(cfg, tmp_path):
    stopped = _with_socket(cfg, tmp_path)
    proc = _spawn(FAKE_DAEMON)
    _wait_for_name(proc)
    try:
        daemon_main.pid_file(stopped).write_text(str(proc.pid), encoding="utf-8")
        started = time.monotonic()
        daemon_main.stop(stopped)
        assert time.monotonic() - started < STOPPED_WAIT_S
        assert proc.poll() is not None
    finally:
        proc.kill()


def test_status_prints_the_recorded_pid(cfg, tmp_path, capsys):
    running = _with_socket(cfg, tmp_path)
    proc = _spawn(FAKE_DAEMON)
    _wait_for_name(proc)
    try:
        daemon_main.pid_file(running).write_text(str(proc.pid), encoding="utf-8")
        assert _status(running) == 0
        assert f"pid         {proc.pid}" in capsys.readouterr().out
    finally:
        proc.kill()


def test_status_says_not_running_without_a_pid(cfg, tmp_path, capsys):
    assert _status(_with_socket(cfg, tmp_path)) == 0
    assert "(not running)" in capsys.readouterr().out


def test_status_prints_a_live_pid_it_cannot_verify(cfg, tmp_path, monkeypatch, capsys):
    """An unreadable command line is not 'not running': the pid is real and shown."""
    running = _with_socket(cfg, tmp_path)
    daemon_main.pid_file(running).write_text(str(os.getpid()), encoding="utf-8")
    monkeypatch.setattr(daemon_main, "_is_daemon_process", lambda pid: None)

    assert _status(running) == 0
    assert f"pid         {os.getpid()} (cannot verify)" in capsys.readouterr().out


def test_status_prints_a_live_pid_that_is_not_mind(cfg, tmp_path, monkeypatch, capsys):
    running = _with_socket(cfg, tmp_path)
    daemon_main.pid_file(running).write_text(str(os.getpid()), encoding="utf-8")
    monkeypatch.setattr(daemon_main, "_is_daemon_process", lambda pid: False)

    assert _status(running) == 0
    assert f"pid         {os.getpid()} (not mind)" in capsys.readouterr().out


def test_argv_predicate_rejects_bash_before_it_execs():
    """T-DMN-11: `exec -a mind` only renames the process once the exec has happened."""
    assert daemon_main._looks_like_mind(FAKE_DAEMON) is False
    assert daemon_main._looks_like_mind(["mind", "30"]) is True
    assert daemon_main._looks_like_mind(["/opt/mind/bin/mind", "daemon"]) is True
    assert daemon_main._looks_like_mind(["/usr/bin/python3.12", "-m", "mind", "daemon"]) is True


def test_argv_predicate_accepts_the_console_script():
    """A shebang script runs as `python /path/mind ...`: the script lands in argv[1]."""
    assert daemon_main._looks_like_mind(["python", "/opt/x/bin/mind", "daemon"]) is True
    assert daemon_main._looks_like_mind(["/venv/bin/python", "/venv/bin/mind", "daemon"]) is True
    assert daemon_main._looks_like_mind(["/usr/bin/python3.12", "/x/mind", "daemon"]) is True
    assert daemon_main._looks_like_mind(FAKE_DAEMON) is False


def test_argv_predicate_rejects_a_mind_word_after_a_non_interpreter():
    """`grep mind` and `vim mind` put the same word where a shebang script would."""
    assert daemon_main._looks_like_mind(["grep", "mind"]) is False
    assert daemon_main._looks_like_mind(["vim", "mind", "notes.md"]) is False
    assert daemon_main._looks_like_mind(["python-config", "/x/mind"]) is False
    assert daemon_main._looks_like_mind(["/usr/bin/python3", "/x/mind", "daemon"]) is True


def test_stop_signals_a_pid_whose_argv_is_mind(cfg, tmp_path, monkeypatch):
    """T-SYS-18 ①: the reader names mind, so SIGTERM must reach that pid."""
    stopped = _with_socket(cfg, tmp_path)
    proc = _spawn(FOREIGN_ARGV)
    try:
        _stub_argv(monkeypatch, MIND_ARGV)
        daemon_main.pid_file(stopped).write_text(str(proc.pid), encoding="utf-8")
        assert daemon_main.stop(stopped) == f"stopped daemon {proc.pid}"
        assert proc.poll() is not None
    finally:
        proc.kill()


def test_stop_refuses_a_pid_whose_argv_is_another_process(cfg, tmp_path, monkeypatch):
    """T-SYS-18 ②: the reader names another process; refuse without a signal."""
    stopped = _with_socket(cfg, tmp_path)
    proc = _spawn(["sleep", "30"])
    try:
        _stub_argv(monkeypatch, FOREIGN_ARGV)
        daemon_main.pid_file(stopped).write_text(str(proc.pid), encoding="utf-8")
        with pytest.raises(SystemExit, match="is not mind"):
            daemon_main.stop(stopped)
        assert proc.poll() is None, "an unrelated process must not be signalled"
    finally:
        proc.kill()


def test_stop_refuses_when_the_command_line_cannot_be_read(cfg, tmp_path, monkeypatch):
    """T-SYS-18 ③: no name means unverified, which must not fail open into a signal."""
    stopped = _with_socket(cfg, tmp_path)
    proc = _spawn(["sleep", "30"])
    try:
        _stub_argv(monkeypatch, None)
        daemon_main.pid_file(stopped).write_text(str(proc.pid), encoding="utf-8")
        with pytest.raises(SystemExit, match="cannot verify"):
            daemon_main.stop(stopped)
        assert proc.poll() is None, "an unverified pid must not be signalled"
        assert daemon_main.running_pid(stopped) is None
    finally:
        proc.kill()


def test_ps_reader_splits_the_line_and_gives_up_on_empty_output(monkeypatch):
    """The macOS reader: `ps` prints one whitespace-separated line; empty is unreadable."""
    monkeypatch.setattr(daemon_main, "_ps_command", lambda pid: "mind  daemon\n")
    assert daemon_main._read_argv_ps(4242) == ["mind", "daemon"]
    monkeypatch.setattr(daemon_main, "_ps_command", lambda pid: None)
    assert daemon_main._read_argv_ps(4242) is None


@pytest.mark.skipif(sys.platform.startswith("linux"), reason="the /proc reader ignores ps")
@pytest.mark.parametrize(
    ("ps_body", "signals", "expected"),
    [
        ('echo "mind 30"', True, "stopped daemon"),
        ('echo "sleep 30"', False, "is not mind"),
        ("exit 0", False, "cannot verify"),
        ("exit 1", False, "cannot verify"),
    ],
)
def test_stop_command_on_fake_ps_output(tmp_path, monkeypatch, ps_body, signals, expected):
    """T-SYS-18: the CLI must refuse on unverified identity, and exit 1 when it does."""
    socket_path = tmp_path / CLI_SOCKET
    config = tmp_path / "mind.toml"
    config.write_text(CLI_CONFIG.format(socket=socket_path), encoding="utf-8")
    monkeypatch.setenv("PATH", _fake_ps(tmp_path, ps_body))
    proc = _spawn(["sleep", "30"])
    try:
        Path(f"{socket_path}.pid").write_text(str(proc.pid), encoding="utf-8")
        result = _run_stop_cli(config)
        assert result.returncode == (0 if signals else CLI_EXIT_FAILURE)
        if signals:
            assert expected in result.stdout
            assert proc.poll() is not None
        else:
            assert expected in result.stderr
            assert proc.poll() is None
    finally:
        proc.kill()
