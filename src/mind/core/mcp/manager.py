"""MCP server lifecycle, discovery, and the single call path."""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any

from mcp import Client, StdioServerParameters
from mcp.server import MCPServer

from ..bus import now_iso
from ..config import Config, ServerConfig
from ..llm.base import ToolSpec

DEFAULT_CALL_TIMEOUT_MS = 30000
LIST_TIMEOUT_S = 10.0


@dataclass
class ServerStatus:
    name: str
    up: bool
    tool_count: int = 0
    error: str | None = None


@dataclass
class StartupReport:
    servers: list[ServerStatus] = field(default_factory=list)
    tool_count: int = 0
    failures: list[str] = field(default_factory=list)


@dataclass
class CallResult:
    ok: bool
    content: str = ""
    structured: dict[str, Any] | None = None
    is_error: bool = False
    error_code: str | None = None
    bytes: int = 0
    duration_ms: int = 0


@dataclass
class _Entry:
    spec: ToolSpec
    raw_name: str
    server: str


class MCPManager:
    def __init__(self) -> None:
        self._stack = AsyncExitStack()
        self._clients: dict[str, Client] = {}
        self._entries: dict[str, _Entry] = {}
        self._status: dict[str, ServerStatus] = {}

    def tools(self) -> dict[str, ToolSpec]:
        return {name: entry.spec for name, entry in self._entries.items()}

    def status(self) -> list[ServerStatus]:
        return list(self._status.values())

    async def start(
        self,
        cfg: Config,
        extra_servers: dict[str, MCPServer[Any]] | None = None,
    ) -> StartupReport:
        report = StartupReport()
        for server in cfg.servers:
            await self._start_one(server)
        for name, implementation in (extra_servers or {}).items():
            await self._start_client(name, implementation)
        for name, status in self._status.items():
            report.servers.append(status)
            report.tool_count += status.tool_count
            if not status.up:
                report.failures.append(f"{name}: {status.error}")
        return report

    async def start_inprocess(self, name: str, server: MCPServer[Any]) -> ServerStatus:
        await self._start_client(name, server)
        return self._status[name]

    async def _start_one(self, server: ServerConfig) -> None:
        if server.transport == "stdio":
            if not server.command:
                self._status[server.name] = ServerStatus(server.name, False, error="missing command")
                return
            params = StdioServerParameters(command=server.command, args=list(server.args))
            await self._start_client(server.name, params)
        else:
            await self._start_client(server.name, server.url or "")

    async def _start_client(self, name: str, target: Any) -> None:
        try:
            client = await self._stack.enter_async_context(Client(target))
            tools = await asyncio.wait_for(self._list_all(client), timeout=LIST_TIMEOUT_S)
            for tool in tools:
                key = f"{name}.{tool.name}"
                self._entries[key] = _Entry(
                    spec=ToolSpec(
                        name=key,
                        description=tool.description or "",
                        input_schema=_attr(tool, "input_schema", "inputSchema") or {"type": "object", "properties": {}},
                        server=name,
                        definition_hash=_hash(tool),
                    ),
                    raw_name=tool.name,
                    server=name,
                )
            self._clients[name] = client
            self._status[name] = ServerStatus(name, True, tool_count=len(tools))
        except Exception as exc:  # any startup failure degrades, never aborts
            self._status[name] = ServerStatus(name, False, error=f"{type(exc).__name__}: {exc}")

    @staticmethod
    async def _list_all(client: Client) -> list[Any]:
        tools: list[Any] = []
        cursor: str | None = None
        while True:
            page = await client.list_tools(cursor=cursor)
            tools.extend(page.tools)
            cursor = _attr(page, "next_cursor", "nextCursor")
            if not cursor:
                return tools

    async def call(
        self,
        name: str,
        args: dict[str, Any],
        *,
        timeout_ms: int | None = None,
        cancel: asyncio.Event | None = None,
    ) -> CallResult:
        entry = self._entries.get(name)
        if entry is None:
            return CallResult(False, error_code="ERR-MCP-002", content=f"unknown tool {name}")
        client = self._clients.get(entry.server)
        if client is None:
            return CallResult(False, error_code="ERR-MCP-001", content=f"server {entry.server} unavailable")
        started = time.monotonic()
        timeout = (timeout_ms or DEFAULT_CALL_TIMEOUT_MS) / 1000
        task = asyncio.create_task(
            client.call_tool(entry.raw_name, args, read_timeout_seconds=timeout)
        )
        watchdog: asyncio.Task[bool] | None = None
        if cancel is not None:
            watchdog = asyncio.create_task(cancel.wait())
        try:
            done, _ = await asyncio.wait(
                {task, watchdog} if watchdog else {task},
                timeout=timeout + 1,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if task not in done:
                task.cancel()
                code = "ERR-MCP-006" if cancel is not None and cancel.is_set() else "ERR-MCP-003"
                return CallResult(False, error_code=code, content="tool call cancelled or timed out")
            result = task.result()
        except Exception as exc:
            return CallResult(False, error_code="ERR-MCP-004", content=f"{type(exc).__name__}: {exc}")
        finally:
            if watchdog is not None:
                watchdog.cancel()

        text = _content_text(result)
        structured = _attr(result, "structured_content", "structuredContent")
        is_error = bool(_attr(result, "is_error", "isError") or False)
        return CallResult(
            ok=not is_error,
            content=text,
            structured=structured,
            is_error=is_error,
            bytes=len(text.encode()),
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    async def stop(self) -> None:
        await self._stack.aclose()
        self._clients.clear()
        self._entries.clear()


def _content_text(result: Any) -> str:
    parts: list[str] = []
    for block in getattr(result, "content", []) or []:
        text = getattr(block, "text", None)
        if text is not None:
            parts.append(text)
            continue
        parts.append(json.dumps(block.model_dump(), ensure_ascii=False))
    return "\n".join(parts)


def _attr(obj: Any, snake: str, camel: str) -> Any:
    value = getattr(obj, snake, None)
    return value if value is not None else getattr(obj, camel, None)


def _hash(tool: Any) -> str:
    import hashlib

    payload = json.dumps(
        {"name": tool.name, "description": tool.description, "schema": _attr(tool, "input_schema", "inputSchema")},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def audit_stamp() -> str:
    return now_iso()
