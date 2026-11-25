"""Starting, stopping and restarting the daemon: the pid file is the only handle."""

from __future__ import annotations

import dataclasses
import socket
import subprocess
import threading
import time

import pytest

from mind.__main__ import _status
from mind.daemon import main as daemon_main

FAKE_DAEMON = ["bash", "-c", "exec -a mind sleep 30"]


def _spawn(argv: list[str]) -> subprocess.Popen[bytes]:
    """A stand-in daemon: `exec -a mind` makes /proc/<pid>/cmdline look like ours."""
    proc = subprocess.Popen(argv, start_new_session=True)
    threading.Thread(target=proc.wait, daemon=True).start()
    return proc


def _wait_for_name(proc: subprocess.Popen[bytes]) -> None:
    """Bash has not exec'd yet when Popen returns; the cmdline must name mind first."""
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if daemon_main._is_daemon_process(proc.pid):
            return
        time.sleep(0.01)
    raise AssertionError(f"pid {proc.pid} never looked like mind")


def _with_socket(cfg, tmp_path):
    return dataclasses.replace(cfg, socket_path=tmp_path / "daemon.sock")


def _dead_pid() -> int:
    proc = subprocess.Popen(["true"])
    proc.wait()
    return proc.pid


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
    proc = _spawn(["sleep", "30"])
    try:
        daemon_main.pid_file(stopped).write_text(str(proc.pid), encoding="utf-8")
        with pytest.raises(SystemExit, match="is not mind"):
            daemon_main.stop(stopped)
        assert proc.poll() is None, "an unrelated process must not be signalled"
    finally:
        proc.kill()


def test_stop_refuses_a_live_socket_without_a_pid_file(cfg, tmp_path):
    stopped = _with_socket(cfg, tmp_path)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        listener.bind(str(stopped.socket_path))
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
        assert time.monotonic() - started < daemon_main.STOP_TIMEOUT_S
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
