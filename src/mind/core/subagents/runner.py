"""Child agent that runs one brief in its own context."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

from ..bus import now_iso
from ..config import Config
from ..jobs import Budget, Job, JobResult, RunContext
from ..llm.base import Done, Message, Provider, TextDelta, ToolCalls, Usage
from ..memory.store import Memory, new_id

CHILD_PROMPT = """You are a subagent. Do exactly the task in the brief and nothing else.
You cannot ask questions. Return a short answer with: the conclusion first, the evidence
you relied on, and anything you could not resolve. Never mention tool names or parameters.
Work in few steps: at most two searches and two fetches, and never retry a site that
failed. When you are running out of time, answer from the snippets you already have.
Never finish without an answer.
"""

SUMMARY_MAX_BYTES = 4096
DEFAULT_TOOL_SET = ("shell.fs_list", "shell.fs_read", "shell.fs_find", "shell.grep")
# Part of the child budget kept for the answer. Once less than this is left,
# the child's next model call gets no tools, so it has to speak.
ANSWER_RESERVE_MS = 6000


@dataclass
class SubagentSpec:
    brief: str
    tools: tuple[str, ...] = DEFAULT_TOOL_SET
    max_steps: int = 20


class SubagentRunner:
    kind = "subagent"

    def __init__(self, spec: SubagentSpec) -> None:
        self._spec = spec

    async def run(self, job: Job, ctx: RunContext) -> JobResult:
        provider: Provider = ctx.provider
        cfg: Config = ctx.cfg
        specs = {spec["name"]: spec for spec in ctx.gateway.tool_specs_for_model(ctx.turn_id)}
        allowed = [specs[name] for name in self._spec.tools if name in specs]
        missing = [name for name in self._spec.tools if name not in specs]
        if not allowed and self._spec.tools:
            return JobResult(False, f"none of the requested tools are available: {', '.join(missing)}")

        messages: list[Message] = [
            {"role": "system", "content": CHILD_PROMPT},
            {"role": "system", "content": f"Now: {now_iso()}."},
            {"role": "user", "content": self._spec.brief},
        ]
        transcript: list[dict[str, object]] = [
            {"schema_version": 1, "role": "user", "ts": now_iso(), "text": self._spec.brief}
        ]
        tokens = 0
        summary_text = ""
        budget = Budget(
            max_steps=min(self._spec.max_steps, cfg.subagent.max_steps),
            timeout_ms=cfg.subagent.timeout_ms,
            token_budget=cfg.subagent.token_budget,
        )
        started = time.monotonic()
        deadline = started + budget.timeout_ms / 1000
        partial = False

        try:
            async with asyncio.timeout(budget.timeout_ms / 1000):
                for _ in range(budget.max_steps):
                    if ctx.cancel.is_set():
                        partial = True
                        break
                    calls = None
                    round_text: list[str] = []
                    remaining_ms = (deadline - time.monotonic()) * 1000
                    tools_now = allowed if remaining_ms > ANSWER_RESERVE_MS else None
                    async for event in provider.stream(messages, tools_now, cancel=ctx.cancel):
                        if isinstance(event, TextDelta):
                            round_text.append(event.text)
                        elif isinstance(event, Usage):
                            tokens += event.prompt_tokens + event.completion_tokens
                        elif isinstance(event, ToolCalls):
                            calls = event.calls if tools_now else None
                        elif isinstance(event, Done) and event.reason != "complete":
                            partial = True
                            break
                    if tokens > budget.token_budget:
                        partial = True
                        break
                    if not calls:
                        summary_text = "".join(round_text).strip()
                        break
                    messages.append(
                        {
                            "role": "assistant",
                            "content": "".join(round_text),
                            "tool_calls": [
                                {
                                    "id": call.call_id,
                                    "type": "function",
                                    "function": {"name": call.name, "arguments": "{}"},
                                }
                                for call in calls
                            ],
                        }
                    )
                    for call in calls:
                        outcome = await ctx.gateway.call(
                            turn_id=ctx.turn_id,
                            call_id=call.call_id,
                            name=call.name,
                            args=call.arguments,
                            frontend=ctx.frontend,
                            origin_session=ctx.origin_session,
                            cancel=ctx.cancel,
                            job_id=job.job_id,
                        )
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": call.call_id,
                                "name": call.name,
                                "content": outcome.content[:2000],
                            }
                        )
                        transcript.append(
                            {
                                "schema_version": 1,
                                "role": "tool",
                                "ts": now_iso(),
                                "tool": call.name,
                                "ok": outcome.ok,
                                "summary": outcome.content[:512],
                            }
                        )
                else:
                    partial = True
        except TimeoutError:
            partial = True
        finally:
            transcript.append(
                {
                    "schema_version": 1,
                    "role": "assistant",
                    "ts": now_iso(),
                    "text": summary_text,
                    "partial": partial,
                    "tokens": tokens,
                    "duration_ms": int((time.monotonic() - started) * 1000),
                }
            )
            _write_transcript(cfg, job.job_id, transcript)

        summary = summary_text or "(no answer)"
        if len(summary.encode()) > SUMMARY_MAX_BYTES:
            summary = summary.encode()[:SUMMARY_MAX_BYTES].decode(errors="replace")
        return JobResult(ok=not partial, summary=summary, payload={"partial": partial}, partial=partial)


def _write_transcript(cfg: Config, job_id: str, records: list[dict[str, object]]) -> None:
    directory = cfg.data_dir / "subagents"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{job_id}.jsonl"
    import json

    with path.open("a", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def new_child_id() -> str:
    return new_id()
