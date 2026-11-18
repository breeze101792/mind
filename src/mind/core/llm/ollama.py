"""OpenAI-compatible streaming provider (Ollama and others)."""

from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncIterator, Sequence

import httpx

from ..config import LLMConfig
from .base import Done, LLMEvent, Message, TextDelta, ToolCall, ToolCalls, ToolSpec, Usage

CHAT_PATH = "/v1/chat/completions"
DATA_PREFIX = "data: "
DONE_MARKER = "[DONE]"


class OllamaProvider:
    def __init__(self, cfg: LLMConfig, client: httpx.AsyncClient | None = None) -> None:
        self._cfg = cfg
        self._client = client or httpx.AsyncClient(timeout=cfg.request_timeout_ms / 1000)
        self._owns_client = client is None

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def stream(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] | None = None,
        *,
        temperature: float = 0.7,
        max_tokens: int | None = None,
        cancel: asyncio.Event | None = None,
    ) -> AsyncIterator[LLMEvent]:
        payload: dict[str, Any] = {
            "model": self._cfg.model,
            "messages": list(messages),
            "stream": True,
            "temperature": temperature,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": spec["name"],
                        "description": spec["description"],
                        "parameters": spec["input_schema"],
                    },
                }
                for spec in tools
            ]

        pending: dict[int, dict[str, Any]] = {}
        prompt_tokens = 0
        completion_tokens = 0
        first_token = True
        try:
            async with self._client.stream(
                "POST",
                self._cfg.base_url.rstrip("/") + CHAT_PATH,
                json=payload,
                timeout=self._cfg.request_timeout_ms / 1000,
            ) as response:
                response.raise_for_status()
                lines = response.aiter_lines()
                while True:
                    if cancel is not None and cancel.is_set():
                        yield Done("cancelled")
                        return
                    timeout = self._cfg.first_token_budget_ms / 1000 if first_token else None
                    try:
                        line = await asyncio.wait_for(lines.__anext__(), timeout=timeout)
                    except StopAsyncIteration:
                        break
                    except asyncio.TimeoutError:
                        yield Done("error")
                        return
                    if not line.startswith(DATA_PREFIX):
                        continue
                    data = line[len(DATA_PREFIX) :].strip()
                    if data == DONE_MARKER:
                        break
                    chunk = json.loads(data)
                    usage = chunk.get("usage") or {}
                    prompt_tokens = usage.get("prompt_tokens", prompt_tokens)
                    completion_tokens = usage.get("completion_tokens", completion_tokens)
                    for choice in chunk.get("choices", []):
                        delta = choice.get("delta", {})
                        text = delta.get("content")
                        if text:
                            first_token = False
                            yield TextDelta(text)
                        for entry in delta.get("tool_calls", []):
                            index = entry.get("index", 0)
                            slot = pending.setdefault(index, {"id": "", "name": "", "arguments": []})
                            if entry.get("id"):
                                slot["id"] = entry["id"]
                            function = entry.get("function", {})
                            if function.get("name"):
                                slot["name"] = function["name"]
                            if function.get("arguments"):
                                slot["arguments"].append(function["arguments"])
        except Exception:
            yield Done("error")
            return

        if pending:
            calls: list[ToolCall] = []
            for index in sorted(pending):
                slot = pending[index]
                raw = "".join(slot["arguments"]) or "{}"
                try:
                    arguments = json.loads(raw)
                except json.JSONDecodeError:
                    yield Done("error_tool_args")
                    return
                calls.append(ToolCall(slot["id"] or f"call-{index}", slot["name"], arguments))
            yield ToolCalls(tuple(calls))

        yield Usage(prompt_tokens, completion_tokens)
        yield Done("complete")


def create(cfg: LLMConfig) -> OllamaProvider:
    if cfg.provider not in ("ollama", "openai"):
        raise ValueError(f"unsupported provider {cfg.provider!r}")
    return OllamaProvider(cfg)
