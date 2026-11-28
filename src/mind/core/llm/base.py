"""Provider-neutral LLM event types and interface."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, AsyncIterator, Literal, Protocol, Sequence, TypedDict


class Message(TypedDict, total=False):
    role: Literal["system", "user", "assistant", "tool"]
    content: str
    tool_call_id: str
    name: str
    tool_calls: list[dict[str, Any]]


class ToolSpec(TypedDict):
    name: str
    description: str
    input_schema: dict[str, Any]
    server: str
    definition_hash: str


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class ToolCall:
    call_id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class ToolCalls:
    calls: tuple[ToolCall, ...]


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int
    completion_tokens: int


@dataclass(frozen=True)
class Done:
    reason: str


LLMEvent = TextDelta | ToolCalls | Usage | Done


class Provider(Protocol):
    async def stream(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] | None = None,
        *,
        temperature: float = 0.7,
        max_tokens: int | None = None,
        cancel: asyncio.Event | None = None,
        first_token_ms: int | None = None,
        expected_prompt_tokens: int | None = None,
    ) -> AsyncIterator[LLMEvent]: ...
