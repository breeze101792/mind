"""In-process MCP server that lets the model write and query durable memory."""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .store import Memory

MEMORY_KINDS = ("preference", "fact", "habit", "routing")
SEARCH_SCOPES = ("session", "memory", "note", "report")
SEARCH_LIMIT_DEFAULT = 8
SEARCH_LIMIT_MIN = 1
SEARCH_LIMIT_MAX = 20
SEARCH_DESCRIPTION = (
    "Search earlier records: what the user said, what you said, durable memory, notes, "
    "and subagent reports. A 'report' hit is a verified record with sources; an "
    "'assistant' hit is your own earlier words, not evidence. Returns snippets; call "
    "memory.show with a doc_id to read the full record."
)
SHOW_DESCRIPTION = (
    "Open one record by doc_id (sess:/mem:/note:/report:). Reports come back with the sources "
    "they declare, the targets they actually fetched, unresolved items, and partial flag; other "
    "records return the original text."
)
FIT_DROP_ORDER = ("fetched", "sources", "unresolved")
BUDGET_ERROR = "record exceeds tools.result_max_bytes; raise the limit to read it"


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
        try:
            memory.write_note(slug, title, body)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
        return {"slug": slug}

    @server.tool(description=SEARCH_DESCRIPTION)
    async def search(
        query: str, scope: list[str] | None = None, limit: int = SEARCH_LIMIT_DEFAULT
    ) -> dict[str, Any]:
        kinds = _scopes(scope)
        if not kinds:
            return {"results": [], "truncated": False}
        top_k = min(max(limit, SEARCH_LIMIT_MIN), SEARCH_LIMIT_MAX)
        passages = await asyncio.to_thread(memory.search, query, top_k=top_k, kinds=kinds)
        payload = {
            "results": [
                {
                    "doc_id": passage.doc_id,
                    "kind": passage.kind,
                    "label": passage.label,
                    "ts": passage.ts,
                    "title": passage.title,
                    "snippet": passage.snippet,
                }
                for passage in passages
            ],
            "truncated": False,
        }
        return _fit_results(payload, memory.payload_budget_bytes)

    @server.tool(description=SHOW_DESCRIPTION)
    async def show(doc_id: str) -> dict[str, Any]:
        try:
            document = await memory.show(doc_id)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
        if document is None:
            return {"doc_id": doc_id, "found": False, "truncated": False}
        payload = asdict(document)
        payload["refs"] = list(document.refs)
        payload["sources"] = list(document.sources)
        payload["fetched"] = list(document.fetched)
        payload["unresolved"] = list(document.unresolved)
        payload["found"] = True
        return _fit_document(payload, memory.payload_budget_bytes)

    return server


def _scopes(scope: list[str] | None) -> set[str]:
    if scope is None:
        return set(SEARCH_SCOPES)
    return {name for name in scope if name in SEARCH_SCOPES}


def _payload_bytes(payload: dict[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=False).encode())


def _fit_results(payload: dict[str, Any], budget: int) -> dict[str, Any]:
    while _payload_bytes(payload) > budget and payload["results"]:
        oldest = min(range(len(payload["results"])), key=lambda i: payload["results"][i]["ts"])
        payload["results"].pop(oldest)
        payload["truncated"] = True
    return payload


def _fit_document(payload: dict[str, Any], budget: int) -> dict[str, Any]:
    payload["truncated"] = False
    while _payload_bytes(payload) > budget and payload["body"]:
        overflow = _payload_bytes(payload) - budget
        payload["body"] = payload["body"][: max(0, len(payload["body"]) - overflow)]
        payload["truncated"] = True
    for key in FIT_DROP_ORDER:
        if _payload_bytes(payload) <= budget:
            return payload
        if payload.get(key):
            payload[key] = []
            payload["truncated"] = True
    while _payload_bytes(payload) > budget and payload["brief"]:
        overflow = _payload_bytes(payload) - budget
        payload["brief"] = payload["brief"][: max(0, len(payload["brief"]) - overflow)]
        payload["truncated"] = True
    if _payload_bytes(payload) > budget:
        return {
            "doc_id": payload.get("doc_id", ""),
            "found": False,
            "truncated": True,
            "error": BUDGET_ERROR,
        }
    return payload
