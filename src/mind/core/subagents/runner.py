"""Child agent that runs one brief in its own context."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field

from ..bus import now_iso
from ..config import Config
from ..jobs import Budget, Job, JobResult, RunContext
from ..llm.base import Done, Message, Provider, TextDelta, ToolCalls, Usage
from ..memory.store import ReportRecord, new_id
from ..tools.gateway import ToolOutcome, call_context

CHILD_PROMPT = """You are a subagent. Do exactly the task in the brief and nothing else.
You cannot ask questions. Return a short answer with: the conclusion first, the evidence
you relied on, and anything you could not resolve. Never mention tool names or parameters.
Work in few steps: at most two searches and two fetches, and never retry a site that
failed. When you are running out of time, answer from the snippets you already have.
Never finish without an answer.
After the conclusion add exactly two lines, one line each and never wrapped, using the
English prefixes below and ; between items:
SOURCES: name URL; name URL
UNRESOLVED: item; item
Write none after a prefix when there is nothing to report.
"""

DEFAULT_TOOL_SET = ("shell.fs_list", "shell.fs_read", "shell.fs_find", "shell.grep")
# Part of the child budget kept for the answer. Once less than this is left,
# the child's next model call gets no tools, so it has to speak.
ANSWER_RESERVE_MS = 6000
TOOL_OUTPUT_MAX_CHARS = 2000
TOOL_SUMMARY_MAX_CHARS = 512
NO_ANSWER = "(no answer)"

# Footer: parsed before stripping, and only then is the summary length capped.
FOOTER_MAX_LINES = 4
# A child that writes `SOURCES：` mixes an ASCII word with a full-width colon.
FULLWIDTH_COLON = "："
ASCII_COLON = ":"
FOOTER_SOURCE_PREFIXES = ("sources:", "來源:", "來源：")
FOOTER_UNRESOLVED_PREFIXES = ("unresolved:", "未確認:", "未確認：")
FOOTER_SEPARATOR = ";"
FOOTER_SEPARATORS = (FOOTER_SEPARATOR, "；")
FOOTER_EMPTY = frozenset({"none", "n/a", "無", "沒有"})
MAX_SOURCES = 5
MAX_UNRESOLVED = 3
SOURCE_NAME_MAX_CHARS = 80
UNRESOLVED_MAX_CHARS = 160
URL_PATTERN = re.compile(r"https?://\S+")
URL_TRAILING_CHARS = "，。；、)"

# Report record: lengths are in characters, as everywhere else in reports.
BRIEF_MAX_CHARS = 2000
TARGET_MAX_CHARS = 300
FETCHED_MAX_ITEMS = 10
TRUNCATION_MARK = "…"
UNKNOWN_ORIGIN = "unknown"
# The argument each tool reads, so a transcript says what was actually fetched.
TOOL_TARGET_FIELDS = {"web.search": "query", "web.fetch": "url"}

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Footer:
    sources: list[dict[str, str]] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    answer: str = ""
    sources_truncated: bool = False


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
        brief = _clamp(self._spec.brief, BRIEF_MAX_CHARS)
        specs = {spec["name"]: spec for spec in ctx.gateway.tool_specs_for_model(ctx.turn_id)}
        allowed = [specs[name] for name in self._spec.tools if name in specs]
        missing = [name for name in self._spec.tools if name not in specs]
        if not allowed and self._spec.tools:
            message = f"none of the requested tools are available: {', '.join(missing)}"
            return self._abort(job, ctx, brief, message)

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
                                "content": outcome.content[:TOOL_OUTPUT_MAX_CHARS],
                            }
                        )
                        transcript.append(_tool_record(call.name, call.arguments, outcome))
                else:
                    partial = True
        except TimeoutError:
            partial = True
        finally:
            duration_ms = int((time.monotonic() - started) * 1000)
            transcript.append(
                _answer_record(
                    summary_text, partial=partial, tokens=tokens, duration_ms=duration_ms
                )
            )
            _write_transcript(cfg, job.job_id, transcript)
            footer = parse_footer(summary_text)
            summary = _clamp(footer.answer, cfg.reports.max_chars) or NO_ANSWER
            fetched = _fetched_from(transcript)
            session_id, frontend = call_origin()
            report_id = _write_report(
                ctx,
                ReportRecord(
                    report_id=job.job_id,
                    session_id=session_id,
                    turn_id=job.turn_id,
                    frontend=frontend,
                    created_at=now_iso(),
                    brief=brief,
                    summary=summary,
                    sources=footer.sources,
                    unresolved=footer.unresolved,
                    fetched=fetched,
                    partial=partial,
                    duration_ms=duration_ms,
                    tokens=tokens,
                    sources_truncated=footer.sources_truncated,
                ),
            )

        payload = {
            "brief": brief,
            "summary": summary,
            "sources": footer.sources,
            "unresolved": footer.unresolved,
            "partial": partial,
            "report_id": report_id,
            "fetched": fetched,
        }
        return JobResult(ok=not partial, summary=summary, payload=payload, partial=partial)

    def _abort(self, job: Job, ctx: RunContext, brief: str, message: str) -> JobResult:
        """No usable tool, so no model call: still leave a transcript and one report."""
        summary = _clamp(message, ctx.cfg.reports.max_chars)
        _write_transcript(
            ctx.cfg,
            job.job_id,
            [
                {"schema_version": 1, "role": "user", "ts": now_iso(), "text": self._spec.brief},
                _answer_record("", partial=True, tokens=0, duration_ms=0),
            ],
        )
        session_id, frontend = call_origin()
        report_id = _write_report(
            ctx,
            ReportRecord(
                report_id=job.job_id,
                session_id=session_id,
                turn_id=job.turn_id,
                frontend=frontend,
                created_at=now_iso(),
                brief=brief,
                summary=summary,
                partial=True,
            ),
        )
        return JobResult(
            False,
            summary,
            {
                "brief": brief,
                "summary": summary,
                "sources": [],
                "unresolved": [],
                "partial": True,
                "report_id": report_id,
                "fetched": [],
            },
            partial=True,
        )


def call_origin() -> tuple[str, str]:
    """Parent session and frontend, taken only from the gateway call context."""
    context = call_context()
    if context is None:
        return UNKNOWN_ORIGIN, UNKNOWN_ORIGIN
    return context.session_id or UNKNOWN_ORIGIN, context.frontend or UNKNOWN_ORIGIN


def parse_footer(text: str) -> Footer:
    """Split the trailing SOURCES/UNRESOLVED block off the child's answer."""
    lines = text.split("\n")
    tail = [index for index, line in enumerate(lines) if line.strip()][-FOOTER_MAX_LINES:]
    entries: dict[str, str] = {}
    removed: set[int] = set()
    for index in tail:
        parsed = _footer_entry(lines[index])
        if parsed is None or parsed[0] in entries:
            continue
        entries[parsed[0]] = parsed[1]
        removed.add(index)
    if not entries:
        return Footer(answer=text.strip())

    sources = _parse_sources(entries["sources"]) if "sources" in entries else []
    if "sources" in entries and not sources:
        log.warning("ERR-SUB-004: SOURCES line parsed to no entries: %r", entries["sources"])
    unresolved = _parse_unresolved(entries["unresolved"]) if "unresolved" in entries else []
    answer = "\n".join(line for index, line in enumerate(lines) if index not in removed).strip()
    return Footer(
        sources=sources[:MAX_SOURCES],
        unresolved=unresolved[:MAX_UNRESOLVED],
        answer=answer,
        sources_truncated=len(sources) > MAX_SOURCES or len(unresolved) > MAX_UNRESOLVED,
    )


def _footer_entry(line: str) -> tuple[str, str] | None:
    text = line.strip()
    lowered = text.lower().replace(FULLWIDTH_COLON, ASCII_COLON)
    for prefix in FOOTER_SOURCE_PREFIXES:
        if lowered.startswith(prefix):
            return "sources", text[len(prefix):]
    for prefix in FOOTER_UNRESOLVED_PREFIXES:
        if lowered.startswith(prefix):
            return "unresolved", text[len(prefix):]
    return None


def _footer_items(raw: str) -> list[str]:
    if raw.strip().lower() in FOOTER_EMPTY:
        return []
    normalised = raw
    for separator in FOOTER_SEPARATORS:
        normalised = normalised.replace(separator, FOOTER_SEPARATOR)
    return [item.strip() for item in normalised.split(FOOTER_SEPARATOR) if item.strip()]


def _parse_sources(raw: str) -> list[dict[str, str]]:
    sources: list[dict[str, str]] = []
    for item in _footer_items(raw):
        match = URL_PATTERN.search(item)
        url = match.group(0).rstrip(URL_TRAILING_CHARS) if match else ""
        name = item[: match.start()].rstrip(URL_TRAILING_CHARS).strip() if match else item
        name = name or url
        if name:
            sources.append({"name": name[:SOURCE_NAME_MAX_CHARS], "url": url[:TARGET_MAX_CHARS]})
    return sources


def _parse_unresolved(raw: str) -> list[str]:
    return [item[:UNRESOLVED_MAX_CHARS] for item in _footer_items(raw)]


def _tool_record(name: str, arguments: dict[str, object], outcome: ToolOutcome) -> dict[str, object]:
    record: dict[str, object] = {
        "schema_version": 1,
        "role": "tool",
        "ts": now_iso(),
        "tool": name,
        "ok": outcome.ok,
        "summary": outcome.content[:TOOL_SUMMARY_MAX_CHARS],
    }
    argument = TOOL_TARGET_FIELDS.get(name)
    if argument is not None:
        record[argument] = str(arguments.get(argument, ""))[:TARGET_MAX_CHARS]
    return record


def _fetched_from(transcript: list[dict[str, object]]) -> list[dict[str, object]]:
    """The targets the child actually read, taken from its own tool records."""
    fetched: list[dict[str, object]] = []
    for record in transcript:
        if record.get("role") != "tool":
            continue
        argument = TOOL_TARGET_FIELDS.get(str(record.get("tool", "")))
        if argument is None:
            continue
        fetched.append(
            {
                "tool": record["tool"],
                "target": str(record.get(argument, ""))[:TARGET_MAX_CHARS],
                "ok": bool(record.get("ok")),
            }
        )
        if len(fetched) >= FETCHED_MAX_ITEMS:
            break
    return fetched


def _clamp(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return text[: max_chars - len(TRUNCATION_MARK)] + TRUNCATION_MARK


def _answer_record(text: str, *, partial: bool, tokens: int, duration_ms: int) -> dict[str, object]:
    return {
        "schema_version": 1,
        "role": "assistant",
        "ts": now_iso(),
        "text": text,
        "partial": partial,
        "tokens": tokens,
        "duration_ms": duration_ms,
    }


def _write_report(ctx: RunContext, record: ReportRecord) -> str:
    """The report id the payload may carry; empty when the write failed."""
    if not ctx.memory.write_report(record):
        log.warning("ERR-SUB-005: report %s not written", record.report_id)
        return ""
    return record.report_id


def _write_transcript(cfg: Config, job_id: str, records: list[dict[str, object]]) -> None:
    directory = cfg.data_dir / "subagents"
    path = directory / f"{job_id}.jsonl"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            for record in records:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as exc:
        log.warning("ERR-SUB-005: transcript %s not written: %s", job_id, exc)


def new_child_id() -> str:
    return new_id()
