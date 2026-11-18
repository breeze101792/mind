from __future__ import annotations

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
