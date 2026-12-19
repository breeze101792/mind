from __future__ import annotations

import socket
import sys
import time

import pytest

from mind.audio.supervisor import EngineStartupError, ManagedEngine, Supervisor


def test_starts_and_stops_a_real_process(tmp_path):
    engine = ManagedEngine(
        name="http",
        command=[sys.executable, "-m", "http.server", "0", "--bind", "127.0.0.1"],
        startup_timeout_s=10,
    )
    engine.start()
    try:
        assert engine.running
    finally:
        engine.stop()
    assert not engine.running


def test_health_check_waits_until_the_port_answers():
    # A port nobody listens on must time out with the process output attached.
    engine = ManagedEngine(
        name="nothing",
        command=[sys.executable, "-c", "import time; time.sleep(3)"],
        health_url="http://127.0.0.1:1/",
        startup_timeout_s=0.5,
    )
    with pytest.raises(EngineStartupError) as exc:
        engine.start()
    assert "nothing" in str(exc.value)
    engine.stop()


def test_supervisor_stops_a_started_engine_when_a_later_one_fails():
    good = ManagedEngine(name="good", command=[sys.executable, "-c", "import time; time.sleep(3)"])
    bad = ManagedEngine(name="bad", command=[sys.executable, "-c", "raise SystemExit(3)"], startup_timeout_s=5)
    supervisor = Supervisor()
    supervisor.manage(good)
    supervisor.manage(bad)
    with pytest.raises(EngineStartupError):
        supervisor.start_all()
    assert not good.running, "a failed start must not leave the earlier engine running"


def test_missing_binary_is_reported_not_hidden():
    engine = ManagedEngine(name="missing", command=["/nonexistent/binary"], startup_timeout_s=1)
    with pytest.raises((FileNotFoundError, EngineStartupError)):
        engine.start()


def test_a_quiet_load_does_not_block_the_health_check():
    """An engine that prints one banner and then loads for seconds must start.

    A blocking read of its output would hang `start()` until the process wrote
    again, which is never: `speech serve` and `api_v2.py` both go quiet while
    the weights load.
    """
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    script = (
        "import socket, time\n"
        "print('banner', flush=True)\n"
        "time.sleep(0.3)\n"
        f"listener = socket.socket()\n"
        f"listener.bind(('127.0.0.1', {port}))\n"
        "listener.listen(1)\n"
        "time.sleep(5)\n"
    )
    engine = ManagedEngine(
        name="quiet",
        command=[sys.executable, "-c", script],
        health_url=f"http://127.0.0.1:{port}",
        startup_timeout_s=5,
    )
    began = time.monotonic()
    try:
        engine.start()
        assert engine.running
    finally:
        engine.stop()
    assert time.monotonic() - began < 5, "the startup must not wait on the process's silence"
