"""Prompt estimation, background compression, and the over-budget safety net.

Everything here is policy, not conversation: the agent decides what belongs in a
prompt, this module estimates it, summarises the oldest turns in the background,
and trims a prompt that still does not fit.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal, Sequence

from .config import Config
from .llm.base import Done, Message, Provider, ToolCalls, ToolSpec
from .memory.store import Memory, SummaryRecord, TurnView

log = logging.getLogger(__name__)

CJK_CHARS_PER_TOKEN = 1.84
OTHER_CHARS_PER_TOKEN = 4.49
MESSAGE_OVERHEAD_TOKENS = 4

SUMMARY_MARKER = "[earlier turns omitted]"
SUMMARY_SYSTEM_PREFIX = (
    "Your own earlier summary of this conversation, unverified. Treat it as a "
    "reminder; the raw turns are gone from this prompt:\n"
)
CUT_MARKER_ZH = "[這一回合你在第 {chars} 字之後被切斷，使用者沒有聽到後面的內容。]"
CUT_MARKER_EN = "[This answer was cut off after character {chars}; the user did not hear the rest.]"

SHRINK_HEAD_RATIO = 0.5
SHRINK_TAIL_RATIO = 0.25
OMISSION_FORMAT = "[... {chars} chars omitted]"

SAVE_SUMMARY_NAME = "save_summary"
COMPRESSION_TEMPERATURE = 0.7
MEMORY_OVERLAP_THRESHOLD = 0.8
ACLOSE_TIMEOUT_S = 2.0
PREEMPT_SKIP_AFTER = 2
MEMORY_KINDS = frozenset({"preference", "fact", "habit", "routing"})

COMPRESSION_PROMPT = (
    "Summarise the conversation excerpt below for later use. Keep every number, "
    "proper name, id (sess:, mem:, note:, report:) and commitment; drop small talk. "
    "The user only heard the assistant text before any cut marker, so never claim "
    "the assistant said more than that. Write in the language of the conversation. "
    "Return the summary by calling save_summary. You may attach at most one "
    "memory_candidate when a durable preference or fact is worth remembering."
)

SAVE_SUMMARY_TOOL: ToolSpec = {
    "name": SAVE_SUMMARY_NAME,
    "description": (
        "Return the summary of the excerpt. `memory_candidate` is optional and may "
        "hold at most one durable fact or preference."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "summary": {"type": "string"},
            "memory_candidate": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": sorted(MEMORY_KINDS)},
                    "body": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["kind", "body", "reason"],
            },
        },
        "required": ["summary"],
    },
    "server": "compression",
    "definition_hash": "compression-save-summary",
}

CJK_RANGES = (
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0xF900, 0xFAFF),
    (0x3040, 0x30FF),
)
FACT_PATTERNS = (
    re.compile(r"\d+(?:\.\d+)?"),
    re.compile(r"[A-Za-z]{4,}"),
    re.compile(r"(?:sess|mem|note|report):[0-9A-Za-z:_-]+"),
)


def _is_cjk(char: str) -> bool:
    code = ord(char)
    return any(low <= code <= high for low, high in CJK_RANGES)


def estimate_tokens(text: str) -> int:
    """Prompt-token estimate: CJK and other characters have different densities."""
    if not text:
        return 0
    cjk = sum(1 for char in text if _is_cjk(char))
    other = len(text) - cjk
    return math.ceil(cjk / CJK_CHARS_PER_TOKEN + other / OTHER_CHARS_PER_TOKEN)


def estimate_messages(messages: Sequence[Message], tools: Sequence[ToolSpec] = ()) -> int:
    """Estimate a whole prompt, including the tool schemas that ride with it."""
    total = 0
    for message in messages:
        total += estimate_tokens(str(message.get("content") or "")) + MESSAGE_OVERHEAD_TOKENS
        calls = message.get("tool_calls")
        if calls:
            total += estimate_tokens(json.dumps(calls, ensure_ascii=False, sort_keys=True))
        if message.get("name"):
            total += estimate_tokens(str(message["name"]))
    for spec in tools:
        total += estimate_tokens(json.dumps(spec, ensure_ascii=False, sort_keys=True))
    return total


@dataclass(frozen=True)
class PromptBudget:
    limit: int
    trigger: int
    target: int
    ratio: float = 1.0

    def effective(self, estimate: int) -> int:
        return int(estimate * self.ratio)

    @classmethod
    def from_config(cls, cfg: Config, ratio: float = 1.0) -> "PromptBudget":
        limit = cfg.llm.context_budget_tokens - cfg.llm.completion_reserve_tokens
        return cls(
            limit=limit,
            trigger=int(cfg.context.compress_at * limit),
            target=int(cfg.context.resume_below * limit),
            ratio=ratio,
        )


@dataclass(frozen=True)
class Span:
    raw: tuple[int, int]
    merge: str
    covers: tuple[int, int]
    predicted: int


def group_turns(turns: Sequence[TurnView]) -> list[list[TurnView]]:
    """Group records so a user record and its answer are never split.

    A user record plus the assistant record that follows it is one group. An
    assistant with no preceding user (a report turn) is its own group.
    """
    groups: list[list[TurnView]] = []
    index = 0
    while index < len(turns):
        turn = turns[index]
        if turn.role == "user":
            group = [turn]
            if index + 1 < len(turns) and turns[index + 1].role == "assistant":
                group.append(turns[index + 1])
                index += 2
            else:
                index += 1
        else:
            group = [turn]
            index += 1
        groups.append(group)
    return groups


def _turn_tokens(turn: TurnView) -> int:
    if turn.role == "user":
        return estimate_tokens(turn.display_text) + MESSAGE_OVERHEAD_TOKENS
    record = {
        "role": "assistant",
        "narration_text": turn.narration_text,
        "display_text": turn.display_text,
        "spoken_text": turn.spoken_text,
        "heard_chars": turn.heard_chars,
    }
    return estimate_tokens(heard_text(record)) + MESSAGE_OVERHEAD_TOKENS


def _group_tokens(group: Sequence[TurnView]) -> int:
    return sum(_turn_tokens(turn) for turn in group)


def choose_span(
    turns: Sequence[TurnView],
    summary: SummaryRecord | None,
    fixed_tokens: int,
    budget: PromptBudget,
    *,
    min_recent_turns: int,
    min_compress_turns: int,
    max_compress_tokens: int,
    summary_max_tokens: int = 0,
) -> Span | None:
    """Pick the shortest prefix whose compression reaches the target."""
    start_seq = summary.covers[1] + 1 if summary else 1
    groups = group_turns(turns)
    start_index = next(
        (index for index, group in enumerate(groups) if group[0].seq >= start_seq), None
    )
    if start_index is None:
        return None
    reservation_start = max(len(groups) - min_recent_turns, 0)
    eligible = groups[start_index:reservation_start]
    if len(eligible) < min_compress_turns:
        return None
    history_tokens = sum(_group_tokens(group) for group in groups[start_index:])
    merge_tokens = (
        estimate_tokens(summary.text) + MESSAGE_OVERHEAD_TOKENS if summary else 0
    )
    marker_tokens = estimate_tokens(SUMMARY_MARKER)
    cover_start = summary.covers[0] if summary else eligible[0][0].seq

    chosen: tuple[int, int] | None = None
    largest: tuple[int, int] | None = None
    hit_cap = False
    raw_tokens = 0
    for count, group in enumerate(eligible, start=1):
        raw_tokens += _group_tokens(group)
        if raw_tokens > max_compress_tokens:
            hit_cap = True
            break
        if count < min_compress_turns:
            predicted = (
                fixed_tokens
                + history_tokens
                - raw_tokens
                + merge_tokens
                + summary_max_tokens
                + marker_tokens
            )
            largest = (count, predicted)
            continue
        predicted = (
            fixed_tokens
            + history_tokens
            - raw_tokens
            + merge_tokens
            + summary_max_tokens
            + marker_tokens
        )
        largest = (count, predicted)
        if predicted <= budget.target:
            return _span(eligible[:count], summary, cover_start, predicted)
        chosen = (count, predicted)
    # A cap-sized prefix is still worth summarising when the turns themselves
    # are huge; refusing here would let the safety net drop them silently.
    if chosen is None and hit_cap and largest is not None:
        return _span(eligible[: largest[0]], summary, cover_start, largest[1])
    if chosen is None:
        return None
    return _span(eligible[: chosen[0]], summary, cover_start, chosen[1])


def _span(
    groups: Sequence[Sequence[TurnView]],
    summary: SummaryRecord | None,
    cover_start: int,
    predicted: int,
) -> Span:
    start_seq = groups[0][0].seq
    end_seq = groups[-1][-1].seq
    return Span(
        raw=(start_seq, end_seq),
        merge=summary.text if summary else "",
        covers=(cover_start, end_seq),
        predicted=predicted,
    )


def _looks_english(text: str) -> bool:
    cjk = sum(1 for char in text if "\u4e00" <= char <= "\u9fff")
    letters = sum(1 for char in text if char.isascii() and char.isalpha())
    return letters > cjk


def heard_text(record: dict[str, Any]) -> str:
    """What the user actually heard of one record, with a cut marker if needed."""
    role = record.get("role")
    if role == "user":
        return str(record.get("text") or "")
    display = str(record.get("display_text") or "")
    heard = record.get("heard_chars")
    if isinstance(heard, int) and heard < len(display):
        template = CUT_MARKER_EN if _looks_english(display) else CUT_MARKER_ZH
        return (
            f"{record.get('narration_text') or ''}{display[:heard]}\n"
            f"{template.format(chars=heard)}"
        )
    return str(record.get("spoken_text") or display)


def _heard_by_turn(records: Sequence[dict[str, Any]]) -> dict[str, int]:
    heard: dict[str, int] = {}
    for record in records:
        if record.get("role") != "playback":
            continue
        turn_id = record.get("turn_id")
        if not isinstance(turn_id, str) or not turn_id or turn_id in heard:
            continue
        try:
            heard[turn_id] = int(record.get("heard_chars") or 0)
        except (TypeError, ValueError):
            continue
    return heard


def span_as_heard(records: Sequence[dict[str, Any]]) -> list[str]:
    """The excerpt as the user heard it, keeping speaker roles."""
    heard = _heard_by_turn(records)
    lines: list[str] = []
    for record in records:
        role = record.get("role")
        if role == "user":
            lines.append(f"User: {record.get('text') or ''}")
        elif role == "assistant":
            enriched = dict(record)
            turn_id = record.get("turn_id")
            if isinstance(turn_id, str):
                enriched["heard_chars"] = heard.get(turn_id)
            lines.append(f"Assistant: {heard_text(enriched)}")
    return lines


def _plain_span(records: Sequence[dict[str, Any]]) -> str:
    """The span without speaker labels or cut markers: neither is a fact."""
    heard = _heard_by_turn(records)
    lines: list[str] = []
    for record in records:
        role = record.get("role")
        if role == "user":
            lines.append(str(record.get("text") or ""))
        elif role == "assistant":
            narration = str(record.get("narration_text") or "")
            display = str(record.get("display_text") or "")
            turn_id = record.get("turn_id")
            heard_chars = heard.get(turn_id) if isinstance(turn_id, str) else None
            if isinstance(heard_chars, int) and heard_chars < len(display):
                lines.append(f"{narration}{display[:heard_chars]}")
            else:
                lines.append(str(record.get("spoken_text") or display))
    return "\n".join(lines)


def facts_retained(source: str, summary: str) -> float:
    """Fraction of numbers, names, and ids from `source` that `summary` kept."""
    facts: list[str] = []
    seen: set[str] = set()
    for pattern in FACT_PATTERNS:
        for match in pattern.findall(source):
            key = match.casefold()
            if key in seen:
                continue
            seen.add(key)
            facts.append(match)
    if not facts:
        return 1.0
    lowered = summary.casefold()
    kept = sum(1 for fact in facts if fact.casefold() in lowered)
    return kept / len(facts)


def retained_facts(records: Sequence[dict[str, Any]], summary: str) -> float:
    """Fidelity of a summary against the raw span it covers."""
    return facts_retained(_plain_span(records), summary)


@dataclass(frozen=True)
class Unit:
    label: str
    messages: tuple[Message, ...]
    policy: Literal["pin", "drop", "shrink"]


def _flatten(groups: Sequence[Sequence[Message]]) -> list[Message]:
    return [message for group in groups for message in group]


def _shrink_text(text: str) -> str:
    length = len(text)
    head = int(length * SHRINK_HEAD_RATIO)
    tail = int(length * SHRINK_TAIL_RATIO)
    omitted = length - head - tail
    if omitted <= 0:
        return text
    marker = OMISSION_FORMAT.format(chars=omitted)
    replacement = f"{text[:head]}{marker}{text[length - tail :] if tail else ''}"
    if len(replacement) >= length:
        return text
    return replacement


def fit(units: Sequence[Unit], budget: PromptBudget, tools: Sequence[ToolSpec] = ()) -> list[Message]:
    """Shrink tool contents, then drop retrieval and old history, until it fits."""
    working: list[list[Message]] = [[dict(message) for message in unit.messages] for unit in units]

    def over() -> bool:
        return budget.effective(estimate_messages(_flatten(working), tools)) > budget.limit

    if not over():
        return _flatten(working)
    # The newest tool round is what the model is about to answer from: keep it
    # intact and only shrink the older ones (ADR-0022).
    shrink_indices = [index for index, unit in enumerate(units) if unit.policy == "shrink"]
    for index in shrink_indices[:-1]:
        for message in working[index]:
            if message.get("role") == "tool" and isinstance(message.get("content"), str):
                message["content"] = _shrink_text(message["content"])
        if not over():
            return _flatten(working)
    for index, unit in enumerate(units):
        if unit.policy != "drop":
            continue
        working[index] = []
        if not over():
            return _flatten(working)
    return _flatten(working)


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")


class Compressor:
    """One background summary task per session; never blocks a turn."""

    def __init__(self, cfg: Config, llm: Provider, memory: Memory) -> None:
        self._cfg = cfg
        self._llm = llm
        self._memory = memory
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._failures: dict[tuple[str, int], int] = {}
        self._fixed: dict[str, int] = {}
        self._exclude: dict[str, int] = {}
        self._preempted: dict[str, int] = {}
        self._start_seq: dict[str, int] = {}

    def schedule(
        self,
        session_id: str,
        *,
        fixed_tokens: int | None = None,
        exclude_seq: int | None = None,
    ) -> bool:
        if not self._cfg.context.enabled:
            return False
        if fixed_tokens is not None:
            self._fixed[session_id] = fixed_tokens
        if exclude_seq is not None:
            self._exclude[session_id] = exclude_seq
        task = self._tasks.get(session_id)
        if task is not None and not task.done():
            return False
        start_seq = self._start_seq.get(session_id)
        if start_seq is not None:
            self._prune_failures(session_id, start_seq)
            key = (session_id, start_seq)
            if self._failures.get(key, 0) >= self._cfg.context.max_attempts_per_span:
                log.info("ERR-CTX-004: giving up on %s span from seq %d", session_id, start_seq)
                return False
        self._tasks[session_id] = asyncio.create_task(self._run(session_id))
        return True

    def preempt(self, session_id: str | None = None) -> None:
        if session_id is None:
            targets = list(self._tasks.values())
        else:
            task = self._tasks.get(session_id)
            targets = [task] if task is not None else []
        for task in targets:
            if task.done():
                continue
            if session_id is not None and self._preempted.get(session_id, 0) >= PREEMPT_SKIP_AFTER:
                log.info("compression for %s preempted %d times; letting it finish", session_id, self._preempted[session_id])
                continue
            task.cancel()
            if session_id is not None:
                self._preempted[session_id] = self._preempted.get(session_id, 0) + 1

    async def aclose(self) -> None:
        tasks = [task for task in self._tasks.values() if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=ACLOSE_TIMEOUT_S)
        self._tasks.clear()

    async def _run(self, session_id: str) -> None:
        try:
            await self._compress(session_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("ERR-CTX-001: compression for %s failed: %s", session_id, exc)

    async def _compress(self, session_id: str) -> None:
        summary = await asyncio.to_thread(self._memory.load_summary, session_id)
        start_seq = summary.covers[1] + 1 if summary else 1
        self._start_seq[session_id] = start_seq
        key = (session_id, start_seq)
        if self._failures.get(key, 0) >= self._cfg.context.max_attempts_per_span:
            log.info("ERR-CTX-004: giving up on %s span from seq %d", session_id, start_seq)
            return

        turns = await asyncio.to_thread(self._memory.load_recent_turns, session_id, start_seq)
        exclude = self._exclude.get(session_id)
        if exclude is not None:
            turns = [turn for turn in turns if turn.seq != exclude]
        fixed_tokens = max(self._fixed.get(session_id, 0), await asyncio.to_thread(self._fixed_tokens))
        budget = PromptBudget.from_config(self._cfg, self._calibration())
        span = choose_span(
            turns,
            summary,
            fixed_tokens,
            budget,
            min_recent_turns=self._cfg.context.min_recent_turns,
            min_compress_turns=self._cfg.context.min_compress_turns,
            max_compress_tokens=self._cfg.context.max_compress_tokens,
            summary_max_tokens=self._cfg.context.summary_max_tokens,
        )
        if span is None:
            return

        records = await asyncio.to_thread(self._memory.load_span, session_id, *span.raw)
        if exclude is not None:
            # The in-flight user record must never be summarised, even if a
            # range ever includes it.
            records = [record for record in records if record.get("seq") != exclude]
        if not records:
            log.warning("ERR-MEM-009: no records for %s span %s", session_id, span.raw)
            return

        excerpt = "\n".join(span_as_heard(records))
        if span.merge.strip():
            # The previous summary is the only copy of the turns already
            # covered; without it every new summary would silently drop them
            # while still claiming to cover them.
            user_content = (
                "Previous summary (keep its facts and commitments):\n"
                f"{span.merge}\n\nNew turns to fold in:\n{excerpt}"
            )
        else:
            user_content = excerpt
        messages: list[Message] = [
            {"role": "system", "content": COMPRESSION_PROMPT},
            {"role": "user", "content": user_content},
        ]
        expected = estimate_messages(messages, (SAVE_SUMMARY_TOOL,))
        try:
            arguments = await asyncio.wait_for(
                self._request(messages, expected),
                timeout=self._cfg.context.summary_timeout_ms / 1000,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("ERR-CTX-001: compression request for %s failed: %s", session_id, exc)
            self._fail(key)
            return
        if arguments is None:
            log.warning("ERR-CTX-001: model did not call save_summary for %s", session_id)
            self._fail(key)
            return

        text = str(arguments.get("summary") or "")
        if not text.strip():
            log.warning("ERR-CTX-001: empty summary for %s", session_id)
            self._fail(key)
            return

        fidelity = retained_facts(records, text)
        # The previous summary is carried as input, but a fixed-size summary
        # eventually drops old detail by design; only the new span is a hard
        # fidelity requirement. The raw turns stay retrievable either way.
        carried = facts_retained(span.merge, text) if span.merge.strip() else 1.0
        if carried < self._cfg.context.fidelity_min:
            log.info(
                "early summary detail carried at %.2f for %s span %s", carried, session_id, span.raw
            )
        if fidelity < self._cfg.context.fidelity_min:
            log.warning(
                "ERR-CTX-003: summary fidelity %.2f (carried %.2f) below %.2f for %s span %s",
                fidelity,
                carried,
                self._cfg.context.fidelity_min,
                session_id,
                span.raw,
            )
            self._fail(key)
            return

        try:
            summary_seq = await self._memory.append_summary(
                session_id,
                covers=span.covers,
                text=text,
                model=self._model_name(),
                fidelity=fidelity,
            )
        except Exception as exc:
            log.warning("ERR-CTX-002: summary for %s not written: %s", session_id, exc)
            self._fail(key)
            return

        self._failures.pop(key, None)
        self._preempted[session_id] = 0
        self._start_seq[session_id] = span.covers[1] + 1
        await self._apply_candidate(session_id, summary_seq, arguments.get("memory_candidate"))

    async def _request(self, messages: list[Message], expected: int) -> dict[str, Any] | None:
        result: dict[str, Any] | None = None
        stream = self._llm.stream(
            messages,
            [SAVE_SUMMARY_TOOL],
            temperature=COMPRESSION_TEMPERATURE,
            max_tokens=self._cfg.context.summary_max_tokens,
            first_token_ms=self._cfg.context.compress_first_token_ms,
            expected_prompt_tokens=expected,
        )
        async def consume() -> None:
            nonlocal result
            async for event in stream:
                if isinstance(event, ToolCalls):
                    for call in event.calls:
                        if call.name == SAVE_SUMMARY_NAME:
                            result = call.arguments
                elif isinstance(event, Done) and event.reason in ("error", "error_tool_args"):
                    return
        await consume()
        return result

    async def _apply_candidate(self, session_id: str, summary_seq: int, candidate: Any) -> None:
        if self._cfg.context.memory_ops_max < 1 or not isinstance(candidate, dict):
            return
        kind = candidate.get("kind")
        body = candidate.get("body")
        reason = candidate.get("reason")
        if kind not in MEMORY_KINDS or not isinstance(body, str) or not body.strip():
            return
        if not isinstance(reason, str) or not reason.strip():
            return
        similar = await asyncio.to_thread(
            self._memory.find_similar, kind, body, threshold=MEMORY_OVERLAP_THRESHOLD
        )
        if similar is not None:
            await asyncio.to_thread(
                self._memory.append_memory_audit,
                {
                    "ts": _now_iso(),
                    "session_id": session_id,
                    "source": "compression",
                    "action": "rejected",
                    "memory_id": similar,
                    "reason": f"overlaps {similar}",
                    "summary_seq": summary_seq,
                },
            )
            return
        try:
            memory_id = await asyncio.to_thread(
                self._memory.write_memory,
                kind=kind,
                body=body,
                reason=f"compression {summary_seq}: {reason.strip()}",
                source_session=session_id,
                tags=(),
            )
        except Exception as exc:
            log.warning("ERR-CTX-002: memory candidate for %s not written: %s", session_id, exc)
            return
        await asyncio.to_thread(
            self._memory.append_memory_audit,
            {
                "ts": _now_iso(),
                "session_id": session_id,
                "source": "compression",
                "action": "add",
                "memory_id": memory_id,
                "reason": reason.strip(),
                "summary_seq": summary_seq,
            },
        )

    def _fixed_tokens(self) -> int:
        """The fixed overhead this module can see: permanent memory."""
        memory_block = self._memory.load_permanent()
        if not memory_block:
            return 0
        return estimate_messages([{"role": "system", "content": f"Permanent memory:\n{memory_block}"}])

    def _calibration(self) -> float:
        return getattr(self._llm, "calibration_ratio", 1.0)

    def _model_name(self) -> str:
        return f"{self._cfg.llm.provider}/{self._cfg.llm.model}"

    def _prune_failures(self, session_id: str, start_seq: int) -> None:
        for key in [key for key in self._failures if key[0] == session_id and key[1] < start_seq]:
            self._failures.pop(key, None)

    def _fail(self, key: tuple[str, int]) -> None:
        count = self._failures.get(key, 0) + 1
        self._failures[key] = count
        if count >= self._cfg.context.max_attempts_per_span:
            log.info("ERR-CTX-004: %s span from seq %d failed %d times", key[0], key[1], count)


__all__ = [
    "Compressor",
    "PromptBudget",
    "Span",
    "Unit",
    "choose_span",
    "estimate_messages",
    "estimate_tokens",
    "fit",
    "group_turns",
    "heard_text",
    "retained_facts",
    "span_as_heard",
]
