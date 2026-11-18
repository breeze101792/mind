"""Process lifecycle: startup order, shutdown order, signals."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
from pathlib import Path

from ..core import agent as agent_module
from ..core.bus import EventBus, make_event
from ..core.config import Config
from ..core.jobs import JobManager
from ..core.llm import ollama
from ..core.mcp.manager import MCPManager
from ..core.memory.server import build_server as build_memory_server
from ..core.memory.store import Memory
from ..core.narration import Narration
from ..core.tools.gateway import ToolGateway
from .server import Services, handle_connection

SHUTDOWN_GRACE_S = 5.0
PID_SUFFIX = ".pid"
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

    bus = EventBus()
    memory = Memory(cfg)
    memory.ensure_layout()
    mcp = MCPManager()
    report = await mcp.start(cfg)
    memory_status = await mcp.start_inprocess("memory", build_memory_server(memory))
    report.servers.append(memory_status)
    report.tool_count += memory_status.tool_count
    if not memory_status.up:
        report.failures.append(f"memory: {memory_status.error}")
    gateway = ToolGateway(cfg, bus, mcp, memory)
    narration = Narration(cfg, bus)
    jobs = JobManager(cfg, bus, narration, memory)
    jobs.set_gateway(gateway)
    provider = ollama.create(cfg.llm)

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
        frontends=lambda: len(services.connections),
    )
    services.agent = agent
    await agent.start()

    recovered = await jobs.recover()
    server = await asyncio.start_unix_server(
        lambda reader, writer: handle_connection(reader, writer, services),
        path=str(cfg.socket_path),
    )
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


def _write_pid(cfg: Config) -> None:
    Path(str(cfg.socket_path) + PID_SUFFIX).write_text(str(__import__("os").getpid()), encoding="utf-8")


def _cleanup(cfg: Config) -> None:
    for path in (Path(str(cfg.socket_path) + PID_SUFFIX), cfg.socket_path):
        with contextlib.suppress(OSError):
            path.unlink()
