"""Turn state machine and the agent loop."""

from __future__ import annotations

import asyncio
import fnmatch
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .bus import EventBus, make_event, now_iso
from .compression import (
    CUT_MARKER_EN,
    CUT_MARKER_ZH,
    SUMMARY_MARKER,
    SUMMARY_SYSTEM_PREFIX,
    Compressor,
    PromptBudget,
    Unit,
    estimate_messages,
    fit,
    group_turns,
    heard_text,
)
from .config import Config
from .jobs import ACTIVE_STATES, Budget, Job, JobManager, ToolRunner
from .llm.base import Done, Message, Provider, TextDelta, ToolCalls, Usage
from .memory.index import Passage
from .memory.store import (
    PLAYBACK_COMPLETE,
    PLAYBACK_REASONS,
    REPORT_REF_PREFIX_INLINE,
    Memory,
    SummaryRecord,
    TurnView,
    new_id,
)
from .narration import Narration
from .tools.gateway import ToolGateway

from .prompts import WARM_SHORT as SYSTEM_PROMPT

log = logging.getLogger(__name__)

ACK_TEMPLATES = {"fs_": "read", "grep": "search", "find": "search"}

STATE_IDLE = "idle"
STATE_THINKING = "thinking"
STATE_SUSPENDED = "suspended"

MAX_QUEUE = 5
# An answer is bounded by the model's output budget; a larger position is a
# malformed report, not a cut point worth clamping.
MAX_HEARD_CHARS = 100_000
LOG_ID_CHARS = 32

SPAWN_TOOL = "subagent.spawn"
PAYLOAD_TITLE_CHARS = 60
PAYLOAD_LINE_JOIN = " / "
PAYLOAD_FIELD_PREFIXES = (
    "-",
    "結論:",
    "結論：",
    "來源:",
    "來源：",
    "未確認:",
    "未確認：",
    "已讀取:",
    "已讀取：",
)
JOB_ID_SHORT_CHARS = 8
RETRIEVAL_BRIEF_CHARS = 120
ITEM_INDENT = "  "
ITEM_SEPARATOR = "；"
CONCLUSION_LABEL = "結論"
RESULT_LABEL = "結果"
SOURCES_LABEL = "來源"
UNRESOLVED_LABEL = "未確認"
FETCHED_LABEL = "已讀取"
NO_SOURCES_TEXT = "(未附來源)"
NO_ANSWER_TEXT = "(no answer)"
NO_RESULT_TEXT = "(no result)"
JSON_START_CHARS = ("{", "[")
PARTIAL_MARKER = "partial=true"
FETCH_COUNT_FORMAT = "{tool} ×{total}"
FETCH_DETAIL_FORMAT = "{tool} ×{total}（成功 {ok}，失敗 {fail}）"
SOURCE_NAME_MIN_CHARS = 2
SOURCE_CLAUSE_ZH = "依子代理所述，來源：{name}。"
SOURCE_CLAUSE_EN = " According to the subagent, source: {name}."

PASSAGE_LABELS = {
    "user": "使用者說過的話",
    "assistant": "自己說過的話，未查證",
    "memory": "記憶",
    "note": "筆記",
    "report": "查證過的記錄（附來源）",
}


@dataclass
class TurnRequest:
    kind: str
    turn_id: str
    session_id: str
    text: str = ""
    source: str = "cli"
    job_ids: list[str] = field(default_factory=list)
    hold_expired: bool = False
    settled: bool = False


@dataclass
class TurnContext:
    request: TurnRequest
    cancel: asyncio.Event = field(default_factory=asyncio.Event)
    display: list[str] = field(default_factory=list)
    tool_rounds: int = 0
    started: float = field(default_factory=time.monotonic)
    user_seq: int = 0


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
        compression: Compressor,
        frontends: Callable[[], int] | None = None,
    ) -> None:
        self._cfg = cfg
        self._bus = bus
        self._llm = llm
        self._gateway = gateway
        self._jobs = jobs
        self._narration = narration
        self._memory = memory
        self._compression = compression
        self._frontends = frontends or (lambda: 1)
        self._queues: dict[str, asyncio.Queue[TurnRequest]] = {}
        self._workers: dict[str, asyncio.Task[None]] = {}
        self._active: dict[str, TurnContext] = {}
        self._suspended: dict[str, str] = {}
        self._queued: dict[str, set[str]] = {}
        self._cancelled_queued: set[str] = set()
        self._last_finalised: dict[str, str] = {}
        self._pending_reports: dict[str, list[str]] = {}
        self._report_timers: dict[str, asyncio.Task[None]] = {}
        self._report_hold_since: dict[str, float] = {}
        self._input_open: dict[str, asyncio.Event] = {}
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
        """Queue a user turn, adopting any background result the user has not heard yet.

        The returned id is allocated even when the queue rejects the turn
        (`ERR-AGT-006`); an adopted batch is put back in that case.
        """
        job_ids = self._take_pending(session_id)
        request = TurnRequest("user", new_id(), session_id, text=text, source=source, job_ids=job_ids)
        if not await self._enqueue(request) and job_ids:
            self._restore_pending(session_id, job_ids)
        return request.turn_id

    def note_input_state(self, *, session_id: str, capturing: bool) -> None:
        """Record whether the user is mid-utterance; only report turns consult it."""
        gate = self._input_gate(session_id)
        if capturing:
            gate.clear()
        else:
            gate.set()

    async def cancel(self, session_id: str, turn_id: str) -> None:
        context = self._active.get(session_id)
        if context is not None and context.request.turn_id == turn_id:
            context.cancel.set()
            return
        job_id = self._suspended.pop(turn_id, None)
        if job_id is not None:
            job = self._jobs.get(job_id)
            if job is not None:
                # The turn is gone, so the job's result must not become a report turn.
                job.claimed_by_turn = job.turn_id
            await self._jobs.cancel(job_id, reason="turn-cancelled")
            return
        # A queued turn is checked before the finalised marker: a suspended turn
        # is finalised too, so finalised alone does not mean "playing back".
        if turn_id in self._queued.get(session_id, ()):
            self._cancelled_queued.add(turn_id)
            return
        # A finalised turn is being played back; only `note_playback` reports it.
        # Never infer this from `_active`/`_suspended`: a queued turn looks identical.
        if self._last_finalised.get(session_id) == turn_id:
            return

    async def note_playback(
        self, *, session_id: str, turn_id: str, heard_chars: int, reason: str
    ) -> None:
        turn = _log_id(turn_id)
        if isinstance(heard_chars, bool) or not isinstance(heard_chars, int):
            log.warning("ignored playback report for turn %s: heard_chars is not an integer", turn)
            return
        if heard_chars > MAX_HEARD_CHARS:
            log.warning(
                "ignored playback report for turn %s: heard_chars %d over the %d limit",
                turn,
                heard_chars,
                MAX_HEARD_CHARS,
            )
            return
        context = self._active.get(session_id)
        view: TurnView | None = None
        if context is None or context.request.turn_id != turn_id:
            # An active turn has no assistant record yet: it is written at finalise.
            view = await self._assistant_view(session_id, turn_id)
            if view is None and self._last_finalised.get(session_id) != turn_id:
                log.warning(
                    "ignored playback report for turn %s outside session %s",
                    turn,
                    _log_id(session_id),
                )
                return
        heard = max(heard_chars, 0)
        if view is not None and heard > len(view.display_text):
            log.warning(
                "playback report clamped: %s > %s characters", heard, len(view.display_text)
            )
            heard = len(view.display_text)
        if reason not in PLAYBACK_REASONS:
            reason = PLAYBACK_COMPLETE
        written = await self._memory.append_playback(
            session_id, turn_id=turn_id, heard_chars=heard, reason=reason
        )
        if not written:
            log.info("playback report for turn %s not recorded (duplicate or no session file)", turn)

    async def _assistant_view(self, session_id: str, turn_id: str) -> TurnView | None:
        # Off the loop: the read is up to 256 KiB and arrives from a socket.
        views = await asyncio.to_thread(self._memory.load_recent_turns, session_id)
        for view in views:
            if view.role == "assistant" and view.turn_id == turn_id:
                return view
        return None

    async def _enqueue(self, request: TurnRequest) -> bool:
        queue = self._queues.get(request.session_id)
        if queue is None:
            queue = asyncio.Queue()
            self._queues[request.session_id] = queue
            self._workers[request.session_id] = asyncio.create_task(self._worker(request.session_id, queue))
        if queue.qsize() >= MAX_QUEUE:
            self._bus.publish(
                make_event("error", session_id=request.session_id, code="ERR-AGT-006", message="turn queue full")
            )
            return False
        self._queued.setdefault(request.session_id, set()).add(request.turn_id)
        await queue.put(request)
        return True

    def _input_gate(self, session_id: str) -> asyncio.Event:
        """Set means "the user is not talking": a report turn may start."""
        gate = self._input_open.get(session_id)
        if gate is None:
            gate = asyncio.Event()
            gate.set()
            self._input_open[session_id] = gate
        return gate

    def _arm_flush(self, session_id: str) -> None:
        timer = self._report_timers.pop(session_id, None)
        if timer is not None:
            timer.cancel()
        self._report_timers[session_id] = asyncio.create_task(self._flush_reports(session_id))

    def _take_pending(self, session_id: str) -> list[str]:
        """Remove and return the batch; the only taker, so a job is never reported twice."""
        timer = self._report_timers.pop(session_id, None)
        if timer is not None and timer is not asyncio.current_task():
            timer.cancel()
        return self._pending_reports.pop(session_id, [])

    def _restore_pending(self, session_id: str, job_ids: list[str]) -> None:
        """A batch was taken but not reported: put it back, at the front, and retry."""
        if not job_ids:
            return
        pending = self._pending_reports.setdefault(session_id, [])
        pending[:0] = job_ids
        self._report_hold_since.setdefault(session_id, time.monotonic())
        self._arm_flush(session_id)

    def _dequeued(self, request: TurnRequest) -> None:
        """The turn left the queue: it can no longer be tombstoned."""
        queued = self._queued.get(request.session_id)
        if queued is None:
            return
        queued.discard(request.turn_id)
        if not queued:
            self._queued.pop(request.session_id, None)

    async def _worker(self, session_id: str, queue: asyncio.Queue[TurnRequest]) -> None:
        while not self._closing.is_set():
            request = await queue.get()
            self._dequeued(request)
            if request.turn_id in self._cancelled_queued:
                self._cancelled_queued.discard(request.turn_id)
                self._restore_pending(request.session_id, request.job_ids)
                continue
            if (
                request.kind == "report"
                and not request.hold_expired
                and not self._input_gate(request.session_id).is_set()
            ):
                # Queued while the user was quiet, reached the front while he is talking.
                # A batch that already waited out its hold window is past that rule.
                self._restore_pending(request.session_id, request.job_ids)
                continue
            try:
                if request.kind == "user":
                    await self._run_turn(request)
                else:
                    await self._run_report(request)
            except Exception as exc:
                if request.job_ids and not request.settled:
                    self._restore_pending(request.session_id, request.job_ids)
                self._bus.publish(
                    make_event(
                        "error",
                        session_id=session_id,
                        code="ERR-AGT-001",
                        message=f"{type(exc).__name__}: {exc}",
                        retryable=False,
                    )
                )

    async def _build_units(
        self, request: TurnRequest, summary: SummaryRecord | None, user_seq: int
    ) -> list[Unit]:
        units: list[Unit] = [
            Unit("system", ({"role": "system", "content": SYSTEM_PROMPT},), "pin"),
            Unit(
                "env",
                (
                    {
                        "role": "system",
                        "content": (
                            f"Now: {now_iso()}. Working directory: {self._cfg.path.parent}. "
                            "Answer in the language the user used."
                        ),
                    },
                ),
                "pin",
            ),
        ]
        memory_block = self._memory.load_permanent()
        if memory_block:
            units.append(
                Unit("memory", ({"role": "system", "content": f"Permanent memory:\n{memory_block}"},), "pin")
            )
        retrieved = await self._retrieve(request)
        if retrieved:
            units.append(Unit("retrieval", ({"role": "system", "content": retrieved},), "drop"))
        if self._running_jobs(request.session_id):
            units.append(
                Unit(
                    "jobs",
                    (
                        {
                            "role": "system",
                            "content": (
                                "A background lookup for this session is still running. If the user asks "
                                "whether it is done, say it is still running and that you will report when it "
                                "finishes. Do not start another lookup for the same question."
                            ),
                        },
                    ),
                    "pin",
                )
            )
        if request.kind == "user":
            language = "English" if _looks_english(request.text) else "Chinese"
            units.append(
                Unit(
                    "language",
                    ({"role": "system", "content": f"The user's message is in {language}. Reply in {language}."},),
                    "pin",
                )
            )
            if request.source == "voice" and not request.job_ids:
                units.append(
                    Unit(
                        "voice",
                        (
                            {
                                "role": "system",
                                "content": "This is a spoken conversation. Answer in one short sentence, at most two. "
                                "Say what matters, not how you found it. No lists, no headings, no code.",
                            },
                        ),
                        "pin",
                    )
                )
        if summary is not None:
            units.append(
                Unit(
                    "summary",
                    (
                        {
                            "role": "system",
                            "content": f"{SUMMARY_SYSTEM_PREFIX}{summary.text.strip()}\n{SUMMARY_MARKER}",
                        },
                    ),
                    "pin",
                )
            )
        since_seq = summary.covers[1] + 1 if summary is not None else 1
        views = await asyncio.to_thread(self._memory.load_recent_turns, request.session_id, since_seq)
        views = [view for view in views if view.seq != user_seq]
        groups = group_turns(views)
        split = max(len(groups) - self._cfg.context.min_recent_turns, 0)
        for group in groups[:split]:
            messages = tuple(_history_messages(group))
            if messages:
                units.append(Unit("history", messages, "drop"))
        reserved = tuple(_history_messages([turn for group in groups[split:] for turn in group]))
        if reserved:
            units.append(Unit("reserved", reserved, "pin"))
        if request.job_ids:
            units.append(
                Unit(
                    "report",
                    (
                        {
                            "role": "system",
                            "content": _report_intro(request) + self._report_payload(request.job_ids),
                        },
                    ),
                    "pin",
                )
            )
            if request.kind == "report" and request.source == "voice":
                units.append(
                    Unit(
                        "report-voice",
                        (
                            {
                                "role": "system",
                                "content": "This is spoken: say the outcome in one or two short sentences. "
                                "Keep the source name and any unconfirmed items.",
                            },
                        ),
                        "pin",
                    )
                )
        if request.kind == "user":
            units.append(Unit("user", ({"role": "user", "content": request.text},), "pin"))
        return units

    def _prepare(
        self, units: list[Unit], tools: list[Any] | None, session_id: str, user_seq: int = 0
    ) -> tuple[list[Message], int]:
        """Estimate before every stream: schedule compression, then fit if over."""
        messages = _flatten_units(units)
        estimate = estimate_messages(messages, tools or ())
        budget = PromptBudget.from_config(self._cfg, getattr(self._llm, "calibration_ratio", 1.0))
        if budget.effective(estimate) >= budget.trigger:
            # The compressor cannot see the system prompt, retrieval, report or
            # schemas; the summary unit and the reserved history are added by
            # choose_span itself, so they must not be counted twice.
            fixed = estimate_messages(
                [
                    message
                    for unit in units
                    if unit.label not in ("summary", "reserved", "history")
                    for message in unit.messages
                ],
                tools or (),
            )
            self._compression.schedule(
                session_id, fixed_tokens=fixed, exclude_seq=user_seq or None
            )
        if budget.effective(estimate) >= budget.limit:
            messages = fit(units, budget, tools or ())
            estimate = estimate_messages(messages, tools or ())
            if budget.effective(estimate) > budget.limit:
                log.error(
                    "ERR-AGT-005: prompt still over budget after fit (%d tokens)", budget.effective(estimate)
                )
        return messages, estimate

    async def _retrieve(self, request: TurnRequest) -> str:
        query = request.text
        if request.kind == "report":
            query = self._report_query(request.job_ids)
        if not query.strip():
            return ""
        passages = await asyncio.to_thread(self._memory.search_for_turn, query)
        lines = [_render_passage(passage) for passage in passages]
        if not lines:
            return ""
        return (
            "Excerpts from earlier sessions (history, not memory). Cite the id when you rely on it:\n"
            + "\n".join(lines)
        )

    def _report_query(self, job_ids: list[str]) -> str:
        parts: list[str] = []
        for job_id in job_ids:
            job = self._jobs.get(job_id)
            if job is None:
                continue
            brief = self._job_brief(job)[:RETRIEVAL_BRIEF_CHARS]
            if brief.strip():
                parts.append(brief)
        return " ".join(parts)

    def _job_brief(self, job: Job) -> str:
        for item in self._payload_items(job):
            structured = item.get("structured")
            if item.get("name") == SPAWN_TOOL and isinstance(structured, dict):
                brief = structured.get("brief")
                if isinstance(brief, str) and brief.strip():
                    return brief
        return job.title

    def _payload_items(self, job: Job) -> list[dict[str, Any]]:
        payload = job.result.payload if job.result else None
        if not isinstance(payload, list):
            return [{}]
        items = [item for item in payload if isinstance(item, dict)]
        return items or [{}]

    def _report_payload(self, job_ids: list[str]) -> str:
        blocks: list[str] = []
        for job_id in job_ids:
            job = self._jobs.get(job_id)
            if job is None:
                continue
            fallback = job.result.summary if job.result else "no result"
            for item in self._payload_items(job):
                blocks.append(
                    _render_payload_item(
                        item,
                        title=job.title or job_id,
                        state=job.state,
                        fallback=fallback,
                        job_id=job.job_id,
                    )
                )
        return "\n".join(blocks) or NO_RESULT_TEXT

    def _source_names(self, job_ids: list[str]) -> list[str]:
        names: list[str] = []
        for job_id in job_ids:
            job = self._jobs.get(job_id)
            if job is None:
                continue
            for item in self._payload_items(job):
                structured = item.get("structured")
                if item.get("name") != SPAWN_TOOL or not isinstance(structured, dict):
                    continue
                for source in structured.get("sources") or ():
                    if not isinstance(source, dict):
                        continue
                    name = source.get("name")
                    if not isinstance(name, str):
                        continue
                    name = name.strip()
                    if len(name) >= SOURCE_NAME_MIN_CHARS and name not in names:
                        names.append(name)
        return names

    def _source_clause(self, job_ids: list[str], display_text: str) -> str:
        names = self._source_names(job_ids)
        if not names:
            return ""
        answer = _squash(display_text)
        if any(_squash(name) in answer for name in names):
            return ""
        name = names[0]
        if _looks_english(display_text):
            return SOURCE_CLAUSE_EN.format(name=name)
        return SOURCE_CLAUSE_ZH.format(name=name)

    def _report_ids(self, job_ids: list[str]) -> list[str]:
        ids: list[str] = []
        for job_id in job_ids:
            job = self._jobs.get(job_id)
            if job is None:
                continue
            for item in self._payload_items(job):
                structured = item.get("structured")
                if not isinstance(structured, dict):
                    continue
                report_id = structured.get("report_id")
                if isinstance(report_id, str) and report_id and report_id not in ids:
                    ids.append(report_id)
        return ids

    def _running_jobs(self, session_id: str) -> list[Job]:
        return [job for job in self._jobs.list(states=set(ACTIVE_STATES)) if job.session_id == session_id]

    async def _run_turn(self, request: TurnRequest) -> None:
        context = TurnContext(request)
        self._active[request.session_id] = context
        self._compression.preempt(request.session_id)
        self._bus.publish(
            make_event("turn.start", session_id=request.session_id, turn_id=request.turn_id, kind=request.kind)
        )
        self._memory.active_session = request.session_id
        context.user_seq = await self._memory.append_turn(
            request.session_id,
            {"role": "user", "ts": now_iso(), "text": request.text, "source": request.source},
        )
        reason = "complete"
        try:
            summary = await asyncio.to_thread(self._memory.load_summary, request.session_id)
            units = await self._build_units(request, summary, context.user_seq)
            tools = self._gateway.tool_specs_for_model(request.turn_id)
            while True:
                messages, estimate = self._prepare(
                    units, tools, request.session_id, context.user_seq
                )
                tool_calls_seen = None
                # A thinking model spends the cap on reasoning and returns an
                # empty answer, so 0 means "no cap"; brevity is the prompt's job.
                cap = self._cfg.audio.voice_max_tokens
                max_tokens = cap if request.source == "voice" and cap > 0 else None
                async for event in self._llm.stream(
                    messages,
                    tools,
                    cancel=context.cancel,
                    max_tokens=max_tokens,
                    expected_prompt_tokens=estimate,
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
                outcome, unit = await self._run_tools(context, tool_calls_seen)
                if outcome == "suspended":
                    reason = "suspended"
                    break
                if outcome == "cancelled":
                    reason = "interrupted"
                    break
                if unit is not None:
                    units.append(unit)
                reason = "complete"
        except Exception:
            # A build, retrieval, or gateway failure never produced an answer:
            # the batch must not look delivered because `reason` defaulted.
            reason = "error"
            raise
        finally:
            text, accepted = await self._finalize(context, reason)
            if accepted:
                self._close_reports(request, text, announce=False)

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

    async def _run_tools(self, context: TurnContext, calls: Any) -> tuple[str, Unit | None]:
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
            # Only fill silence: a turn that already spoke must not repeat
            # itself with an acknowledgement (ADR-0018).
            if not "".join(context.display).strip():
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
                    return "cancelled", None
            if waited is None:
                self._suspended[context.request.turn_id] = job.job_id
                return "suspended", None
        messages: list[Message] = [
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
        ]
        payload = job.result.payload if job.result else []
        for index, call in enumerate(calls):
            item = payload[index] if isinstance(payload, list) and index < len(payload) else {}
            if not isinstance(item, dict):
                item = {}
            if item.get("name") == SPAWN_TOOL:
                fallback = job.result.summary if job.result else ""
                content = _render_payload_item(
                    item, title=job.title, state=job.state, fallback=fallback, job_id=job.job_id
                )
            else:
                content = str(item.get("content", ""))
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.call_id,
                    "name": call.name,
                    "content": content,
                }
            )
        return "continue", Unit(f"tools-{context.tool_rounds}", tuple(messages), "shrink")

    async def _run_report(self, request: TurnRequest) -> None:
        context = TurnContext(request)
        self._active[request.session_id] = context
        self._compression.preempt(request.session_id)
        self._bus.publish(
            make_event("turn.start", session_id=request.session_id, turn_id=request.turn_id, kind=request.kind)
        )
        reason = "complete"
        try:
            summary = await asyncio.to_thread(self._memory.load_summary, request.session_id)
            units = await self._build_units(request, summary, context.user_seq)
            messages, estimate = self._prepare(units, None, request.session_id)
            async for event in self._llm.stream(
                messages, None, cancel=context.cancel, expected_prompt_tokens=estimate
            ):
                if isinstance(event, TextDelta):
                    context.display.append(event.text)
                elif isinstance(event, Done):
                    if event.reason not in ("complete", "cancelled"):
                        reason = "error"
                    break
        except Exception:
            reason = "error"
            raise
        finally:
            text, accepted = await self._finalize(context, reason)
            if accepted:
                self._close_reports(request, text, announce=True)
            self._active.pop(request.session_id, None)

    def _close_reports(self, request: TurnRequest, text: str, *, announce: bool) -> None:
        """Mark the batch reported. Only a report-only turn announces it or uses the outbox.

        A merged turn's outcome is already part of the user's answer and is in the
        session record; writing it to the outbox as well would say it twice.
        """
        if announce:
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
        self._report_hold_since.pop(request.session_id, None)

    async def _finalize(
        self, context: TurnContext, reason: str, *, publish_end: bool = True
    ) -> tuple[str, bool]:
        request = context.request
        try:
            return await self._finalize_locked(context, reason, publish_end=publish_end)
        finally:
            self._active.pop(request.session_id, None)
            self._memory.active_session = None

    async def _finalize_locked(
        self, context: TurnContext, reason: str, *, publish_end: bool
    ) -> tuple[str, bool]:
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
        accepted = bool(request.job_ids) and not _rolled_back(request, reason, display_text)
        if accepted and reason == "complete" and display_text.strip():
            source_clause = self._source_clause(request.job_ids, display_text)
            if source_clause:
                display_text = f"{display_text}{source_clause}"
        spoken = await self._narration.close_turn(request.turn_id)
        narration_text, spoken = speech_texts(spoken, display_text, request.source)
        record: dict[str, Any] = {
            "role": "assistant",
            "ts": now_iso(),
            "turn_id": request.turn_id,
            "kind": request.kind,
            "reason": reason,
            "display_text": display_text,
            "narration_text": narration_text,
            "spoken_text": spoken,
            "interrupted": reason == "interrupted",
            "spoken_chars": len(spoken),
            "tool_calls": context.tool_rounds,
        }
        if accepted:
            report_ids = self._report_ids(request.job_ids)
            if report_ids:
                record["report_ids"] = report_ids
        else:
            self._restore_pending(request.session_id, request.job_ids)
            request.settled = True
        try:
            await self._memory.append_turn(request.session_id, record)
        except Exception:
            if request.job_ids and not request.settled:
                self._restore_pending(request.session_id, request.job_ids)
                request.settled = True
            raise
        request.settled = True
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
        if reason != "suspended":
            # A suspended turn is still cancellable through `_suspended`, so it
            # must not look finalised to `cancel()`.
            self._last_finalised[request.session_id] = request.turn_id
        text = display_text if request.kind == "report" or request.job_ids else spoken
        return text, accepted

    async def job_finished(self, job: Job) -> None:
        if self._suspended.get(job.turn_id) == job.job_id:
            self._suspended.pop(job.turn_id, None)
        if job.claimed_by_turn is not None:
            return
        pending = self._pending_reports.setdefault(job.session_id, [])
        if not pending:
            # The hold cap is measured from the first job of the batch, so a later
            # job must not push the deadline out.
            self._report_hold_since[job.session_id] = time.monotonic()
        pending.append(job.job_id)
        self._arm_flush(job.session_id)

    async def _flush_reports(self, session_id: str) -> None:
        # This task owns its registry entry and drops it before deciding, so a
        # later `job_finished` cannot cancel a flush that is already committing.
        self._report_timers.pop(session_id, None)
        try:
            await asyncio.sleep(self._cfg.narration.report_coalesce_ms / 1000)
        except asyncio.CancelledError:
            return
        if self._closing.is_set():
            return
        gate = self._input_gate(session_id)
        # The batch this flush is responsible for: adoption by `handle_input` or
        # a newer batch must not be taken with this flush's expired deadline.
        watched = (
            self._report_hold_since.get(session_id),
            tuple(self._pending_reports.get(session_id, ())),
        )
        deadline = (watched[0] or time.monotonic()) + (
            self._cfg.narration.report_hold_max_ms / 1000
        )
        while not gate.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                await asyncio.wait_for(gate.wait(), timeout=remaining)
            except asyncio.TimeoutError:
                break
        if self._closing.is_set():
            return
        current = (
            self._report_hold_since.get(session_id),
            tuple(self._pending_reports.get(session_id, ())),
        )
        if current != watched:
            return
        job_ids = self._take_pending(session_id)
        if not job_ids:
            return
        source = "cli"
        for job_id in job_ids:
            job = self._jobs.get(job_id)
            if job is not None:
                source = job.frontend
                break
        request = TurnRequest(
            "report",
            new_id(),
            session_id,
            job_ids=job_ids,
            source=source,
            hold_expired=not gate.is_set(),
        )
        if not await self._enqueue(request):
            self._restore_pending(session_id, job_ids)


def _report_intro(request: TurnRequest) -> str:
    """The line that introduces the rendered payload; a merged turn answers first."""
    if request.kind == "report":
        return (
            "Background task result. Report it to the user in one short paragraph, "
            "leading with the outcome:\n"
        )
    if request.source == "voice":
        return (
            "The user just said something, and a background task finished at the same time. "
            "Answer the user first, then give the outcome in one or two short sentences: the "
            "conclusion, the source name, and any unconfirmed item. This is spoken; do not "
            "repeat what the answer already said:\n"
        )
    return (
        "The user just said something, and a background task finished at the same time. "
        "Answer the user first, then give the outcome in one short paragraph, leading with the "
        "conclusion. Keep the source name and any unconfirmed items. Do not repeat what the "
        "answer already said:\n"
    )


def _rolled_back(request: TurnRequest, reason: str, display_text: str) -> bool:
    """True when a merged turn did not deliver its batch, so the batch must be retried.

    A report-only turn is the last resort: retrying it on error would loop, so it
    settles even when the model is unreachable.
    """
    if request.kind != "user":
        return False
    if reason in ("suspended", "error"):
        return True
    return reason == "interrupted" and not display_text.strip()


def speech_texts(narration: str, display_text: str, source: str) -> tuple[str, str]:
    """`(narration_text, spoken_text)` for an assistant record.

    Only a voice turn speaks its answer, so only there is the answer part of
    `spoken_text`. Nothing is stripped: `narration_text + display_text` must
    rebuild `spoken_text` character for character (data-model §2), which a
    trailing newline in the answer would otherwise break.
    """
    if source != "voice":
        return narration, narration
    return narration, f"{narration}{display_text}"


def _flatten_units(units: list[Unit]) -> list[Message]:
    return [message for unit in units for message in unit.messages]


def _history_messages(views: list[TurnView]) -> list[Message]:
    """Recent turns as chat messages; a cut turn keeps only what was heard."""
    messages: list[Message] = []
    for view in views:
        if view.role == "user":
            messages.append({"role": "user", "content": view.display_text})
            continue
        content = heard_text(
            {
                "role": "assistant",
                "narration_text": view.narration_text,
                "display_text": view.display_text,
                "spoken_text": view.spoken_text,
                "heard_chars": view.heard_chars,
            }
        )
        if content:
            messages.append({"role": "assistant", "content": content})
    return messages


def _render_payload_item(
    item: dict[str, Any], *, title: str, state: str, fallback: str, job_id: str
) -> str:
    structured = item.get("structured")
    if item.get("name") != SPAWN_TOOL:
        return _render_plain_item(title=title, state=state, fallback=fallback, job_id=job_id)
    if not isinstance(structured, dict):
        log.warning("spawn payload has no structured content; falling back to the job summary")
        structured = {}
    lines = [
        _render_header(_payload_title(structured, title), state, job_id),
        f"{ITEM_INDENT}{CONCLUSION_LABEL}: {_flatten(_spawn_summary(structured, fallback))}",
        f"{ITEM_INDENT}{SOURCES_LABEL}: {_render_sources(structured.get('sources'))}",
    ]
    unresolved = [_flatten(item) for item in _string_list(structured.get("unresolved"))]
    if structured.get("partial"):
        unresolved.append(PARTIAL_MARKER)
    if unresolved:
        lines.append(f"{ITEM_INDENT}{UNRESOLVED_LABEL}: {ITEM_SEPARATOR.join(unresolved)}")
    fetched = _render_fetched(structured.get("fetched"))
    if fetched:
        lines.append(f"{ITEM_INDENT}{FETCHED_LABEL}: {fetched}")
    return "\n".join(lines)


def _render_plain_item(*, title: str, state: str, fallback: str, job_id: str) -> str:
    """The job summary, not the tool result: `content` is up to `tools.result_max_bytes`."""
    body = fallback or NO_RESULT_TEXT
    return "\n".join(
        (_render_header(title, state, job_id), f"{ITEM_INDENT}{RESULT_LABEL}: {_flatten(body)}")
    )


def _spawn_summary(structured: dict[str, Any], fallback: str) -> str:
    """The child's answer; a JSON dump is not an answer, so it becomes `(no answer)`."""
    summary = structured.get("summary")
    if isinstance(summary, str) and summary.strip():
        return summary
    log.warning("spawn payload has no summary; falling back to the job summary")
    if fallback.strip() and not fallback.lstrip().startswith(JSON_START_CHARS):
        return fallback
    return NO_ANSWER_TEXT


def _render_header(title: str, state: str, job_id: str) -> str:
    return f"- {_flatten(title)} [{state}] (job {job_id[:JOB_ID_SHORT_CHARS]})"


def _flatten(text: str) -> str:
    """One line, so an inserted value can never forge a field or a second block."""
    parts = [line.strip() for line in text.splitlines()]
    return _strip_field_prefixes(PAYLOAD_LINE_JOIN.join(part for part in parts if part))


def _strip_field_prefixes(text: str) -> str:
    for prefix in PAYLOAD_FIELD_PREFIXES:
        if text.startswith(prefix):
            return _strip_field_prefixes(text[len(prefix):].lstrip())
    return text


def _payload_title(structured: dict[str, Any], title: str) -> str:
    brief = structured.get("brief")
    if isinstance(brief, str) and brief.strip():
        return _flatten(brief)[:PAYLOAD_TITLE_CHARS]
    return title


def _render_sources(value: Any) -> str:
    names: list[str] = []
    for source in value or ():
        if not isinstance(source, dict):
            continue
        name = source.get("name")
        if isinstance(name, str) and name.strip():
            names.append(_flatten(name))
    return ITEM_SEPARATOR.join(names) if names else NO_SOURCES_TEXT


def _render_fetched(value: Any) -> str:
    """Counts per tool: the targets stay in the run's transcript, not in the prompt."""
    totals: dict[str, int] = {}
    failures: dict[str, int] = {}
    for entry in value or ():
        if not isinstance(entry, dict):
            continue
        tool = _flatten(str(entry.get("tool") or ""))
        if not tool:
            continue
        totals[tool] = totals.get(tool, 0) + 1
        if not entry.get("ok"):
            failures[tool] = failures.get(tool, 0) + 1
    parts: list[str] = []
    for tool, total in totals.items():
        failed = failures.get(tool, 0)
        if total > 1 or failed:
            parts.append(
                FETCH_DETAIL_FORMAT.format(tool=tool, total=total, ok=total - failed, fail=failed)
            )
        else:
            parts.append(FETCH_COUNT_FORMAT.format(tool=tool, total=total))
    return ITEM_SEPARATOR.join(parts)


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def _render_passage(passage: Passage) -> str:
    label = PASSAGE_LABELS.get(passage.label, passage.label)
    line = f"[{label} · {passage.ts} · {passage.doc_id}] {passage.snippet}"
    report_ref = _passage_report_ref(passage)
    if report_ref:
        line = f"{line} → {report_ref}"
    return line


def _passage_report_ref(passage: Passage) -> str:
    if passage.label != "assistant":
        return ""
    for ref in passage.refs:
        if isinstance(ref, str) and ref.startswith(REPORT_REF_PREFIX_INLINE):
            return ref
    return ""


def _squash(text: str) -> str:
    return "".join(text.split()).casefold()


def _log_id(value: str) -> str:
    """A client-supplied id goes into a log line: no control characters, bounded length."""
    return "".join(char for char in str(value) if char.isprintable())[:LOG_ID_CHARS]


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
