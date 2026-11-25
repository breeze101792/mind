from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
from types import SimpleNamespace

from mind.core.agent import Agent
from mind.core.bus import EventBus
from mind.core.jobs import JobManager
from mind.core.llm.mock import MockProvider
from mind.core.mcp.manager import MCPManager
from mind.core.memory.store import Memory
from mind.core.narration import Narration
from mind.core.tools.gateway import ToolGateway


@asynccontextmanager
async def mcp_stack(server):
    manager = MCPManager()
    status = await manager.start_inprocess("t", server)
    assert status.up, status.error
    try:
        yield manager
    finally:
        await manager.stop()


@asynccontextmanager
async def gateway_stack(cfg, server):
    async with mcp_stack(server) as manager:
        bus = EventBus()
        memory = Memory(cfg)
        memory.ensure_layout()
        gateway = ToolGateway(cfg, bus, manager, memory)
        yield SimpleNamespace(bus=bus, memory=memory, mcp=manager, gateway=gateway)


@asynccontextmanager
async def agent_stack(cfg, server, scripts=None, provider=None, frontends=None):
    bus = EventBus()
    memory = Memory(cfg)
    memory.ensure_layout()
    async with mcp_stack(server) as manager:
        gateway = ToolGateway(cfg, bus, manager, memory)
        narration = Narration(cfg, bus)
        jobs = JobManager(cfg, bus, narration, memory)
        jobs.set_gateway(gateway)
        agent = Agent(
            cfg,
            bus,
            provider or MockProvider(scripts),
            gateway,
            jobs,
            narration,
            memory,
            frontends=frontends or (lambda: 1),
        )
        await agent.start()
        narration_task = asyncio.create_task(narration.run())
        try:
            yield SimpleNamespace(
                bus=bus,
                memory=memory,
                mcp=manager,
                gateway=gateway,
                narration=narration,
                jobs=jobs,
                agent=agent,
            )
        finally:
            await agent.stop()
            narration.stop()
            narration_task.cancel()
            with suppress(asyncio.CancelledError):
                await narration_task
