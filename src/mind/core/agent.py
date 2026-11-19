"""Turn state machine and the agent loop."""

from __future__ import annotations

import asyncio
import fnmatch
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .bus import EventBus, make_event, now_iso
from .config import Config
from .jobs import ACTIVE_STATES, Budget, Job, JobManager, ToolRunner
from .llm.base import Done, Message, Provider, TextDelta, ToolCalls, Usage
from .memory.store import Memory, new_id
from .narration import Narration
from .tools.gateway import ToolGateway

from .prompts import WARM_SHORT as SYSTEM_PROMPT

ACK_TEMPLATES = {"fs_": "read", "grep": "search", "find": "search"}

STATE_IDLE = "idle"
STATE_THINKING = "thinking"
STATE_SUSPENDED = "suspended"

MAX_QUEUE = 5


@dataclass
class TurnRequest:
    kind: str
    turn_id: str
    session_id: str
    text: str = ""
    source: str = "cli"
    job_ids: list[str] = field(default_factory=list)


@dataclass
class TurnContext:
    request: TurnRequest
    cancel: asyncio.Event = field(default_factory=asyncio.Event)
    display: list[str] = field(default_factory=list)
    tool_rounds: int = 0
    started: float = field(default_factory=time.monotonic)


class Agent:
    def __init__(
        self,
        cfg: Config,
        bus: EventBus,
        llm: Provider,
        gateway: ToolGateway,
        jobs: JobManager,
        narration: Narration,
        memory: Memory,
        frontends: Callable[[], int] | None = None,
    ) -> None:
        self._cfg = cfg
        self._bus = bus
        self._llm = llm
        self._gateway = gateway
        self._jobs = jobs
        self._narration = narration
        self._memory = memory
        self._frontends = frontends or (lambda: 1)
        self._queues: dict[str, asyncio.Queue[TurnRequest]] = {}
        self._workers: dict[str, asyncio.Task[None]] = {}
        self._active: dict[str, TurnContext] = {}
        self._suspended: dict[str, str] = {}
        self._cancelled_queued: set[str] = set()
        self._pending_reports: dict[str, list[str]] = {}
        self._report_timers: dict[str, asyncio.Task[None]] = {}
        self._closing = asyncio.Event()

    async def start(self) -> None:
        self._jobs.on_finished(self.job_finished)

    async def stop(self) -> None:
        self._closing.set()
        for context in self._active.values():
            context.cancel.set()
        for timer in self._report_timers.values():
            timer.cancel()
        for worker in self._workers.values():
            worker.cancel()

    def state(self, session_id: str) -> str:
        if session_id in self._active:
            return STATE_THINKING
        return STATE_IDLE

    async def handle_input(self, *, text: str, source: str, session_id: str) -> str:
        request = TurnRequest("user", new_id(), session_id, text=text, source=source)
        await self._enqueue(request)
        return request.turn_id

    async def cancel(self, turn_id: str) -> None:
        for context in self._active.values():
            if context.request.turn_id == turn_id:
                context.cancel.set()
                return
        job_id = self._suspended.pop(turn_id, None)
        if job_id is not None:
            await self._jobs.cancel(job_id, reason="turn-cancelled")
            return
        self._cancelled_queued.add(turn_id)

    async def _enqueue(self, request: TurnRequest) -> None:
        queue = self._queues.get(request.session_id)
        if queue is None:
            queue = asyncio.Queue()
            self._queues[request.session_id] = queue
            self._workers[request.session_id] = asyncio.create_task(self._worker(request.session_id, queue))
        if queue.qsize() >= MAX_QUEUE:
            self._bus.publish(
                make_event("error", session_id=request.session_id, code="ERR-AGT-006", message="turn queue full")
            )
            return
        await queue.put(request)

    async def _worker(self, session_id: str, queue: asyncio.Queue[TurnRequest]) -> None:
        while not self._closing.is_set():
            request = await queue.get()
            if request.turn_id in self._cancelled_queued:
                self._cancelled_queued.discard(request.turn_id)
                continue
            try:
                if request.kind == "user":
                    await self._run_turn(request)
                else:
                    await self._run_report(request)
            except Exception as exc:
                self._bus.publish(
                    make_event(
                        "error",
                        session_id=session_id,
                        code="ERR-AGT-001",
                        message=f"{type(exc).__name__}: {exc}",
                        retryable=False,
                    )
                )

    async def _build_messages(self, request: TurnRequest) -> list[Message]:
        memory_block = self._memory.load_permanent()
        context: list[Message] = [{"role": "system", "content": SYSTEM_PROMPT}]
        context.append(
            {
                "role": "system",
                "content": (
                    f"Now: {now_iso()}. Working directory: {self._cfg.path.parent}. "
                    "Answer in the language the user used."
                ),
            }
        )
        if memory_block:
            context.append({"role": "system", "content": f"Permanent memory:\n{memory_block}"})
        retrieved = await self._retrieve(request)
        if retrieved:
            context.append({"role": "system", "content": retrieved})
        if self._running_jobs(request.session_id):
            context.append(
                {
                    "role": "system",
                    "content": (
                        "A background lookup for this session is still running. If the user asks "
                        "whether it is done, say it is still running and that you will report when it "
                        "finishes. Do not start another lookup for the same question."
                    ),
                }
            )
        if request.kind == "user":
            language = "English" if _looks_english(request.text) else "Chinese"
            context.append({"role": "system", "content": f"The user's message is in {language}. Reply in {language}."})
            if request.source == "voice":
                context.append(
                    {
                        "role": "system",
                        "content": "This is a spoken conversation. Answer in one short sentence, at most two. "
                        "Say what matters, not how you found it. No lists, no headings, no code.",
                    }
                )
        context.extend(self._memory.load_recent(request.session_id, 40))
        if request.kind == "user":
            context.append({"role": "user", "content": request.text})
        else:
            summaries = self._report_payload(request.job_ids)
            context.append(
                {
                    "role": "system",
                    "content": "Background task result. Report it to the user in one short paragraph, "
                    "leading with the outcome:\n" + summaries,
                }
            )
            if request.source == "voice":
                context.append(
                    {
                        "role": "system",
                        "content": "This is spoken: say the outcome in one or two short sentences. "
                        "Drop anything the user does not need to hear.",
                    }
                )
        return context

    async def _retrieve(self, request: TurnRequest) -> str:
        query = request.text
        if request.kind == "report":
            query = " ".join(
                job.title for job_id in request.job_ids if (job := self._jobs.get(job_id)) is not None
            )
        if not query.strip():
            return ""
        passages = await asyncio.to_thread(self._memory.search, query)
        lines: list[str] = []
        used = 0
        for passage in passages:
            line = f"[{passage.doc_id}] {passage.snippet}"
            used += len(line.encode())
            if used > self._cfg.memory.retrieval_max_bytes:
                break
            lines.append(line)
        if not lines:
            return ""
        return "Excerpts from earlier sessions (history, not memory). Cite the id when you rely on it:\n" + "\n".join(lines)

    def _report_payload(self, job_ids: list[str]) -> str:
        chunks = []
        for job_id in job_ids:
            job = self._jobs.get(job_id)
            if job is None:
                continue
            label = job.title or job_id
            summary = job.result.summary if job.result else "no result"
            state = job.state
            chunks.append(f"- {label} [{state}]: {summary}")
        return "\n".join(chunks) or "(no result)"

    def _running_jobs(self, session_id: str) -> list[Job]:
        return [job for job in self._jobs.list(states=set(ACTIVE_STATES)) if job.session_id == session_id]

    async def _run_turn(self, request: TurnRequest) -> None:
        context = TurnContext(request)
        self._active[request.session_id] = context
        self._bus.publish(
            make_event("turn.start", session_id=request.session_id, turn_id=request.turn_id, kind=request.kind)
        )
        self._memory.active_session = request.session_id
        await self._memory.append_turn(
            request.session_id,
            {"role": "user", "ts": now_iso(), "text": request.text, "source": request.source},
        )
        messages = await self._build_messages(request)
        tools = self._gateway.tool_specs_for_model(request.turn_id)
        reason = "complete"
        try:
            while True:
                tool_calls_seen = None
                # A thinking model spends the cap on reasoning and returns an
                # empty answer, so 0 means "no cap"; brevity is the prompt's job.
                cap = self._cfg.audio.voice_max_tokens
                max_tokens = cap if request.source == "voice" and cap > 0 else None
                async for event in self._llm.stream(
                    messages, tools, cancel=context.cancel, max_tokens=max_tokens
                ):
                    if context.cancel.is_set():
                        reason = "interrupted"
                        break
                    if isinstance(event, TextDelta):
                        context.display.append(event.text)
                        self._bus.publish(
                            make_event(
                                "assistant.delta",
                                session_id=request.session_id,
                                turn_id=request.turn_id,
                                text=event.text,
                            )
                        )
                    elif isinstance(event, ToolCalls):
                        tool_calls_seen = event.calls
                    elif isinstance(event, Usage):
                        pass
                    elif isinstance(event, Done):
                        reason = "complete"
                        if event.reason == "cancelled":
                            reason = "interrupted"
                        elif event.reason != "complete":
                            reason = "error"
                        break
                if reason != "complete" or tool_calls_seen is None:
                    break
                context.tool_rounds += 1
                if context.tool_rounds > self._cfg.tools.max_tool_rounds:
                    reason = "budget"
                    break
                outcome = await self._run_tools(context, messages, tool_calls_seen)
                if outcome == "suspended":
                    reason = "suspended"
                    break
                if outcome == "cancelled":
                    reason = "interrupted"
                    break
                reason = "complete"
        finally:
            await self._finalize(context, reason)

    def _is_inline(self, name: str) -> bool:
        return any(fnmatch.fnmatchcase(name, pattern) for pattern in self._cfg.tools.inline)

    async def _wait_inline(self, context: TurnContext, job_id: str) -> tuple[Job | None, bool]:
        waiter = asyncio.create_task(self._jobs.wait(job_id, self._cfg.tools.inline_timeout_ms))
        stop = asyncio.create_task(context.cancel.wait())
        cancelled = False
        try:
            done, _ = await asyncio.wait({waiter, stop}, return_when=asyncio.FIRST_COMPLETED)
            cancelled = waiter not in done
        finally:
            stop.cancel()
            if not waiter.done():
                waiter.cancel()
        if cancelled:
            return None, True
        return waiter.result(), False

    async def _run_tools(self, context: TurnContext, messages: list[Message], calls: Any) -> str:
        title = calls[0].name if len(calls) == 1 else f"{calls[0].name} +{len(calls) - 1}"
        job = await self._jobs.create(
            session_id=context.request.session_id,
            turn_id=context.request.turn_id,
            title=title,
            runner=ToolRunner(list(calls), title),
            budget=Budget(max_steps=max(len(calls), 1)),
            origin_session=context.request.session_id,
            frontend=context.request.source,
        )
        template = _ack_template(calls[0].name)
        waited = await self._jobs.wait(job.job_id, self._cfg.narration.ack_threshold_ms)
        if waited is None:
            self._narration.acknowledge(
                turn_id=context.request.turn_id,
                job_id=job.job_id,
                template_key=template,
                session_id=context.request.session_id,
            )
            if self._is_inline(calls[0].name):
                waited, cancelled = await self._wait_inline(context, job.job_id)
                if cancelled:
                    await self._jobs.cancel(job.job_id, reason="turn-cancelled")
                    return "cancelled"
            if waited is None:
                self._suspended[context.request.turn_id] = job.job_id
                return "suspended"
        messages.append(
            {
                "role": "assistant",
                "content": "".join(context.display),
                "tool_calls": [
                    {
                        "id": call.call_id,
                        "type": "function",
                        "function": {"name": call.name, "arguments": _json(call.arguments)},
                    }
                    for call in calls
                ],
            }
        )
        payload = job.result.payload if job.result else []
        for index, call in enumerate(calls):
            item = payload[index] if isinstance(payload, list) and index < len(payload) else {}
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.call_id,
                    "name": call.name,
                    "content": str(item.get("content", "")),
                }
            )
        return "continue"

    async def _run_report(self, request: TurnRequest) -> None:
        context = TurnContext(request)
        self._active[request.session_id] = context
        self._bus.publish(
            make_event("turn.start", session_id=request.session_id, turn_id=request.turn_id, kind=request.kind)
        )
        reason = "complete"
        messages = await self._build_messages(request)
        try:
            async for event in self._llm.stream(messages, None, cancel=context.cancel):
                if isinstance(event, TextDelta):
                    context.display.append(event.text)
                elif isinstance(event, Done):
                    if event.reason not in ("complete", "cancelled"):
                        reason = "error"
                    break
        finally:
            text = await self._finalize(context, reason)
            self._bus.publish(
                make_event(
                    "job.report",
                    session_id=request.session_id,
                    job_ids=request.job_ids,
                    turn_id=request.turn_id,
                    text=text,
                )
            )
            if self._frontends() == 0:
                self._narration.deliver_later(
                    job_ids=request.job_ids, text=text, session_id=request.session_id
                )
            for job_id in request.job_ids:
                job = self._jobs.get(job_id)
                if job is not None:
                    job.delivered = True
            self._active.pop(request.session_id, None)

    async def _finalize(self, context: TurnContext, reason: str, *, publish_end: bool = True) -> str:
        request = context.request
        if reason in ("error", "budget") and not context.display:
            fallback = self._narration.phrases("error", "budget" if reason == "budget" else "llm")
            context.display.append(fallback)
            self._bus.publish(
                make_event(
                    "assistant.delta",
                    session_id=request.session_id,
                    turn_id=request.turn_id,
                    text=fallback,
                )
            )
        display_text = "".join(context.display)
        spoken = await self._narration.close_turn(request.turn_id)
        if request.source == "voice" and display_text.strip():
            spoken = f"{spoken}{display_text}".strip()
        await self._memory.append_turn(
            request.session_id,
            {
                "role": "assistant",
                "ts": now_iso(),
                "turn_id": request.turn_id,
                "kind": request.kind,
                "reason": reason,
                "display_text": display_text,
                "spoken_text": spoken,
                "interrupted": reason == "interrupted",
                "spoken_chars": len(spoken),
                "tool_calls": context.tool_rounds,
            },
        )
        if publish_end:
            self._bus.publish(
                make_event(
                    "assistant.end",
                    session_id=request.session_id,
                    turn_id=request.turn_id,
                    kind=request.kind,
                    display_text=display_text,
                    spoken_text=spoken,
                    interrupted=reason == "interrupted",
                    spoken_chars=len(spoken),
                )
            )
            self._bus.publish(
                make_event(
                    "turn.end",
                    session_id=request.session_id,
                    turn_id=request.turn_id,
                    reason=reason,
                    tool_calls=context.tool_rounds,
                    duration_ms=int((time.monotonic() - context.started) * 1000),
                )
            )
        self._active.pop(request.session_id, None)
        self._memory.active_session = None
        return display_text if request.kind == "report" else spoken

    async def job_finished(self, job: Job) -> None:
        if job.claimed_by_turn is not None:
            return
        pending = self._pending_reports.setdefault(job.session_id, [])
        pending.append(job.job_id)
        timer = self._report_timers.pop(job.session_id, None)
        if timer is not None:
            timer.cancel()
        self._report_timers[job.session_id] = asyncio.create_task(self._flush_reports(job.session_id))

    async def _flush_reports(self, session_id: str) -> None:
        try:
            await asyncio.sleep(self._cfg.narration.report_coalesce_ms / 1000)
        except asyncio.CancelledError:
            return
        job_ids = self._pending_reports.pop(session_id, [])
        if not job_ids:
            return
        source = "cli"
        for job_id in job_ids:
            job = self._jobs.get(job_id)
            if job is not None:
                source = job.frontend
                break
        await self._enqueue(TurnRequest("report", new_id(), session_id, job_ids=job_ids, source=source))


def _looks_english(text: str) -> bool:
    cjk = sum(1 for char in text if "\u4e00" <= char <= "\u9fff")
    letters = sum(1 for char in text if char.isascii() and char.isalpha())
    return letters > cjk


def _json(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False)


def _ack_template(name: str) -> str:
    tool = name.split(".", 1)[-1]
    for prefix, template in ACK_TEMPLATES.items():
        if tool.startswith(prefix):
            return template
    return "search"
