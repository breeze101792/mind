"""Process lifecycle: startup order, shutdown order, signals."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import socket as socket_module
import subprocess
import sys
import time
from pathlib import Path

from ..core import agent as agent_module
from ..core.bus import EventBus, make_event
from ..core.compression import Compressor
from ..core.config import Config
from ..core.jobs import JobManager
from ..core.llm import ollama
from ..core.mcp.manager import MCPManager
from ..core.memory.server import build_server as build_memory_server
from ..core.memory.store import Memory
from ..core.narration import Narration
from ..core.subagents.server import build_server as build_subagent_server
from ..core.tools.gateway import ToolGateway
from .server import Services, handle_connection

SHUTDOWN_GRACE_S = 5.0
STOP_TIMEOUT_S = 10.0
STOP_POLL_S = 0.05
PID_SUFFIX = ".pid"
SOCKET_MODE = 0o600
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"
PROC_ROOT = Path("/proc")
PS_BINARY = "ps"
PS_COMMAND_FORMAT = "command="
# `ps` answers in milliseconds; the ceiling only matters on a pathologically
# loaded host, where a 2 s cut-off turned a live daemon into "cannot verify".
PS_TIMEOUT_S = 5.0
MIND_NAME = "mind"
MIND_MODULE_ARGS = ("-m", "mind")
PYTHON_NAME = "python"


def configure_logging(cfg: Config) -> None:
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    log_dir = cfg.data_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [logging.StreamHandler(), logging.FileHandler(log_dir / "mind.log")]
    logging.basicConfig(
        level=getattr(logging, cfg.log_level.upper(), logging.INFO),
        format=LOG_FORMAT,
        handlers=handlers,
    )


async def run(cfg: Config) -> None:
    configure_logging(cfg)
    log = logging.getLogger("mind.daemon")
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    log.info("starting; config=%s data=%s", cfg.path, cfg.data_dir)
    # Fail fast when another daemon owns the socket: starting MCP servers first
    # would take seconds and then die anyway.
    await _prepare_socket(cfg)

    bus = EventBus()
    memory = Memory(cfg)
    memory.ensure_layout()
    mcp = MCPManager()
    report = await mcp.start(cfg)
    gateway = ToolGateway(cfg, bus, mcp, memory)
    narration = Narration(cfg, bus)
    jobs = JobManager(cfg, bus, narration, memory)
    jobs.set_gateway(gateway)
    provider = ollama.create(cfg.llm)
    compressor = Compressor(cfg, provider, memory)

    for name, server in (
        ("memory", build_memory_server(memory)),
        ("subagent", build_subagent_server(provider=provider, gateway=gateway, memory=memory, cfg=cfg)),
    ):
        status = await mcp.start_inprocess(name, server)
        report.servers.append(status)
        report.tool_count += status.tool_count
        if not status.up:
            report.failures.append(f"{name}: {status.error}")

    services = Services(
        cfg=cfg,
        bus=bus,
        agent=None,  # type: ignore[arg-type]
        jobs=jobs,
        gateway=gateway,
        narration=narration,
        memory=memory,
        mcp=mcp,
    )
    agent = agent_module.Agent(
        cfg,
        bus,
        provider,
        gateway,
        jobs,
        narration,
        memory,
        compressor,
        frontends=lambda: len(services.connections),
    )
    services.agent = agent
    await agent.start()

    recovered = await jobs.recover()
    server = await asyncio.start_unix_server(
        lambda reader, writer: handle_connection(reader, writer, services),
        path=str(cfg.socket_path),
    )
    # The socket can land in /tmp when XDG_RUNTIME_DIR is unset: owner-only.
    try:
        cfg.socket_path.chmod(SOCKET_MODE)
    except OSError as exc:
        # Not fatal: the next start's `_prepare_socket` removes a stale socket.
        log.warning("could not set mode %o on %s: %s", SOCKET_MODE, cfg.socket_path, exc)
    _write_pid(cfg)
    narration_task = asyncio.create_task(narration.run())

    for status in report.servers:
        log.info("mcp server %s up=%s tools=%d", status.name, status.up, status.tool_count)
    pending = narration.pending_report()
    notice_parts = [
        f"{report.tool_count} tools from {len(report.servers)} servers",
    ]
    if report.failures:
        notice_parts.append(f"failed: {', '.join(report.failures)}")
    if recovered:
        notice_parts.append(f"{len(recovered)} tasks interrupted")
    if pending:
        notice_parts.append(f"{len(pending)} delayed reports")
    bus.publish(
        make_event(
            "notice",
            level="info" if not report.failures else "warn",
            text="; ".join(notice_parts),
        )
    )

    if pending:
        narration.mark_reported([item["id"] for item in pending])

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)

    await stop.wait()

    log.info("shutting down")
    server.close()
    await server.wait_closed()
    compressor.preempt(None)
    await compressor.aclose()
    await agent.stop()
    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(jobs.cancel_all(), timeout=SHUTDOWN_GRACE_S)
    await narration.drain()
    narration.stop()
    narration_task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await narration_task
    await mcp.stop()
    if hasattr(provider, "aclose"):
        await provider.aclose()
    _cleanup(cfg)


async def _prepare_socket(cfg: Config) -> None:
    """Refuse to run twice; a stale socket is removed, a live one is not."""
    path = cfg.socket_path
    if not path.exists():
        return
    try:
        _, writer = await asyncio.open_unix_connection(str(path))
    except (ConnectionRefusedError, FileNotFoundError):
        path.unlink(missing_ok=True)
        return
    writer.close()
    with contextlib.suppress(Exception):
        await writer.wait_closed()
    raise SystemExit(f"another daemon is already listening on {path}")


def pid_file(cfg: Config) -> Path:
    return Path(str(cfg.socket_path) + PID_SUFFIX)


def _write_pid(cfg: Config) -> None:
    pid_file(cfg).write_text(str(os.getpid()), encoding="utf-8")


def _cleanup(cfg: Config) -> None:
    for path in (pid_file(cfg), cfg.socket_path):
        with contextlib.suppress(OSError):
            path.unlink()


def pid_status(cfg: Config) -> tuple[int | None, bool | None]:
    """The live pid in the pid file and whether it is mind.

    The second value is `None` when the platform cannot report the command line:
    that is not evidence either way, so `status` says it cannot verify and `stop`
    refuses to signal. `(None, None)` means no live pid.
    """
    pid = _recorded_pid(cfg)
    if pid is None or not _pid_alive(pid):
        return None, None
    return pid, _is_daemon_process(pid)


def running_pid(cfg: Config) -> int | None:
    """The pid recorded for this socket, if it is alive and looks like the daemon."""
    pid, identity = pid_status(cfg)
    return pid if identity is True else None


def _recorded_pid(cfg: Config) -> int | None:
    try:
        return int(pid_file(cfg).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _is_daemon_process(pid: int) -> bool | None:
    """A pid file can outlive a crash; the pid may belong to something else by now.

    `None` means the platform could not report the command line. That is not
    evidence either way, so callers must not signal on it.
    """
    argv = _read_argv(pid)
    if argv is None:
        return None
    return _looks_like_mind(argv)


def _looks_like_mind(argv: list[str]) -> bool:
    """Only the launch forms count: the `mind` script, or `python -m mind`.

    A stray `mind` token is not enough. `bash -c "exec -a mind ..."` holds one
    before the exec has happened, and signalling that shell kills the wrong pid.
    A shebang script runs as `python /path/mind ...`, so `argv[1]` is checked
    too — but only when `argv[0]` is a Python interpreter: `grep mind` and
    `vim mind` put the same word in the same place.
    """
    if not argv:
        return False
    head = Path(argv[0]).name
    if head == MIND_NAME or tuple(argv[1:3]) == MIND_MODULE_ARGS:
        return True
    return len(argv) > 1 and _is_python(head) and Path(argv[1]).name == MIND_NAME


def _is_python(name: str) -> bool:
    """`python`, `python3`, `python3.12`: the interpreter, not `python-config`."""
    if name == PYTHON_NAME:
        return True
    if not name.startswith(PYTHON_NAME):
        return False
    return name[len(PYTHON_NAME) :].replace(".", "").isdigit()


def _read_argv(pid: int) -> list[str] | None:
    """The process command line split into argv, or None when it cannot be read."""
    if sys.platform.startswith("linux"):
        return _read_argv_proc(pid)
    return _read_argv_ps(pid)


def _read_argv_proc(pid: int) -> list[str] | None:
    try:
        raw = (PROC_ROOT / str(pid) / "cmdline").read_bytes()
    except OSError:
        return None
    if not raw:
        return None
    return [os.fsdecode(part) for part in raw.split(b"\0") if part]


def _read_argv_ps(pid: int) -> list[str] | None:
    command = _ps_command(pid)
    return None if command is None else command.split()


def _ps_command(pid: int) -> str | None:
    """`ps` prints the whole argv on one line; None when it cannot answer."""
    try:
        result = subprocess.run(
            [PS_BINARY, "-p", str(pid), "-o", PS_COMMAND_FORMAT],
            capture_output=True,
            text=True,
            timeout=PS_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def _socket_live(cfg: Config) -> bool:
    probe = socket_module.socket(socket_module.AF_UNIX, socket_module.SOCK_STREAM)
    try:
        probe.settimeout(0.2)
        probe.connect(str(cfg.socket_path))
        return True
    except OSError:
        return False
    finally:
        probe.close()


def stop(cfg: Config) -> str:
    """Ask the recorded daemon to shut down and wait for it; returns what happened."""
    path = pid_file(cfg)
    if not path.exists():
        if _socket_live(cfg):
            raise SystemExit(f"{cfg.socket_path} is served but {path} is missing; stop it by hand")
        return "daemon is not running"
    try:
        pid = int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        raise SystemExit(f"{path} does not contain a pid; remove it") from None
    if not _pid_alive(pid):
        return "daemon is not running"
    identity = _is_daemon_process(pid)
    if identity is None:
        raise SystemExit(f"cannot verify that pid {pid} from {path} is mind; remove the file if it is stale")
    if not identity:
        raise SystemExit(f"{path} points at pid {pid}, which is not mind; remove the file if it is stale")
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + STOP_TIMEOUT_S
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return f"stopped daemon {pid}"
        time.sleep(STOP_POLL_S)
    raise SystemExit(f"daemon {pid} did not stop within {STOP_TIMEOUT_S:.0f}s")
