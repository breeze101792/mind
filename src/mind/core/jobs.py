"""Background jobs: registry, runners, budgets, cancellation, journal."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Protocol

from .bus import EventBus, make_event, now_iso
from .config import Config
from .llm.base import ToolCall
from .memory.store import Memory, new_id

TERMINAL_STATES = frozenset({"done", "failed", "cancelled", "orphaned"})
CANCEL_GRACE_S = 2.0
PROGRESS_TICK_S = 1.0
ACTIVE_STATES = frozenset({"queued", "running", "waiting_permission"})
SUMMARY_TRUNCATION_MARK = "[truncated]"
SESSION_TOOL_SUMMARY_CHARS = 512


@dataclass(frozen=True)
class Budget:
    max_steps: int = 8
    timeout_ms: int = 120000
    token_budget: int = 100000


@dataclass
class JobResult:
    ok: bool
    summary: str = ""
    payload: Any = None
    partial: bool = False


@dataclass
class Job:
    job_id: str
    session_id: str
    turn_id: str
    title: str
    state: str
    budget: Budget
    created_at: str
    started_at: str | None = None
    ended_at: str | None = None
    steps_used: int = 0
    tokens_used: int = 0
    result: JobResult | None = None
    error: dict[str, str] | None = None
    claimed_by_turn: str | None = None
    waiter_turn_id: str | None = None
    delivered: bool = False
    degraded: bool = False
    frontend: str = "cli"

    @property
    def partial(self) -> bool:
        return bool(self.result and self.result.partial)


@dataclass
class RunContext:
    gateway: Any
    memory: Memory
    cancel: asyncio.Event
    origin_session: str
    frontend: str
    turn_id: str
    job: Job
    progress: Callable[[], None]
    provider: Any = None
    cfg: Any = None


class Runner(Protocol):
    kind: str

    async def run(self, job: Job, ctx: RunContext) -> JobResult: ...


class ToolRunner:
    kind = "tool"

    def __init__(self, calls: list[ToolCall], title: str) -> None:
        self.calls = calls
        self.title = title

    async def run(self, job: Job, ctx: RunContext) -> JobResult:
        summaries: list[dict[str, Any]] = []
        for call in self.calls:
            if ctx.cancel.is_set():
                return JobResult(False, "cancelled before completion", summaries, partial=True)
            if job.steps_used >= job.budget.max_steps:
                return JobResult(True, "step budget exhausted", summaries, partial=True)
            job.steps_used += 1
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
            summaries.append(
                {
                    "call_id": call.call_id,
                    "name": call.name,
                    "ok": outcome.ok,
                    "bytes": outcome.bytes,
                    "content": outcome.content,
                    "structured": outcome.structured,
                    "error": outcome.error_code,
                }
            )
            await ctx.memory.append_turn(
                job.session_id,
                {
                    "role": "tool",
                    "ts": now_iso(),
                    "call_id": call.call_id,
                    "server": call.name.split(".", 1)[0],
                    "tool": call.name.split(".", 1)[1] if "." in call.name else call.name,
                    "args_digest": str(hash(json.dumps(call.arguments, sort_keys=True))),
                    "ok": outcome.ok,
                    "bytes": outcome.bytes,
                    "summary": outcome.content[:SESSION_TOOL_SUMMARY_CHARS],
                },
            )
            if not outcome.ok and outcome.error_code in ("ERR-GW-003", "ERR-GW-002"):
                break
        ok = all(item["ok"] for item in summaries) if summaries else True
        head = _job_summary(summaries, ctx.cfg.reports.max_chars) if summaries else ""
        return JobResult(ok, head or "no result", summaries)


def _job_summary(summaries: list[dict[str, Any]], max_chars: int) -> str:
    text = summaries[0]["content"]
    for item in summaries:
        structured = item["structured"]
        nested = structured.get("summary") if isinstance(structured, dict) else None
        if isinstance(nested, str) and nested:
            text = nested
            break
    if len(text) <= max_chars:
        return text
    return text[: max_chars - len(SUMMARY_TRUNCATION_MARK)] + SUMMARY_TRUNCATION_MARK


OnFinished = Callable[[Job], Awaitable[None]]


class JobManager:
    def __init__(self, cfg: Config, bus: EventBus, narration: Any, memory: Memory) -> None:
        self._cfg = cfg
        self._bus = bus
        self._narration = narration
        self._memory = memory
        self._jobs: dict[str, Job] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._runners: dict[str, Runner] = {}
        self._semaphore = asyncio.Semaphore(3)
        self._on_finished: OnFinished | None = None
        self._journal_dir = cfg.data_dir / "jobs"
        self._gateway: Any | None = None
        self._monotonic: dict[str, float] = {}

    def on_finished(self, callback: OnFinished) -> None:
        self._on_finished = callback

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def list(self, *, states: set[str] | None = None) -> list[Job]:
        jobs = sorted(self._jobs.values(), key=lambda job: job.created_at)
        if states is None:
            return jobs
        return [job for job in jobs if job.state in states]

    async def create(
        self,
        *,
        session_id: str,
        turn_id: str,
        title: str,
        runner: Runner,
        budget: Budget | None = None,
        origin_session: str | None = None,
        frontend: str = "cli",
    ) -> Job:
        job = Job(
            job_id=new_id(),
            session_id=session_id,
            turn_id=turn_id,
            title=title,
            state="queued",
            budget=budget or Budget(),
            created_at=now_iso(),
            frontend=frontend,
        )
        self._jobs[job.job_id] = job
        self._runners[job.job_id] = runner
        self._write_journal(job)
        self._narration.note_job_started(job.job_id)
        self._bus.publish(
            make_event(
                "job.update",
                session_id=session_id,
                job_id=job.job_id,
                title=job.title,
                state=job.state,
                elapsed_ms=0,
            )
        )
        origin = origin_session or session_id
        context = RunContext(
            gateway=self._gateway,
            memory=self._memory,
            cancel=asyncio.Event(),
            origin_session=origin,
            frontend=frontend,
            turn_id=turn_id,
            job=job,
            progress=lambda: self._report_progress(job, session_id),
            cfg=self._cfg,
        )
        task = asyncio.create_task(self._run(job, runner, context))
        self._tasks[job.job_id] = task
        return job

    async def _run(self, job: Job, runner: Runner, ctx: RunContext) -> None:
        async with self._semaphore:
            if job.state in ("cancelled", "orphaned"):
                return
            self._monotonic[job.job_id] = time.monotonic()
            job.started_at = now_iso()
            self._transition(job, "running")
            ticker = asyncio.create_task(self._tick(ctx))
            try:
                result = await asyncio.wait_for(runner.run(job, ctx), timeout=job.budget.timeout_ms / 1000)
                job.result = result
                self._transition(job, "done")
            except asyncio.CancelledError:
                job.result = JobResult(False, "cancelled", partial=True)
                self._transition(job, "cancelled")
                raise
            except asyncio.TimeoutError:
                job.result = JobResult(False, "timed out", partial=True)
                self._transition(job, "failed")
            except Exception as exc:
                job.error = {"code": "ERR-JOB-001", "message": f"{type(exc).__name__}: {exc}"}
                job.result = JobResult(False, str(job.error["message"]), partial=True)
                self._transition(job, "failed")
            finally:
                ticker.cancel()
                job.ended_at = now_iso()
                await self._narration.close_job(job.job_id)
                self._write_journal(job)

    async def _tick(self, ctx: RunContext) -> None:
        while True:
            await asyncio.sleep(PROGRESS_TICK_S)
            ctx.progress()

    def _transition(self, job: Job, state: str) -> None:
        job.state = state
        self._write_journal(job)
        started = self._monotonic.get(job.job_id)
        elapsed = int((time.monotonic() - started) * 1000) if started else 0
        self._bus.publish(
            make_event(
                "job.update",
                session_id=job.session_id,
                job_id=job.job_id,
                title=job.title,
                state=state,
                elapsed_ms=max(elapsed, 0),
                steps_used=job.steps_used,
            )
        )
        if state in TERMINAL_STATES:
            if job.waiter_turn_id is not None:
                job.claimed_by_turn = job.waiter_turn_id
            elif self._on_finished is not None:
                asyncio.create_task(self._on_finished(job))

    async def wait(self, job_id: str, timeout_ms: int) -> Job | None:
        job = self._jobs.get(job_id)
        if job is None:
            return None
        job.waiter_turn_id = job.turn_id
        task = self._tasks.get(job_id)
        if task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=timeout_ms / 1000)
            except asyncio.TimeoutError:
                if job.state not in TERMINAL_STATES:
                    job.waiter_turn_id = None
                    return None
        if job.state in TERMINAL_STATES:
            job.claimed_by_turn = job.turn_id
            return job
        job.waiter_turn_id = None
        return None

    async def cancel(self, job_id: str, *, reason: str = "user") -> None:
        job = self._jobs.get(job_id)
        if job is None or job.state in TERMINAL_STATES:
            return
        self._gateway_broker().cancel_pending_for_job(job_id)
        task = self._tasks.get(job_id)
        if task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=CANCEL_GRACE_S)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        if job.state not in TERMINAL_STATES:
            job.result = JobResult(False, f"cancelled: {reason}", partial=True)
            self._transition(job, "cancelled")

    def _report_progress(self, job: Job, session_id: str) -> None:
        started = self._monotonic.get(job.job_id)
        if started is None:
            return
        elapsed_ms = int((time.monotonic() - started) * 1000)
        self._narration.progress(job_id=job.job_id, elapsed_ms=elapsed_ms, session_id=session_id)

    def _gateway_broker(self) -> Any:
        gateway = getattr(self, "_gateway", None)
        return gateway.broker if gateway is not None else _NullBroker()

    def set_gateway(self, gateway: Any) -> None:
        self._gateway = gateway

    async def cancel_all(self) -> None:
        for job_id in list(self._tasks):
            await self.cancel(job_id, reason="shutdown")

    async def recover(self) -> list[Job]:
        recovered: list[Job] = []
        if not self._journal_dir.exists():
            return recovered
        for path in sorted(self._journal_dir.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if data.get("state") not in ACTIVE_STATES:
                continue
            job = Job(
                job_id=data["job_id"],
                session_id=data["session_id"],
                turn_id=data.get("turn_id", ""),
                title=data.get("title", ""),
                state="orphaned",
                budget=Budget(),
                created_at=data.get("created_at", now_iso()),
            )
            self._jobs[job.job_id] = job
            self._write_journal(job)
            recovered.append(job)
        return recovered

    def _write_journal(self, job: Job) -> None:
        try:
            self._journal_dir.mkdir(parents=True, exist_ok=True)
            payload = {
                "schema_version": 1,
                "job_id": job.job_id,
                "session_id": job.session_id,
                "turn_id": job.turn_id,
                "title": job.title,
                "state": job.state,
                "created_at": job.created_at,
                "started_at": job.started_at,
                "ended_at": job.ended_at,
                "steps_used": job.steps_used,
                "summary": job.result.summary if job.result else None,
            }
            path: Path = self._journal_dir / f"{job.job_id}.json"
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        except OSError:
            job.degraded = True


class _NullBroker:
    def cancel_pending_for_job(self, job_id: str) -> int:
        return 0
