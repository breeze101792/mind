"""Supervise speech engines that run as their own process.

An engine that needs its own runtime (GPT-SoVITS wants PyTorch and its repo)
declares how to start; this module owns the lifecycle: start, wait until it
answers, stop on exit, and surface the last lines of its output when it fails to
come up. The caller only sees a running engine.
"""

from __future__ import annotations

import os
import select
import socket
import subprocess
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

DEFAULT_STARTUP_TIMEOUT_S = 120.0
STOP_GRACE_S = 10.0
LOG_TAIL_LINES = 20


class EngineStartupError(RuntimeError):
    def __init__(self, name: str, reason: str, output: list[str]) -> None:
        tail = "\n".join(output[-LOG_TAIL_LINES:])
        super().__init__(f"{name} failed to start: {reason}\n{tail}")
        self.name = name
        self.output = output


@dataclass
class ManagedEngine:
    name: str
    command: list[str]
    cwd: Path | None = None
    env: dict[str, str] = field(default_factory=dict)
    health_url: str = ""
    startup_timeout_s: float = DEFAULT_STARTUP_TIMEOUT_S
    _process: subprocess.Popen[str] | None = field(default=None, init=False, repr=False)
    _output: deque[str] = field(default_factory=lambda: deque(maxlen=200), init=False, repr=False)
    _pending: str = field(default="", init=False, repr=False)

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def start(self) -> None:
        if self.running:
            return
        self._process = subprocess.Popen(
            self.command,
            cwd=str(self.cwd) if self.cwd else None,
            env={**__import__("os").environ, **self.env},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        if self.health_url:
            self._wait_until_ready()
        else:
            # Without a health endpoint, a process that exits immediately is a
            # failed start; reporting success here hides the error.
            time.sleep(0.2)
            if self._process.poll() is not None:
                raise EngineStartupError(
                    self.name, f"exited with {self._process.returncode}", list(self._output)
                )

    def _wait_until_ready(self) -> None:
        deadline = time.monotonic() + self.startup_timeout_s
        while time.monotonic() < deadline:
            if self._process is not None and self._process.poll() is not None:
                raise EngineStartupError(self.name, f"exited with {self._process.returncode}", list(self._output))
            if _port_open(self.health_url):
                return
            self._drain_output()
            time.sleep(0.2)
        raise EngineStartupError(self.name, f"no answer on {self.health_url}", list(self._output))

    def _drain_output(self) -> None:
        """Take what the process has written, never block waiting for more.

        A blocking `readline()` here hangs the startup of any engine that goes
        quiet while it loads its model, which is every engine whose output is
        only a banner and then nothing until the weights are ready.
        """
        process = self._process
        if process is None or process.stdout is None:
            return
        fd = process.stdout.fileno()
        while select.select([fd], [], [], 0)[0]:
            chunk = os.read(fd, 4096)
            if not chunk:
                return
            self._pending += chunk.decode("utf-8", "replace")
            lines = self._pending.split("\n")
            self._pending = lines.pop()
            for line in lines:
                self._output.append(line.rstrip())

    def output(self) -> list[str]:
        self._drain_output()
        lines = list(self._output)
        if self._pending:
            lines.append(self._pending.rstrip())
        return lines

    def stop(self) -> None:
        process = self._process
        if process is None:
            return
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=STOP_GRACE_S)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=STOP_GRACE_S)
        self._process = None


class Supervisor:
    def __init__(self) -> None:
        self._engines: list[ManagedEngine] = []

    @property
    def managed(self) -> int:
        """How many engines this supervisor will start; 0 means nothing to wait for."""
        return len(self._engines)

    def manage(self, engine: ManagedEngine) -> ManagedEngine:
        self._engines.append(engine)
        return engine

    def start_all(self) -> None:
        started: list[ManagedEngine] = []
        try:
            for engine in self._engines:
                engine.start()
                started.append(engine)
        except Exception:
            for engine in reversed(started):
                engine.stop()
            raise

    def stop_all(self) -> None:
        for engine in reversed(self._engines):
            engine.stop()

    @property
    def running(self) -> list[str]:
        return [engine.name for engine in self._engines if engine.running]


def _port_open(url: str) -> bool:
    parsed = urlparse(url if "//" in url else f"//{url}")
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 80
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False
