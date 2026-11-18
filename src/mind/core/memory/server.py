"""In-process MCP server that lets the model write durable memory and notes."""

from __future__ import annotations

from typing import Any

from mcp.server import MCPServer

from .store import Memory

MEMORY_KINDS = ("preference", "fact", "habit", "routing")


def build_server(memory: Memory) -> MCPServer[Any]:
    server: MCPServer[Any] = MCPServer("mind-memory")

    @server.tool(
        description=(
            "Store one durable fact about the user: a preference, a habit, an important "
            "fact, or how to route work. Each record needs a reason. Do not store "
            "transient details or anything already recorded."
        )
    )
    def write_memory(kind: str, body: str, reason: str, tags: list[str] | None = None) -> dict[str, Any]:
        if kind not in MEMORY_KINDS:
            raise ValueError(f"kind must be one of {MEMORY_KINDS}")
        memory_id = memory.write_memory(
            kind=kind,
            body=body,
            reason=reason,
            source_session=memory.active_session,
            tags=tags or [],
        )
        return {"id": memory_id}

    @server.tool(
        description=(
            "Write or replace a note in the assistant's own notebook. Use it for working "
            "knowledge that is not a fact about the user, such as how a project is laid out."
        )
    )
    def write_note(slug: str, title: str, body: str) -> dict[str, Any]:
        memory.write_note(slug, title, body)
        return {"slug": slug}

    return server
