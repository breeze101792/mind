"""In-process MCP server that lets the model delegate one brief to a child."""

from __future__ import annotations

import asyncio
from typing import Any

from mcp.server import MCPServer

from ..bus import now_iso
from ..config import Config
from ..jobs import Budget, Job, RunContext
from ..memory.store import Memory, new_id
from .runner import DEFAULT_TOOL_SET, SubagentRunner, SubagentSpec

DESCRIPTION = (
    "Hand one self-contained task to a child that has its own context. It cannot see this "
    "conversation, so the brief must carry everything it needs. Returns a short summary."
)


def build_server(*, provider: Any, gateway: Any, memory: Memory, cfg: Config) -> MCPServer[Any]:
    server: MCPServer[Any] = MCPServer("mind-subagent")

    @server.tool(description=DESCRIPTION)
    async def spawn(brief: str, tools: list[str] | None = None) -> dict[str, Any]:
        job_id = new_id()
        session_id = memory.active_session or "subagent"
        job = Job(
            job_id=job_id,
            session_id=session_id,
            turn_id=f"sub-{job_id}",
            title=brief[:60],
            state="running",
            budget=Budget(),
            created_at=now_iso(),
        )
        context = RunContext(
            gateway=gateway,
            memory=memory,
            cancel=asyncio.Event(),
            origin_session=session_id,
            frontend="cli",
            turn_id=f"sub-{job_id}",
            job=job,
            progress=lambda: None,
            provider=provider,
            cfg=cfg,
        )
        spec = SubagentSpec(brief=brief, tools=tuple(tools) if tools else DEFAULT_TOOL_SET)
        result = await SubagentRunner(spec).run(job, context)
        return {"summary": result.summary, "partial": result.partial}

    return server
