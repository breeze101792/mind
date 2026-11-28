"""Process lifecycle: startup order, shutdown order, signals."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import socket as socket_module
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


def running_pid(cfg: Config) -> int | None:
    """The pid recorded for this socket, if it is alive and looks like the daemon."""
    try:
        pid = int(pid_file(cfg).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    if not _pid_alive(pid) or not _is_daemon_process(pid):
        return None
    return pid


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _is_daemon_process(pid: int) -> bool:
    """A pid file can outlive a crash; the pid may belong to something else by now."""
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return True
    return any(part == b"mind" or part.endswith(b"/mind") for part in raw.split(b"\0") if part)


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
    if not _is_daemon_process(pid):
        raise SystemExit(f"{path} points at pid {pid}, which is not mind; remove the file if it is stale")
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + STOP_TIMEOUT_S
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return f"stopped daemon {pid}"
        time.sleep(STOP_POLL_S)
    raise SystemExit(f"daemon {pid} did not stop within {STOP_TIMEOUT_S:.0f}s")
