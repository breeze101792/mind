"""ADR-0022 across a long conversation: the real Agent, Memory, and scripted provider.

Every turn is driven through the bus and every scheduled compression is awaited
on the turn boundary, so no assertion needs a sleep and no run depends on wall
clock timing. The scripted provider answers turns with "ok" and summarises a
compression request the way a competent model does: it keeps the facts of the
previous summary it was handed and folds in the new `User:` lines. The summary
text is then a direct function of the compression input, which is what lets the
test tell whether old turns survive the chain.

A double that dropped the previous summary would make every carry check fail
(`ERR-CTX-003 carried 0.00`) and the chain would stop after one compression, so
the double also exercises the merge path the fix added.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections import Counter
from dataclasses import replace

from mind.core import agent as agent_module
from mind.core.compression import (
    SUMMARY_MARKER,
    SUMMARY_SYSTEM_PREFIX,
    estimate_messages,
    estimate_tokens,
    group_turns,
    retained_facts,
)
from mind.core.llm.base import Done, ToolCall, ToolCalls, Usage
from mind.core.llm.mock import MockProvider
from mind.core.memory.store import Memory

from support import agent_stack

TURNS = 200
DISABLED_TURNS = 80
DISABLED_LIMIT = 1200
MIN_RECENT = 2
LIMIT = 2000
TS = "2026-11-28T09:00:00+08:00"
PLANTED = "planted ZEBRA4711 owner Mallory"
PLANTED_TOKEN = "ZEBRA4711"
MEMORY_TOTAL_BUDGET = 2  # two adds, then every later candidate repeats the first
SESSION = "long"
DISABLED_SESSION = "long-disabled"
PREVIOUS_HEADER = "Previous summary"
NEW_TURNS_HEADER = "New turns to fold in:"
USER_PREFIX = "User: "
SUMMARY_JOIN = " ; "
FACT_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_:-]{3,}")
FACT_DIGITS = re.compile(r"\d+")
SCRIPTED_SUMMARY_MAX_TOKENS = 500  # one whole fact per covered turn, no transcript
MEMORY_ADS = (
    "preference alpha unit metric",
    "preference beta unit imperial",
)


def scripted_user(index: int) -> str:
    if index == 0:
        return PLANTED
    return f"q{index:05d} z{index:05d}"


def _fact_key(token: str) -> str:
    """Two spellings of one fact collapse: `q00013` and `z00013` key on `00013`."""
    digits = "".join(FACT_DIGITS.findall(token))
    return digits or token.casefold()


def summarise_input(content: str) -> str:
    """One compression input in, the facts of it out.

    The compressor sends the previous summary above `New turns to fold in:`, so
    a competent model keeps those facts and folds in the new `User:` lines. The
    double keeps whole fact tokens (a number, a name, an id) and drops a token
    whose digits it already holds, which is what keeps the scripted summary to
    one short token per covered turn instead of a growing transcript. Whole
    tokens matter: `ZEBRA4711` must survive as one string.
    """
    previous, header, new = content.partition(NEW_TURNS_HEADER)
    if header:
        lines = [
            line
            for line in previous.splitlines()
            if line.strip() and not line.startswith(PREVIOUS_HEADER)
        ]
        source = new
    else:
        lines = []
        source = content
    lines += [
        line[len(USER_PREFIX) :]
        for line in source.splitlines()
        if line.startswith(USER_PREFIX)
    ]

    facts: list[str] = []
    keys: set[str] = set()
    for line in lines:
        for token in FACT_TOKEN.findall(line):
            key = _fact_key(token)
            if key in keys:
                continue
            keys.add(key)
            facts.append(token)
    return SUMMARY_JOIN.join(facts)


def context_cfg(cfg, *, enabled: bool, limit: int = LIMIT):
    return replace(
        cfg,
        llm=replace(cfg.llm, context_budget_tokens=limit, completion_reserve_tokens=0),
        context=replace(
            cfg.context,
            enabled=enabled,
            compress_at=0.80,
            resume_below=0.78,
            min_recent_turns=MIN_RECENT,
            min_compress_turns=1,
            max_compress_tokens=3000,
            summary_max_tokens=600,
            summary_timeout_ms=2000,
            compress_first_token_ms=1000,
            fidelity_min=0.8,
            memory_ops_max=1,
            max_attempts_per_span=3,
        ),
    )


class ScriptedProvider(MockProvider):
    """`ok` for a turn; a competent summary of the compression input otherwise."""

    def __init__(self) -> None:
        super().__init__()
        self.compression_calls: list[list[dict]] = []
        self.summaries: list[str] = []
        self.candidates: list[dict] = []

    @staticmethod
    def _is_compression(tools) -> bool:
        return bool(tools) and any(spec["name"] == "save_summary" for spec in tools)

    def _candidate(self, index: int) -> dict:
        body = MEMORY_ADS[index] if index < len(MEMORY_ADS) else MEMORY_ADS[0]
        return {"kind": "preference", "body": body, "reason": f"turn batch {index}"}

    async def stream(self, messages, tools=None, **kwargs):
        if not self._is_compression(tools):
            async for event in super().stream(messages, tools, **kwargs):
                yield event
            return

        self.compression_calls.append(list(messages))
        summary = summarise_input(messages[-1]["content"])
        self.summaries.append(summary)
        candidate = self._candidate(len(self.compression_calls) - 1)
        self.candidates.append(candidate)
        yield ToolCalls(
            (
                ToolCall(
                    f"call-{len(self.compression_calls)}",
                    "save_summary",
                    {"summary": summary, "memory_candidate": candidate},
                ),
            )
        )
        yield Usage(0, 0)
        yield Done("complete")


class GatedProvider(MockProvider):
    """Answers turns; a compression request blocks until the test cancels it."""

    def __init__(self) -> None:
        super().__init__()
        self.started = asyncio.Event()

    async def stream(self, messages, tools=None, **kwargs):
        if tools and any(spec["name"] == "save_summary" for spec in tools):
            self.started.set()
            await asyncio.Event().wait()  # cancelled by preempt or aclose
            return
        async for event in super().stream(messages, tools, **kwargs):
            yield event


async def _turn(stack, session: str, text: str) -> None:
    sub = stack.bus.subscribe(session)
    try:
        await stack.agent.handle_input(text=text, source="cli", session_id=session)
        async with asyncio.timeout(10):
            while True:
                event = await sub.next_event()
                if event.type == "turn.end":
                    return
    finally:
        stack.bus.unsubscribe(sub)


async def _settle(stack, session: str) -> None:
    """Run the compression scheduled this turn to completion on the boundary."""
    task = stack.compressor._tasks.get(session)
    if task is not None and not task.done():
        await asyncio.wait_for(task, timeout=10)


def _records(memory: Memory, session: str) -> list[dict]:
    path = memory.session_path(session)
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _memory_audit(memory: Memory) -> list[dict]:
    directory = memory._root / "audit"
    if not directory.exists():
        return []
    entries: list[dict] = []
    for path in directory.glob("memory-*.jsonl"):
        entries.extend(
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        )
    return entries


def _memory_files(memory: Memory) -> list:
    directory = memory._root / "memory" / "permanent"
    return sorted(directory.glob("MEM-*.md")) if directory.exists() else []


def _summary_unit(messages: list[dict]) -> dict | None:
    for message in messages:
        if (message.get("content") or "").startswith(SUMMARY_SYSTEM_PREFIX):
            return message
    return None


def _tail(messages: list[dict]) -> list[dict]:
    """The reserved unit: everything between the newest history and the question."""
    return messages[-1 - 2 * MIN_RECENT : -1]


def _expected_tail(memory: Memory, session: str, covers_end: int, user_seq: int) -> list[dict]:
    views = memory.load_recent_turns(session, covers_end + 1)
    views = [view for view in views if view.seq < user_seq]
    groups = group_turns(views)
    reserved = [turn for group in groups[-MIN_RECENT:] for turn in group]
    return agent_module._history_messages(reserved)


def _covered_user_texts(records: list[dict], covers_end: int) -> list[str]:
    return [
        record["text"]
        for record in records
        if record.get("role") == "user" and record["seq"] <= covers_end
    ]


async def _converse(stack, provider: ScriptedProvider, session: str, turns: int) -> dict:
    """Drive the conversation; check the tail and every swap as they happen."""
    memory = stack.memory
    max_estimate = 0
    swaps = 0
    previous_summary = None
    swap_report: list[dict] = []

    for index in range(turns):
        text = scripted_user(index)
        before = memory.load_summary(session)
        await _turn(stack, session, text)
        await _settle(stack, session)
        after = memory.load_summary(session)

        records = _records(memory, session)
        user_seq = next(
            record["seq"]
            for record in records
            if record.get("role") == "user" and record["text"] == text
        )
        call = provider.calls[-1]
        estimate = estimate_messages(call, provider.tool_sets[-1] or ())
        max_estimate = max(max_estimate, estimate)

        # The prompt this turn sent must keep exactly the records after the
        # summary it was built with, byte for byte.
        covers_end = before.covers[1] if before is not None else 0
        expected_tail = _expected_tail(memory, session, covers_end, user_seq)
        if expected_tail:
            assert call[-1 - len(expected_tail) : -1] == expected_tail, (
                f"turn {index} rewrote its reserved tail"
            )

        if before is not None:
            unit = _summary_unit(call)
            assert unit is not None, "a stored summary must be in the prompt"
            assert unit["content"] == (
                f"{SUMMARY_SYSTEM_PREFIX}{before.text.strip()}\n{SUMMARY_MARKER}"
            )
            chat = [
                message.get("content") or ""
                for message in call
                if message.get("role") in ("user", "assistant")
            ]
            assert all(
                covered not in content
                for covered in _covered_user_texts(records, before.covers[1])
                for content in chat
            ), f"turn {index} kept a covered record in the chat history"

        if after is not None and (before is None or after.seq != before.seq):
            # The swap-in happens on the next turn. Build that prompt twice now,
            # with and without the new summary; only the prefix may differ.
            probe = agent_module.TurnRequest(
                kind="user",
                turn_id=f"probe-{index}",
                session_id=session,
                text=scripted_user(index + 1),
            )
            with_summary = await stack.agent._build_units(probe, after, 0)
            without_summary = await stack.agent._build_units(probe, previous_summary, 0)
            swapped = agent_module._flatten_units(with_summary)
            untouched = agent_module._flatten_units(without_summary)

            unit = _summary_unit(swapped)
            assert unit is not None, "the pending summary must be in the next prompt"
            assert _tail(swapped) == _tail(untouched), (
                "the retained tail must be byte-identical across the swap"
            )
            chat = [
                message.get("content") or ""
                for message in swapped
                if message.get("role") in ("user", "assistant")
            ]
            assert all(
                covered not in content
                for covered in _covered_user_texts(records, after.covers[1])
                for content in chat
            ), "a covered record must not stay in the chat history"
            swap_report.append(
                {"turn": index, "covers": after.covers, "removed": len(untouched) - len(swapped)}
            )
            swaps += 1
        previous_summary = after

    return {"max_estimate": max_estimate, "swaps": swaps, "swap_report": swap_report}


async def test_long_conversation_compresses_repeatedly_and_keeps_every_turn(cfg, mcp_server):
    small = context_cfg(cfg, enabled=True)
    provider = ScriptedProvider()
    spans: list[tuple[int, int]] = []

    async with agent_stack(small, mcp_server, provider=provider) as stack:
        original_load_span = stack.memory.load_span

        def recording(session_id: str, from_seq: int, to_seq: int):
            spans.append((from_seq, to_seq))
            return original_load_span(session_id, from_seq, to_seq)

        stack.memory.load_span = recording
        measured = await _converse(stack, provider, SESSION, TURNS)

        records = _records(stack.memory, SESSION)
        summaries = [record for record in records if record.get("role") == "summary"]
        turns = [record for record in records if record.get("role") in ("user", "assistant")]
        user_seqs = {
            record["text"]: record["seq"]
            for record in records
            if record.get("role") == "user"
        }
        facts = {
            "turns": TURNS,
            "compressions": len(provider.compression_calls),
            "summaries": len(summaries),
            "max_estimate": measured["max_estimate"],
            "swaps": measured["swaps"],
            "covers": [record["covers"] for record in summaries],
            "summary_tokens": (
                estimate_tokens(summaries[-1]["text"]) if summaries else 0
            ),
        }
        print("measured:", facts, measured["swap_report"])

        # ---------------------------------------------------- compressions
        assert len(provider.compression_calls) >= 3, (
            f"compression must trigger repeatedly, got {len(provider.compression_calls)}"
        )
        assert len(summaries) == len(provider.compression_calls), (
            "every answered compression wrote one summary"
        )

        # ---------------------------------------------------- merge
        # The previous summary is the only copy of the turns already covered,
        # so every compression after the first must be handed it (ADR-0022 §2).
        # This pins the merge the fix added, not just the outcome it produces.
        for index, compression_call in enumerate(provider.compression_calls):
            content = compression_call[-1]["content"]
            if index == 0:
                assert PREVIOUS_HEADER not in content, "the first span has no summary to merge"
                continue
            carried, header, new = content.partition(NEW_TURNS_HEADER)
            previous = provider.summaries[index - 1]
            assert PREVIOUS_HEADER in carried, (
                f"compression {index} did not send the previous summary: {content[:80]!r}"
            )
            assert header, f"compression {index} sent no new turns section"
            assert previous in carried, (
                f"compression {index} rewrote the previous summary "
                f"({previous[:60]!r} is not in the carried section)"
            )
            assert PLANTED_TOKEN in carried, (
                f"compression {index} lost turn 0's {PLANTED_TOKEN} from the carried summary"
            )
            assert PLANTED_TOKEN not in new, (
                f"compression {index} re-summarised the covered turn 0"
            )
            assert new.strip().startswith(USER_PREFIX), (
                f"compression {index} did not start the new span at a user record"
            )

        # ---------------------------------------------------- summary chain
        assert summaries
        assert all(record["covers"][0] == 1 for record in summaries), (
            "covers[0] is the fixed start of the prefix"
        )
        ends = [record["covers"][1] for record in summaries]
        assert all(later > earlier for earlier, later in zip(ends, ends[1:])), (
            f"covers[1] must strictly advance, got {ends}"
        )
        assert len(spans) == len(summaries)
        conversation = {
            record["seq"] for record in records if record.get("role") in ("user", "assistant")
        }
        covered_records: set[int] = set()
        for index, (record, span) in enumerate(zip(summaries, spans)):
            assert span[1] == record["covers"][1], (
                f"summary {index} read to {span[1]} but claims {record['covers']}"
            )
            # Summary records take seq numbers too, so the raw span is contiguous
            # over conversation records, not over every integer.
            fresh = {seq for seq in conversation if span[0] <= seq <= span[1]}
            assert fresh, f"summary {index} summarised no conversation record"
            assert not (fresh & covered_records), "successive spans must not overlap"
            if index:
                next_seq = min(seq for seq in conversation if seq > spans[index - 1][1])
                assert span[0] == next_seq, (
                    f"summary {index} starts at {span[0]}, not at the next record {next_seq}"
                )
            else:
                assert span[0] == 1, "the first span starts at the first record"
            covered_records |= fresh
        assert all(
            seq in covered_records for seq in conversation if seq <= ends[-1]
        ), "covers must not claim a record that no span read"
        # The scripted summary holds one whole fact per covered user turn and
        # nothing else, so it stays small and invents no fact.
        for record in summaries:
            covered_text = "\n".join(_covered_user_texts(records, record["covers"][1]))
            parts = record["text"].split(SUMMARY_JOIN)
            assert all(part in covered_text for part in parts), (
                f"summary {record['covers']} holds a fact no span read"
            )
            assert record["text"] in provider.summaries, "the stored text is the scripted one"
            assert estimate_tokens(record["text"]) <= SCRIPTED_SUMMARY_MAX_TOKENS, (
                f"summary {record['covers']} grew to "
                f"{estimate_tokens(record['text'])} tokens"
            )
        assert measured["swaps"] >= 2, (
            f"at least two summaries must be swapped into a prompt, got {measured['swaps']}"
        )

        # ---------------------------------------------------- budget
        assert measured["max_estimate"] <= LIMIT, (
            f"the prompt estimate reached {measured['max_estimate']} over the {LIMIT} limit"
        )

        # ---------------------------------------------------- facts
        # (checked last: it is the assertion that fails until the previous
        # summary is sent with the next span)
        for index in range(TURNS):
            token = PLANTED_TOKEN if index == 0 else f"q{index:05d}"
            expected = f"sess:{SESSION}:{user_seqs[scripted_user(index)]}"
            passages = stack.memory.search(token, kinds={"session"})
            assert any(passage.doc_id == expected for passage in passages), (
                f"turn {index} is no longer retrievable from the raw index"
            )

        # ---------------------------------------------------- memory candidates
        audit = _memory_audit(stack.memory)
        adds = [entry for entry in audit if entry.get("action") == "add"]
        rejected = [entry for entry in audit if entry.get("action") == "rejected"]
        files = _memory_files(stack.memory)
        assert len(adds) == MEMORY_TOTAL_BUDGET, (
            f"exactly {MEMORY_TOTAL_BUDGET} candidates are new, got {len(adds)}"
        )
        assert len(files) == len(adds), "one file per accepted candidate"
        assert rejected, "a repeated candidate must be rejected with an audit entry"
        assert len(rejected) == len(provider.compression_calls) - MEMORY_TOTAL_BUDGET
        assert len(audit) <= len(provider.compression_calls), "one memory op per compression"
        per_summary = Counter(entry["summary_seq"] for entry in adds)
        assert max(per_summary.values()) == 1, "at most one add per compression"
        assert all(entry["source"] == "compression" for entry in audit)
        assert all(entry["session_id"] == SESSION for entry in audit)
        facts["memory_adds"] = len(adds)
        facts["memory_rejects"] = len(rejected)

        # ---------------------------------------------------- facts
        final = summaries[-1]
        covered = stack.memory.load_span(SESSION, *spans[-1])
        fidelity = retained_facts(covered, final["text"])
        fact_present = PLANTED_TOKEN in final["text"]
        assert len(turns) == 2 * TURNS, "no turn record was dropped or rewritten"

    disabled = await _disabled_difference(cfg, mcp_server)
    print("disabled:", disabled)

    # The summary chain is the only copy of an old turn that reaches the model,
    # so the latest summary must still carry what it claims to cover (ADR-0022 §2).
    assert fact_present and fidelity >= small.context.fidelity_min, (
        f"the latest summary covers seq {final['covers']} but its text is "
        f"{final['text'][:120]!r}; turn 0's {PLANTED_TOKEN} is "
        f"{'present' if fact_present else 'missing'} and retained_facts over the "
        f"covered span is {fidelity:.3f} (minimum {small.context.fidelity_min})"
    )


async def _disabled_difference(cfg, mcp_server) -> dict:
    """The same script with compression off: nothing summarised, the net drops instead."""
    off = replace(
        context_cfg(cfg, enabled=False, limit=DISABLED_LIMIT),
        data_dir=cfg.data_dir.parent / "disabled.mind",
    )
    provider = ScriptedProvider()
    async with agent_stack(off, mcp_server, provider=provider) as stack:
        measured = await _converse(stack, provider, DISABLED_SESSION, DISABLED_TURNS)
        records = _records(stack.memory, DISABLED_SESSION)
        final_prompt = provider.calls[-1]
        chat_records = [
            record for record in records if record.get("role") in ("user", "assistant")
        ]
        user_messages = [message for message in final_prompt if message.get("role") == "user"]

        assert stack.compressor._tasks == {}, "compression is never scheduled when disabled"
        assert provider.compression_calls == [], "no summary request is made"
        assert not any(record.get("role") == "summary" for record in records)
        assert _memory_files(stack.memory) == []
        assert _memory_audit(stack.memory) == []
        assert measured["max_estimate"] <= off.llm.context_budget_tokens, (
            f"the safety net kept the prompt at {measured['max_estimate']} tokens"
        )
        assert len(chat_records) == 2 * DISABLED_TURNS, "the raw conversation is complete"
        assert all(message.get("content") != PLANTED for message in final_prompt), (
            "the safety net drops the oldest history instead of summarising it"
        )
        assert stack.memory.search(PLANTED_TOKEN, kinds={"session"}), (
            "the raw record is still there even though the prompt lost it"
        )
        assert len(user_messages) < DISABLED_TURNS, "some history had to be dropped"
        assert len(user_messages) > MIN_RECENT, "the net drops only what it must"
        return {
            "max_estimate": measured["max_estimate"],
            "compressions": len(provider.compression_calls),
            "user_messages_in_final_prompt": len(user_messages),
        }


async def test_a_preempted_compression_writes_nothing(cfg, mcp_server):
    small = context_cfg(cfg, enabled=True)
    provider = GatedProvider()
    async with agent_stack(small, mcp_server, provider=provider) as stack:
        session = "preempted"
        for index in range(20):
            await stack.memory.append_turn(
                session,
                {"role": "user", "ts": TS, "text": scripted_user(index + 1)},
            )
            await stack.memory.append_turn(
                session,
                {
                    "role": "assistant",
                    "ts": TS,
                    "turn_id": f"t{index}",
                    "display_text": "ok",
                    "spoken_text": "ok",
                    "reason": "complete",
                },
            )
        seeded = len(_records(stack.memory, session))

        assert stack.compressor.schedule(session, fixed_tokens=500)
        task = stack.compressor._tasks[session]
        await asyncio.wait_for(provider.started.wait(), timeout=5)

        await _turn(stack, session, "a new question")
        stack.compressor.preempt(None)
        await asyncio.gather(task, *stack.compressor._tasks.values(), return_exceptions=True)

        records = _records(stack.memory, session)
        assert not any(record.get("role") == "summary" for record in records)
        assert _memory_files(stack.memory) == []
        assert _memory_audit(stack.memory) == []
        assert stack.compressor._failures == {}, "a preempted request is not a failure"
        assert len(records) == seeded + 2, "only the turn itself wrote records"
        assert provider.calls, "the turn still ran"
