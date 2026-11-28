"""Scripted provider for tests and for the vertical slice."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Sequence

from .base import Done, LLMEvent, Message, TextDelta, ToolCall, ToolCalls, ToolSpec, Usage


@dataclass(frozen=True)
class ScriptToolCall:
    name: str
    arguments: dict[str, Any]


@dataclass
class Script:
    """One turn of scripted output.

    `steps` entries are strings (text deltas), `ScriptToolCall` instances, or
    `("delay", milliseconds)` tuples.
    """

    steps: list[Any] = field(default_factory=list)


class MockProvider:
    def __init__(self, scripts: list[Script] | None = None, *, delay_ms: int = 0) -> None:
        self._scripts = scripts or [Script(["ok"])]
        self._delay_ms = delay_ms
        self.calls: list[list[Message]] = []
        self.kwargs: list[dict[str, Any]] = []
        self.tool_sets: list[list[ToolSpec] | None] = []
        self._calibration_ratio = 1.0

    @property
    def calibration_ratio(self) -> float:
        return self._calibration_ratio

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
    ) -> AsyncIterator[LLMEvent]:
        self.calls.append(list(messages))
        self.kwargs.append(
            {
                "temperature": temperature,
                "max_tokens": max_tokens,
                "first_token_ms": first_token_ms,
                "expected_prompt_tokens": expected_prompt_tokens,
            }
        )
        self.tool_sets.append(list(tools) if tools else None)
        script = self._scripts[min(len(self.calls) - 1, len(self._scripts) - 1)]
        pending: list[ToolCall] = []
        usage = Usage(0, 0)
        for index, step in enumerate(script.steps):
            if cancel is not None and cancel.is_set():
                yield Done("cancelled")
                return
            if isinstance(step, str):
                if pending:
                    yield ToolCalls(tuple(pending))
                    pending = []
                yield TextDelta(step)
                continue
            if isinstance(step, ScriptToolCall):
                pending.append(ToolCall(f"call-{len(self.calls)}-{index}", step.name, step.arguments))
                continue
            if isinstance(step, Usage):
                usage = step
                continue
            if isinstance(step, tuple) and step[0] == "delay":
                await asyncio.sleep(step[1] / 1000)
                continue
            raise ValueError(f"unknown script step {step!r}")
        if pending:
            yield ToolCalls(tuple(pending))
        yield usage
        yield Done("complete")
