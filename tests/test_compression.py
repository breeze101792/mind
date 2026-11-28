"""Host acceptance tests for ADR-0022 (`docs/testing/cases.md` T-CTX-01..19, 21..30).

Unit tests cover the pure policy functions (estimate, span choice, heard text,
the safety-net `fit`). Integration tests drive the real `Memory`, `Compressor`,
`Agent`, and a scripted `MockProvider` against a tmp data directory; nothing
reaches the network.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import replace

import httpx
import pytest

from mind.core.compression import (
    CJK_CHARS_PER_TOKEN,
    OTHER_CHARS_PER_TOKEN,
    PREEMPT_SKIP_AFTER,
    SAVE_SUMMARY_TOOL,
    SUMMARY_MARKER,
    SUMMARY_SYSTEM_PREFIX,
    Compressor,
    PromptBudget,
    Unit,
    choose_span,
    estimate_messages,
    estimate_tokens,
    fit,
    group_turns,
    heard_text,
    retained_facts,
    span_as_heard,
)
from mind.core.agent import TurnRequest
from mind.core.llm.base import Done, Usage
from mind.core.llm.mock import MockProvider, Script, ScriptToolCall
from mind.core.llm.ollama import OllamaProvider
from mind.core.memory.store import Memory, SummaryRecord, TurnView

from support import agent_stack

TS = "2026-11-28T09:00:00+08:00"
GROUP_CHARS = 45  # 45 ascii chars -> 11 tokens, +4 overhead -> 15 per message, 30 per group


# ---------------------------------------------------------------- helpers


def _pairs(
    count: int,
    *,
    start_seq: int = 1,
    user_text=None,
    assistant_text=None,
) -> list[TurnView]:
    """`count` user+assistant groups with monotonic sequence numbers."""
    user_text = user_text or (lambda i: "x" * GROUP_CHARS)
    assistant_text = assistant_text or (lambda i: "y" * GROUP_CHARS)
    turns: list[TurnView] = []
    seq = start_seq
    for index in range(count):
        turns.append(TurnView(role="user", seq=seq, display_text=user_text(index)))
        seq += 1
        turns.append(
            TurnView(
                role="assistant",
                seq=seq,
                turn_id=f"t{index}",
                display_text=assistant_text(index),
                spoken_text=assistant_text(index),
            )
        )
        seq += 1
    return turns


async def _seed(
    memory: Memory,
    session: str,
    count: int,
    *,
    user_text=None,
    assistant_text=None,
) -> None:
    user_text = user_text or (lambda i: "x" * GROUP_CHARS)
    assistant_text = assistant_text or (lambda i: "y" * GROUP_CHARS)
    for index in range(count):
        await memory.append_turn(
            session, {"role": "user", "ts": TS, "text": user_text(index)}
        )
        await memory.append_turn(
            session,
            {
                "role": "assistant",
                "ts": TS,
                "display_text": assistant_text(index),
                "spoken_text": assistant_text(index),
                "reason": "complete",
            },
        )


def _ctx_cfg(
    cfg,
    *,
    budget: int = 240,
    reserve: int = 0,
    min_recent: int = 2,
    min_compress: int = 1,
    max_compress: int = 12000,
    summary_max: int = 50,
    timeout_ms: int = 2000,
    first_token_ms: int = 1000,
    fidelity: float = 0.8,
    attempts: int = 3,
):
    return replace(
        cfg,
        llm=replace(
            cfg.llm,
            context_budget_tokens=budget,
            completion_reserve_tokens=reserve,
        ),
        context=replace(
            cfg.context,
            min_recent_turns=min_recent,
            min_compress_turns=min_compress,
            max_compress_tokens=max_compress,
            summary_max_tokens=summary_max,
            summary_timeout_ms=timeout_ms,
            compress_first_token_ms=first_token_ms,
            fidelity_min=fidelity,
            max_attempts_per_span=attempts,
        ),
    )


def _group_count(span) -> int:
    return (span.raw[1] - span.raw[0]) // 2 + 1


def _flatten_units(units) -> list[dict]:
    return [message for unit in units for message in unit.messages]


async def _run(compressor: Compressor, session: str) -> None:
    assert compressor.schedule(session, fixed_tokens=0)
    await asyncio.wait_for(compressor._tasks[session], timeout=5)


async def _turn(stack, session: str, text: str = "hi"):
    sub = stack.bus.subscribe(session)
    await stack.agent.handle_input(text=text, source="cli", session_id=session)
    async with asyncio.timeout(5):
        while True:
            event = await sub.next_event()
            if event.type == "turn.end":
                return event


def _records(memory: Memory, session: str) -> list[dict]:
    path = memory.session_path(session)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# ---------------------------------------------------------------- T-CTX-01


def test_measured_ratios():
    text = "中" * 1000 + "a" * 4500
    expected = 1000 / CJK_CHARS_PER_TOKEN + 4500 / OTHER_CHARS_PER_TOKEN
    estimate = estimate_tokens(text)
    assert abs(estimate - expected) / expected <= 0.02

    english = estimate_tokens("a" * 4500)
    assert abs(english - 4500 / OTHER_CHARS_PER_TOKEN) / (4500 / OTHER_CHARS_PER_TOKEN) <= 0.02
    assert abs(english - 1000) <= 20


# ---------------------------------------------------------------- T-CTX-02


def test_estimate_edges_and_tool_schema():
    assert estimate_tokens("") == 0
    assert estimate_tokens("a") == 1
    assert estimate_tokens("中") == 1
    large = estimate_tokens("a" * 100_000)
    assert large > 0
    assert estimate_tokens("a" * 1000) == estimate_tokens("a" * 1000)

    messages = [{"role": "user", "content": "hello"}]
    without = estimate_messages(messages)
    with_tools = estimate_messages(messages, (SAVE_SUMMARY_TOOL,))
    assert with_tools > without
    assert estimate_messages([]) == 0


# ---------------------------------------------------------------- T-CTX-03


def _scheduled(budget: PromptBudget, estimate: int) -> bool:
    """The agent's test: `_prepare` schedules when the effective estimate reaches trigger."""
    return budget.effective(estimate) >= budget.trigger


def test_trigger_boundary_at_eighty_percent():
    budget = PromptBudget(limit=1000, trigger=800, target=650)
    assert not _scheduled(budget, 799)  # 79.9% of limit
    assert _scheduled(budget, 800)  # 80.0% of limit

    amplified = PromptBudget(limit=1000, trigger=800, target=650, ratio=1.3)
    assert amplified.limit == 1000, "ratio must not enlarge the limit"
    assert amplified.effective(799) == int(799 * 1.3) == 1038
    assert _scheduled(amplified, 799)
    assert _scheduled(amplified, 800)


def test_budget_is_built_once_from_config(cfg):
    budget = PromptBudget.from_config(cfg)
    limit = cfg.llm.context_budget_tokens - cfg.llm.completion_reserve_tokens
    assert budget.limit == limit
    assert budget.trigger == int(cfg.context.compress_at * limit)
    assert budget.target == int(cfg.context.resume_below * limit)


# ---------------------------------------------------------------- T-CTX-04


def test_shortest_prefix_and_compress_cap():
    turns = _pairs(100)
    limit = 3750  # 100 groups * 30 tokens is exactly 80% of this
    target_65 = int(0.65 * limit)
    target_40 = int(0.40 * limit)
    b65 = PromptBudget(limit=limit, trigger=int(0.8 * limit), target=target_65)
    b40 = PromptBudget(limit=limit, trigger=int(0.8 * limit), target=target_40)

    s65 = choose_span(
        turns, None, 0, b65, min_recent_turns=8, min_compress_turns=4, max_compress_tokens=12000
    )
    s40 = choose_span(
        turns, None, 0, b40, min_recent_turns=8, min_compress_turns=4, max_compress_tokens=12000
    )
    assert s65 is not None and s40 is not None
    assert _group_count(s65) == 19
    assert _group_count(s40) == 51
    assert _group_count(s65) < _group_count(s40)

    # Shortest prefix: one group fewer no longer reaches the target.
    def predicted_for(count: int) -> int:
        return 3000 - count * 30 + estimate_tokens(SUMMARY_MARKER)

    assert predicted_for(_group_count(s65)) == s65.predicted
    assert s65.predicted <= target_65 < predicted_for(_group_count(s65) - 1)
    assert s40.predicted <= target_40 < predicted_for(_group_count(s40) - 1)
    assert 30 * _group_count(s65) <= 12000
    assert 30 * _group_count(s40) <= 12000


def test_compress_cap_limits_the_span():
    turns = _pairs(100)
    budget = PromptBudget(limit=3750, trigger=3000, target=0)  # unreachable target
    span = choose_span(
        turns, None, 0, budget, min_recent_turns=8, min_compress_turns=4, max_compress_tokens=300
    )
    assert span is not None
    assert _group_count(span) == 10
    assert 30 * _group_count(span) <= 300


# ---------------------------------------------------------------- T-CTX-05


def test_retention_window_is_never_covered():
    turns = _pairs(20, start_seq=11)
    summary = SummaryRecord(seq=100, covers=(1, 10), text="previous summary", model="m", fidelity=1.0)
    budget = PromptBudget(limit=100_000, trigger=80_000, target=0)  # force max prefix
    span = choose_span(
        turns,
        summary,
        0,
        budget,
        min_recent_turns=8,
        min_compress_turns=4,
        max_compress_tokens=120_000,
    )
    assert span is not None
    assert span.raw[0] == summary.covers[1] + 1 == 11
    assert span.covers[0] == summary.covers[0] == 1
    assert span.raw[1] < turns[-2 * 8].seq, "the last 8 groups must be outside the span"
    reserved = [turn for turn in turns[-2 * 8 :]]
    assert all(turn.seq > span.raw[1] for turn in reserved)


# ---------------------------------------------------------------- T-CTX-06


def test_group_boundaries_keep_report_and_half_open_turns():
    turns = [
        TurnView(role="user", seq=1, display_text="q"),
        TurnView(role="assistant", seq=2, display_text="a"),
        TurnView(role="assistant", seq=3, display_text="report", turn_id="r"),
        TurnView(role="user", seq=4, display_text="still open"),
    ]
    groups = group_turns(turns)
    assert [[turn.seq for turn in group] for group in groups] == [[1, 2], [3], [4]]
    assert groups[1][0].role == "assistant", "a report turn is its own group"


async def test_current_user_record_is_not_history(cfg, mcp_server):
    provider = MockProvider([Script(["ok"])])
    async with agent_stack(cfg, mcp_server, provider=provider) as stack:
        await _turn(stack, "s1", "hi")
    user_messages = [
        message
        for message in provider.calls[0]
        if message["role"] == "user" and message["content"] == "hi"
    ]
    assert len(user_messages) == 1, "the current user record must not be replayed as history"


# ---------------------------------------------------------------- T-CTX-07


class _SummaryAfterFirstRound(MockProvider):
    """Writes a summary once the first tool round has streamed."""

    def __init__(self, scripts, memory: Memory, session: str, covers=(1, 4)) -> None:
        super().__init__(scripts)
        self._memory = memory
        self._session = session
        self._covers = covers

    async def stream(self, messages, tools=None, **kwargs):
        if len(self.calls) == 1:
            await self._memory.append_summary(
                self._session,
                covers=self._covers,
                text="User Assistant",
                model="mock",
                fidelity=1.0,
            )
        async for event in super().stream(messages, tools, **kwargs):
            yield event


async def test_summary_swaps_only_on_the_next_turn(cfg, mcp_server):
    scripts = [
        Script([ScriptToolCall("t.echo", {"x": "1"})]),
        Script([ScriptToolCall("t.echo", {"x": "2"})]),
        Script(["final answer"]),
        Script(["second turn"]),
    ]
    memory = Memory(cfg)
    memory.ensure_layout()
    await _seed(memory, "s7", 12)
    provider = _SummaryAfterFirstRound(scripts, memory, "s7")
    async with agent_stack(cfg, mcp_server, provider=provider) as stack:
        await _turn(stack, "s7", "start")
        assert len(provider.calls) == 3, "three streams in one turn"
        for call in provider.calls[:3]:
            assert not any(
                message.get("content", "").startswith(SUMMARY_SYSTEM_PREFIX) for message in call
            ), "the summary must not be swapped in mid-turn"
        # The history portion is identical between rounds: only tool units were appended.
        assert provider.calls[1][: len(provider.calls[0])] == provider.calls[0]
        assert provider.calls[2][: len(provider.calls[1])] == provider.calls[1]

        await _turn(stack, "s7", "again")
    assert len(provider.calls) == 4
    assert any(
        message.get("content", "").startswith(SUMMARY_SYSTEM_PREFIX)
        for message in provider.calls[3]
    )


# ---------------------------------------------------------------- T-CTX-08


async def test_swap_preserves_the_reserved_tail_byte_for_byte(cfg, mcp_server):
    memory = Memory(cfg)
    memory.ensure_layout()
    await _seed(memory, "plain", 20)
    await _seed(memory, "summed", 20)
    await memory.append_summary(
        "summed", covers=(1, 24), text="earlier summary", model="mock", fidelity=1.0
    )
    provider = MockProvider([Script(["a"]), Script(["b"])])
    async with agent_stack(cfg, mcp_server, provider=provider) as stack:
        await _turn(stack, "plain", "hi")
        await _turn(stack, "summed", "hi")
    plain_call, summed_call = provider.calls[0], provider.calls[1]
    tail = 2 * cfg.context.min_recent_turns
    assert plain_call[-tail:] == summed_call[-tail:], "the reserved tail must be unchanged"
    assert any(
        message.get("content", "").startswith(SUMMARY_SYSTEM_PREFIX) for message in summed_call
    )
    assert not any(
        message.get("content", "").startswith(SUMMARY_SYSTEM_PREFIX) for message in plain_call
    )
    assert len(summed_call) < len(plain_call), "only the covered prefix is replaced"


# ---------------------------------------------------------------- T-CTX-09


async def test_summary_survives_reload_and_stays_out_of_recent_and_index(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    session = "s9"
    await _seed(memory, session, 3)
    await memory.append_summary(
        session,
        covers=(1, 4),
        text="UNIQUESUMMARYTOKEN",
        model="mock/model",
        fidelity=0.91,
    )
    memory.close()

    reopened = Memory(cfg)
    reopened.ensure_layout()
    summary = reopened.load_summary(session)
    assert summary is not None
    assert summary.covers == (1, 4)
    assert summary.text == "UNIQUESUMMARYTOKEN"
    assert summary.fidelity == pytest.approx(0.91)
    assert summary.model == "mock/model"

    turns = reopened.load_recent_turns(session)
    assert len(turns) == 6
    assert all(turn.role in ("user", "assistant") for turn in turns)
    assert reopened.search("UNIQUESUMMARYTOKEN") == []
    assert reopened.rebuild_index() == 6


# ---------------------------------------------------------------- T-CTX-10


def test_heard_text_uses_narration_and_the_cut_prefix():
    record = {
        "role": "assistant",
        "narration_text": "讓我想想。",
        "display_text": "明天多雲，午後有雨。",
        "spoken_text": "明天多雲，午後有雨。",
        "heard_chars": 4,
    }
    heard = heard_text(record)
    assert heard.startswith("讓我想想。明天多雲")
    assert "午後有雨" not in heard
    assert "第 4 字" in heard

    english = heard_text(
        {
            "role": "assistant",
            "display_text": "The weather is fine today",
            "spoken_text": "",
            "heard_chars": 11,
        }
    )
    assert english.startswith("The weather")
    assert "fine" not in english
    assert "character 11" in english

    assert heard_text({"role": "assistant", "display_text": "full", "spoken_text": "said"}) == "said"
    assert heard_text({"role": "user", "text": "問句"}) == "問句"


# ---------------------------------------------------------------- T-CTX-11


async def test_low_fidelity_is_a_failure_and_writes_nothing(cfg, caplog):
    caplog.set_level(logging.INFO)
    low = _ctx_cfg(cfg)
    memory = Memory(low)
    memory.ensure_layout()
    session = "s11"
    await _seed(
        memory,
        session,
        10,
        user_text=lambda i: "訂單 1234 交給 Alice",
        assistant_text=lambda i: "已記錄 5678 給 Bobby",
    )
    records = memory.load_span(session, 1, 20)
    assert retained_facts(records, "摘要內容") < low.context.fidelity_min

    provider = MockProvider([Script([ScriptToolCall("save_summary", {"summary": "摘要內容"})])])
    compressor = Compressor(low, provider, memory)
    for attempt in range(3):
        assert compressor.schedule(session, fixed_tokens=0)
        await asyncio.wait_for(compressor._tasks[session], timeout=5)
        assert memory.load_summary(session) is None
        assert compressor._failures[(session, 1)] == attempt + 1
    assert not compressor.schedule(session, fixed_tokens=0), "the cap stops rescheduling"
    assert caplog.text.count("ERR-CTX-003") >= 3


async def test_old_summary_detail_may_fade_while_the_new_span_holds(cfg, caplog):
    """The previous summary is carried, but the cap may drop old detail.

    Only the new span is a hard fidelity requirement; the carried section is
    best-effort because a fixed-size summary cannot keep every old fact.
    """
    caplog.set_level(logging.INFO)
    small = _ctx_cfg(cfg)
    memory = Memory(small)
    memory.ensure_layout()
    session = "s12-carried"
    await _seed(
        memory,
        session,
        14,
        user_text=lambda i: "NEWFACT2222",
        assistant_text=lambda i: "ok",
    )
    await memory.append_summary(
        session, covers=(1, 16), text="OLDFACT9999", model="scripted", fidelity=1.0
    )
    provider = MockProvider(
        [Script([ScriptToolCall("save_summary", {"summary": "NEWFACT2222"})])]
    )
    compressor = Compressor(small, provider, memory)
    assert compressor.schedule(session, fixed_tokens=0)
    await asyncio.wait_for(compressor._tasks[session], timeout=5)

    latest = memory.load_summary(session)
    assert latest is not None, "a summary that keeps the new span must still be written"
    assert latest.covers[0] == 1 and latest.covers[1] > 16
    assert "early summary detail carried at 0.00" in caplog.text
    assert compressor._failures == {}


# ---------------------------------------------------------------- T-CTX-12


async def test_preempt_cancels_only_its_own_session(cfg):
    small = _ctx_cfg(cfg, min_recent=2, summary_max=50)
    memory = Memory(small)
    memory.ensure_layout()
    for session in ("A", "B"):
        await _seed(
            memory,
            session,
            6,
            user_text=lambda i: "1234",
            assistant_text=lambda i: "5678",
        )
    provider = MockProvider(
        [Script([("delay", 200), ScriptToolCall("save_summary", {"summary": "User Assistant 1234 5678"})])]
    )
    compressor = Compressor(small, provider, memory)
    assert compressor.schedule("A")
    assert compressor.schedule("B")
    compressor.preempt("A")
    await asyncio.gather(*compressor._tasks.values(), return_exceptions=True)

    assert memory.load_summary("A") is None
    assert memory.load_summary("B") is not None


# ---------------------------------------------------------------- T-CTX-13


async def test_failure_cap_is_keyed_by_start_seq(cfg, caplog):
    caplog.set_level(logging.INFO)
    small = _ctx_cfg(cfg)
    memory = Memory(small)
    memory.ensure_layout()
    session = "s13"
    await _seed(memory, session, 10)
    provider = MockProvider([Script(["no summary call"])])
    compressor = Compressor(small, provider, memory)

    for attempt in range(3):
        assert compressor.schedule(session, fixed_tokens=0)
        await asyncio.wait_for(compressor._tasks[session], timeout=5)
        assert compressor._failures[(session, 1)] == attempt + 1
    assert not compressor.schedule(session, fixed_tokens=0)
    assert caplog.text.count("ERR-CTX-001") >= 3

    await memory.append_summary(session, covers=(1, 2), text="User Assistant", model="m", fidelity=1.0)
    await compressor._compress(session)  # the new start_seq is re-read from the summary
    assert compressor._failures.get((session, 3)) == 1
    assert compressor.schedule(session, fixed_tokens=0), "a new start_seq resets the count"
    await asyncio.wait_for(compressor._tasks[session], timeout=5)
    assert compressor._failures.get((session, 3)) == 2
    assert memory.load_summary(session) is not None, "the conversation and its summary survive"


# ---------------------------------------------------------------- T-CTX-14 / 15


SUMMARY_WITH_FACTS = "User Assistant neovim"


def _candidate_provider(summary: str, candidate=None) -> MockProvider:
    arguments = {"summary": summary}
    if candidate is not None:
        arguments["memory_candidate"] = candidate
    return MockProvider([Script([ScriptToolCall("save_summary", arguments)])])


def _memory_audit(memory: Memory) -> list[dict]:
    directory = memory._root / "audit"
    if not directory.exists():
        return []
    entries = []
    for path in directory.glob("memory-*.jsonl"):
        entries.extend(
            json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
        )
    return entries


async def test_overlapping_memory_candidate_is_rejected_with_an_audit(cfg):
    small = _ctx_cfg(cfg)
    memory = Memory(small)
    memory.ensure_layout()
    session = "s14"
    await _seed(
        memory,
        session,
        6,
        user_text=lambda i: "我喜歡 neovim 編輯器",
        assistant_text=lambda i: "好的記下了",
    )
    existing = memory.write_memory(
        kind="preference",
        body="我喜歡 neovim 編輯器",
        reason="said so",
        source_session=session,
    )
    provider = _candidate_provider(
        SUMMARY_WITH_FACTS,
        {"kind": "preference", "body": "我喜歡 neovim 編輯器", "reason": "duplicate"},
    )
    compressor = Compressor(small, provider, memory)
    await _run(compressor, session)

    assert memory.load_summary(session) is not None
    files = list((memory._root / "memory" / "permanent").glob("MEM-*.md"))
    assert len(files) == 1, "the duplicate must not be written"
    audit = _memory_audit(memory)
    rejected = [entry for entry in audit if entry.get("action") == "rejected"]
    assert rejected and rejected[0]["memory_id"] == existing


async def test_absent_memory_candidate_writes_nothing(cfg):
    small = _ctx_cfg(cfg)
    memory = Memory(small)
    memory.ensure_layout()
    session = "s15"
    await _seed(
        memory,
        session,
        6,
        user_text=lambda i: "我喜歡 neovim 編輯器",
        assistant_text=lambda i: "好的記下了",
    )
    provider = _candidate_provider(SUMMARY_WITH_FACTS)
    compressor = Compressor(small, provider, memory)
    await _run(compressor, session)

    assert memory.load_summary(session) is not None
    assert list((memory._root / "memory" / "permanent").glob("MEM-*.md")) == []
    assert _memory_audit(memory) == []


# ---------------------------------------------------------------- T-CTX-16


def _tool_unit(index: int, content: str) -> Unit:
    return Unit(
        f"tools-{index}",
        (
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": f"c{index}",
                        "type": "function",
                        "function": {"name": "t.echo", "arguments": "{}"},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": f"c{index}", "name": "t.echo", "content": content},
        ),
        "shrink",
    )


def _safety_units() -> list[Unit]:
    return [
        Unit("system", ({"role": "system", "content": "s" * 100},), "pin"),
        Unit("retrieval", ({"role": "system", "content": "r" * 200},), "drop"),
        Unit(
            "history",
            (
                {"role": "user", "content": "h" * 300},
                {"role": "assistant", "content": "i" * 300},
            ),
            "drop",
        ),
        _tool_unit(1, "t" * 400),
        _tool_unit(2, "n" * 60),
        Unit("reserved", ({"role": "assistant", "content": "z" * 100},), "pin"),
    ]


def test_safety_net_shrinks_then_drops_and_pins_survive():
    units = _safety_units()
    before = _flatten_units(units)
    shrunk_tool = "t" * 200 + "[... 100 chars omitted]" + "t" * 100
    shrunk = [dict(message) for message in before]
    shrunk[5]["content"] = shrunk_tool
    shrunk_estimate = estimate_messages(shrunk)
    assert estimate_messages(before) > shrunk_estimate

    # 1. Shrinking the old tool result is enough: retrieval and history stay.
    fitted = fit(units, PromptBudget(limit=shrunk_estimate, trigger=0, target=0))
    assert [message["content"] for message in fitted] == [
        message["content"] for message in shrunk
    ]
    assert any(message["content"].startswith("r" * 10) for message in fitted)
    assert any(message["content"] == "h" * 300 for message in fitted)
    assert units[0].messages[0]["content"] == "s" * 100, "fit never mutates its input"
    assert units[-1].messages[0]["content"] == "z" * 100

    # 2. Still over after shrinking: retrieval drops next, history stays.
    limit = shrunk_estimate - 1
    fitted = fit(units, PromptBudget(limit=limit, trigger=0, target=0))
    assert not any(message["content"].startswith("r" * 10) for message in fitted)
    assert any(message["content"] == "h" * 300 for message in fitted)

    # 3. Only then does old history drop; pins still survive.
    retrieval_estimate = estimate_messages([{"role": "system", "content": "r" * 200}])
    tight = shrunk_estimate - retrieval_estimate - 1
    fitted = fit(units, PromptBudget(limit=tight, trigger=0, target=0))
    assert not any(message["content"] == "h" * 300 for message in fitted)
    assert any(message["content"] == "s" * 100 for message in fitted)
    assert any(message["content"] == "z" * 100 for message in fitted)
    assert estimate_messages(fitted) <= tight


# ---------------------------------------------------------------- T-CTX-17


def _paired_after_fit(messages: list[dict]) -> bool:
    """Every tool message has a preceding assistant that declares its call id."""
    call_ids: set[str] = set()
    for message in messages:
        if message["role"] == "assistant":
            for call in message.get("tool_calls") or ():
                call_ids.add(call["id"])
        elif message["role"] == "tool":
            if message["tool_call_id"] not in call_ids:
                return False
    return True


def test_tool_groups_stay_atomic_under_fit():
    units = [
        Unit("system", ({"role": "system", "content": "s" * 100},), "pin"),
        _tool_unit(1, "a" * 400),
        _tool_unit(2, "b" * 400),
        _tool_unit(3, "c" * 400),
        _tool_unit(4, "d" * 400),
        Unit("reserved", ({"role": "assistant", "content": "z" * 100},), "pin"),
    ]
    fitted = fit(units, PromptBudget(limit=1, trigger=0, target=0))
    assert _paired_after_fit(fitted), "no orphan role=tool may appear"
    tool_messages = [message for message in fitted if message["role"] == "tool"]
    calls = [
        call for message in fitted if message["role"] == "assistant" for call in message.get("tool_calls") or ()
    ]
    assert len(tool_messages) == len(calls) == 4
    newest = [message for message in fitted if message["role"] == "tool"][-1]
    assert newest["content"] == "d" * 400, "the newest tool round stays intact"
    assert sum(1 for message in tool_messages if "chars omitted" in message["content"]) == 3


# ---------------------------------------------------------------- T-CTX-18


def _sse(prompt_tokens: int, completion_tokens: int, *, usage: bool = True) -> str:
    chunks: list[dict] = [{"choices": [{"delta": {"content": "hi"}}]}]
    if usage:
        chunks.append(
            {"choices": [], "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens}}
        )
    return "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"


def _ollama(cfg, body: str, captured: list[dict]):
    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return httpx.Response(200, text=body)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OllamaProvider(cfg.llm, client=client), client


async def _drain(provider, *, expected: int | None = None):
    return [
        event
        async for event in provider.stream(
            [{"role": "user", "content": "x"}], None, expected_prompt_tokens=expected
        )
    ]


async def test_payload_usage_and_calibration(cfg):
    captured: list[dict] = []
    provider, client = _ollama(cfg, _sse(150, 7), captured)
    try:
        events = await _drain(provider, expected=100)
    finally:
        await client.aclose()
    assert captured[0]["stream_options"] == {"include_usage": True}
    assert any(isinstance(event, Usage) and event.prompt_tokens == 150 for event in events)
    assert provider.calibration_ratio == pytest.approx(1.15)


async def test_truncated_prompt_tokens_are_not_used_for_calibration(cfg, caplog):
    captured: list[dict] = []
    provider, client = _ollama(cfg, _sse(50, 3), captured)
    try:
        await _drain(provider, expected=100)
    finally:
        await client.aclose()
    assert provider.calibration_ratio == 1.0
    assert "ERR-LLM-005" in caplog.text


async def test_missing_usage_does_not_calibrate(cfg):
    captured: list[dict] = []
    provider, client = _ollama(cfg, _sse(0, 0, usage=False), captured)
    try:
        await _drain(provider, expected=100)
    finally:
        await client.aclose()
    assert provider.calibration_ratio == 1.0


# ---------------------------------------------------------------- T-CTX-19

FACT_NUMBERS = ("4711", "8242", "1937", "5603", "7788", "9012")
FACT_NAMES = ("Alice", "Bobby", "Carol", "David")
ALL_FACTS = FACT_NUMBERS + FACT_NAMES
SUMMARY_FACTS = "User Assistant " + " ".join(ALL_FACTS)


def _fact_user(index: int) -> str:
    if index < 20:
        return f"專案 {FACT_NUMBERS[index % len(FACT_NUMBERS)]} 由 {FACT_NAMES[index % len(FACT_NAMES)]} 負責"
    return "我們繼續討論這件事"


async def test_long_scripted_session_keeps_every_fact_recoverable(cfg):
    small = _ctx_cfg(cfg, max_compress=60, summary_max=50)
    memory = Memory(small)
    memory.ensure_layout()
    session = "s19"
    await _seed(
        memory,
        session,
        200,
        user_text=_fact_user,
        assistant_text=lambda i: "好的我知道了",
    )
    provider = MockProvider([Script([ScriptToolCall("save_summary", {"summary": SUMMARY_FACTS})])])
    compressor = Compressor(small, provider, memory)
    for _ in range(5):
        await _run(compressor, session)
    assert len(provider.calls) == 5, "five compressions ran"

    summary = memory.load_summary(session)
    assert summary is not None
    for fact in ALL_FACTS:
        assert fact in summary.text, f"{fact} is missing from the final summary"
    covered = memory.load_span(session, *summary.covers)
    assert retained_facts(covered, summary.text) >= small.context.fidelity_min
    for fact in ALL_FACTS:
        passages = memory.search(fact, kinds={"session"})
        assert passages, f"{fact} is neither in the summary nor in the raw index"


# ---------------------------------------------------------------- T-CTX-21


async def test_summary_write_failure_leaves_the_conversation_working(cfg, mcp_server, monkeypatch, caplog):
    provider = MockProvider(
        [
            Script([ScriptToolCall("save_summary", {"summary": "User Assistant"})]),
            Script(["hello"]),
        ]
    )
    async with agent_stack(cfg, mcp_server, provider=provider) as stack:
        await _seed(stack.memory, "s21", 16, user_text=lambda i: "我們聊聊天", assistant_text=lambda i: "好的")
        before = len(_records(stack.memory, "s21"))

        async def boom(*args, **kwargs):
            raise OSError("read-only sessions dir")

        monkeypatch.setattr(stack.memory, "append_summary", boom)
        assert stack.compressor.schedule("s21", fixed_tokens=0)
        await asyncio.wait_for(stack.compressor._tasks["s21"], timeout=5)
        assert stack.memory.load_summary("s21") is None
        assert "ERR-CTX-002" in caplog.text

        end = await _turn(stack, "s21", "still there")
        assert end.payload["reason"] == "complete"
        assert len(_records(stack.memory, "s21")) > before
        assert stack.compressor.schedule("s21", fixed_tokens=0), "the next trigger retries"
        stack.compressor.preempt("s21")


# ---------------------------------------------------------------- T-CTX-22


def test_span_as_heard_keeps_roles_and_cut_prefix():
    records = [
        {"role": "user", "text": "天氣如何"},
        {
            "role": "assistant",
            "turn_id": "t1",
            "narration_text": "讓我想想。",
            "display_text": "明天多雲，午後有雨。",
            "spoken_text": "明天多雲，午後有雨。",
        },
        {"role": "playback", "turn_id": "t1", "heard_chars": 4},
        {"role": "assistant", "turn_id": "t2", "display_text": "spoken full", "spoken_text": "only this"},
        {"role": "assistant", "turn_id": "t3", "display_text": "fallback text"},
    ]
    lines = span_as_heard(records)
    assert lines[0] == "User: 天氣如何"
    assert lines[1].startswith("Assistant: 讓我想想。明天多雲")
    assert "午後有雨" not in lines[1]
    assert lines[2] == "Assistant: only this"
    assert lines[3] == "Assistant: fallback text"


# ---------------------------------------------------------------- T-CTX-23


async def test_compression_stream_carries_its_own_deadline(cfg):
    small = _ctx_cfg(cfg, timeout_ms=50, first_token_ms=10, summary_max=20)
    memory = Memory(small)
    memory.ensure_layout()
    session = "s23"
    await _seed(memory, session, 6)
    provider = MockProvider(
        [Script([("delay", 300), ScriptToolCall("save_summary", {"summary": "User Assistant"})])]
    )
    compressor = Compressor(small, provider, memory)
    assert compressor.schedule(session, fixed_tokens=0)
    await asyncio.wait_for(compressor._tasks[session], timeout=2)
    assert provider.kwargs[0]["first_token_ms"] == small.context.compress_first_token_ms == 10
    assert provider.kwargs[0]["max_tokens"] == small.context.summary_max_tokens == 20
    assert memory.load_summary(session) is None, "the hanging step was cancelled"
    assert compressor._failures[(session, 1)] == 1


async def test_conversation_stream_carries_no_compression_limits(cfg, mcp_server):
    provider = MockProvider([Script(["ok"])])
    async with agent_stack(cfg, mcp_server, provider=provider) as stack:
        await _turn(stack, "s23b", "hi")
    assert provider.kwargs[0]["first_token_ms"] is None
    assert provider.kwargs[0]["max_tokens"] is None


# ---------------------------------------------------------------- T-CTX-24


async def test_load_recent_turns_has_no_turn_cap(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    session = "s24"
    await _seed(
        memory,
        session,
        100,
        user_text=lambda i: "u" * 2000,
        assistant_text=lambda i: "a" * 2000,
    )
    path = memory.session_path(session)
    assert path.stat().st_size > 256 * 1024, "the tail cannot hold the whole file"

    turns = memory.load_recent_turns(session, since_seq=1)
    assert len(turns) == 200, "100 groups, not a 40-turn slice"
    assert turns[0].seq == 1
    assert turns[-1].seq == 200


# ---------------------------------------------------------------- T-CTX-25


async def test_load_span_includes_the_playback_of_the_last_covered_answer(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    session = "s25"
    await memory.append_turn(session, {"role": "user", "ts": TS, "text": "天氣如何"})
    await memory.append_turn(
        session,
        {
            "role": "assistant",
            "ts": TS,
            "turn_id": "t1",
            "narration_text": "讓我想想。",
            "display_text": "明天多雲，午後有雨。",
            "spoken_text": "明天多雲，午後有雨。",
            "reason": "complete",
        },
    )
    end_seq = 2
    assert await memory.append_playback(session, turn_id="t1", heard_chars=4, reason="barge_in")
    await memory.append_turn(session, {"role": "user", "ts": TS, "text": "下一件事"})

    records = memory.load_span(session, 1, end_seq)
    assert [record["role"] for record in records] == ["user", "assistant", "playback"]
    assert records[-1]["turn_id"] == "t1"
    assert records[-1]["heard_chars"] == 4
    assert all(record.get("text") != "下一件事" for record in records), "the span stops at end_seq"

    lines = span_as_heard(records)
    assert lines[0] == "User: 天氣如何"
    assert lines[1].startswith("Assistant: 讓我想想。明天多雲")
    assert "午後有雨" not in lines[1], "the user never heard the rest of the answer"


# ---------------------------------------------------------------- T-CTX-26


def test_cut_marker_and_role_labels_are_not_facts():
    records = [
        {"role": "user", "text": "訂單 1234 交給 Alice"},
        {
            "role": "assistant",
            "turn_id": "t1",
            "display_text": "已記錄 5678 給 Bobby 與 Carol",
            "spoken_text": "已記錄 5678 給 Bobby 與 Carol",
        },
        {"role": "playback", "turn_id": "t1", "heard_chars": 8},
    ]
    summary = "訂單 1234 交給 Alice，已記錄 5678"
    assert retained_facts(records, summary) == 1.0, "every heard fact is in the summary"

    # `User:`, `Assistant:`, and the marker's "第 8 字" are not source facts.
    assert retained_facts(records, "User Assistant 8") < 1.0
    assert retained_facts(records, "1234 Alice 5678") == 1.0
    assert retained_facts(records, "1234 Alice") == pytest.approx(2 / 3)


# ---------------------------------------------------------------- T-CTX-27


def test_oversized_groups_still_yield_a_cap_sized_prefix():
    turns = _pairs(20)  # 30 tokens per group
    cap = 90  # 90 / 4 min-compress turns is below one group
    budget = PromptBudget(limit=100_000, trigger=80_000, target=0)  # unreachable target
    span = choose_span(
        turns, None, 0, budget, min_recent_turns=8, min_compress_turns=4, max_compress_tokens=cap
    )
    assert span is not None, "a cap-sized prefix is still worth summarising"
    assert _group_count(span) == 3
    assert 30 * _group_count(span) <= cap
    assert 30 * (_group_count(span) + 1) > cap, "the next group would break the cap"
    assert span.covers == (1, span.raw[1])


# ---------------------------------------------------------------- T-CTX-28


def _bulky_tool_spec() -> dict:
    return {
        "name": "t.bulky",
        "description": "d" * 600,
        "input_schema": {"type": "object", "properties": {"x": {"type": "string"}}},
        "server": "t",
        "definition_hash": "bulky",
    }


async def test_schema_only_overflow_is_fitted_without_an_error(cfg, mcp_server, caplog):
    caplog.set_level(logging.INFO)
    tools = [_bulky_tool_spec()]
    units = [
        Unit("system", ({"role": "system", "content": "s" * 100},), "pin"),
        Unit("retrieval", ({"role": "system", "content": "r" * 400},), "drop"),
        Unit("user", ({"role": "user", "content": "hi"},), "pin"),
    ]
    pinned = [unit for unit in units if unit.policy == "pin"]
    # One token of room over the pinned messages plus their schemas.
    limit = estimate_messages(_flatten_units(pinned), tools) + 1
    before = _flatten_units(units)
    assert estimate_messages(before) < limit, "the messages alone are under the limit"
    assert estimate_messages(before, tools) > limit, "the schema alone overflows"

    tight = replace(
        cfg,
        llm=replace(cfg.llm, context_budget_tokens=limit, completion_reserve_tokens=0),
    )
    provider = MockProvider([Script(["ok"])])
    async with agent_stack(tight, mcp_server, provider=provider) as stack:
        fitted, estimate = stack.agent._prepare(units, tools, "s28")
        assert "ERR-AGT-005" not in caplog.text

    assert not any(message.get("content", "").startswith("r" * 10) for message in fitted)
    assert estimate_messages(fitted, tools) <= limit
    assert estimate == estimate_messages(fitted, tools)


BIG_TOOL_CHARS = 2000
SMALL_TOOL_CHARS = 300
SAFETY_NET_SLACK = 20


def _tool_heavy_scripts() -> list[Script]:
    return [
        Script([ScriptToolCall("t.echo", {"x": "z" * BIG_TOOL_CHARS})]),
        Script([ScriptToolCall("t.echo", {"x": "q" * SMALL_TOOL_CHARS})]),
        Script(["done"]),
    ]


async def test_end_to_end_safety_net_fits_a_tool_heavy_turn(cfg, mcp_server, caplog):
    caplog.set_level(logging.INFO)
    probe = MockProvider(_tool_heavy_scripts())
    async with agent_stack(cfg, mcp_server, provider=probe) as stack:
        await _turn(stack, "s28probe", "qzxv")
    probe_tools = probe.tool_sets[-1] or ()
    full = estimate_messages(probe.calls[-1], probe_tools)
    assert full > SAFETY_NET_SLACK

    # Room for the pinned prompt plus both tool rounds, and nothing more.
    limit = full - SAFETY_NET_SLACK
    tight = replace(
        cfg,
        llm=replace(cfg.llm, context_budget_tokens=limit, completion_reserve_tokens=0),
    )
    provider = MockProvider(_tool_heavy_scripts())
    async with agent_stack(tight, mcp_server, provider=provider) as stack:
        end = await _turn(stack, "s28tight", "wqzk")
    assert end.payload["reason"] == "complete"

    sent = provider.calls[-1]
    tools = provider.tool_sets[-1] or ()
    assert estimate_messages(sent, tools) <= limit, "the request sent to the model fits"
    assert all(
        estimate_messages(call, specs or ()) <= limit
        for call, specs in zip(provider.calls, provider.tool_sets)
    ), "every request of the turn fits, not just the last"
    assert "ERR-AGT-005" not in caplog.text
    assert _paired_after_fit(sent), "no orphan role=tool message"
    tool_messages = [message for message in sent if message["role"] == "tool"]
    assert len(tool_messages) == 2, "both tool rounds survive with their calls"
    shrunk = [message for message in tool_messages if "chars omitted" in message["content"]]
    assert len(shrunk) == 1, "only the older tool round was shrunk"
    assert "z" * 100 in shrunk[0]["content"], "the big round is the one that was shrunk"


# ---------------------------------------------------------------- T-CTX-29


class _GateOnStart(MockProvider):
    """Signals when a compression stream has started."""

    def __init__(self, scripts) -> None:
        super().__init__(scripts)
        self.started = asyncio.Event()

    async def stream(self, messages, tools=None, **kwargs):
        self.started.set()
        async for event in super().stream(messages, tools, **kwargs):
            yield event


async def _cancelled_attempt(compressor: Compressor, provider: _GateOnStart, session: str) -> None:
    provider.started.clear()
    assert compressor.schedule(session, fixed_tokens=0)
    task = compressor._tasks[session]
    await asyncio.wait_for(provider.started.wait(), timeout=5)
    compressor.preempt(session)
    await asyncio.gather(task, return_exceptions=True)


async def test_third_preemption_lets_the_compression_finish(cfg):
    small = _ctx_cfg(cfg)
    memory = Memory(small)
    memory.ensure_layout()
    session = "s29"
    await _seed(
        memory,
        session,
        6,
        user_text=lambda i: "1234",
        assistant_text=lambda i: "5678",
    )
    seeded = len(_records(memory, session))
    summary_text = "User Assistant 1234 5678"
    provider = _GateOnStart(
        [Script([("delay", 100), ScriptToolCall("save_summary", {"summary": summary_text})])]
    )
    compressor = Compressor(small, provider, memory)

    for attempt in range(PREEMPT_SKIP_AFTER):
        await _cancelled_attempt(compressor, provider, session)
        assert memory.load_summary(session) is None, f"attempt {attempt + 1} wrote a summary"
        assert len(_records(memory, session)) == seeded, "a cancelled attempt writes nothing"
    assert compressor._preempted[session] == PREEMPT_SKIP_AFTER

    provider.started.clear()
    assert compressor.schedule(session, fixed_tokens=0)
    task = compressor._tasks[session]
    await asyncio.wait_for(provider.started.wait(), timeout=5)
    compressor.preempt(session)  # third time: the compressor is left alone
    await asyncio.wait_for(task, timeout=5)

    summary = memory.load_summary(session)
    assert summary is not None, "the third attempt finished and wrote its summary"
    assert summary.text == summary_text
    assert compressor._preempted[session] == 0, "a written summary resets the counter"
    summaries = [record for record in _records(memory, session) if record.get("role") == "summary"]
    assert len(summaries) == 1, "only the surviving attempt wrote a record"
    assert _memory_audit(memory) == []
    assert list((memory._root / "memory" / "permanent").glob("MEM-*.md")) == []


# ---------------------------------------------------------------- T-CTX-30


async def _seed_with_a_half_open_current_turn(memory: Memory, session: str) -> int:
    """Five groups, the current turn's lone user record (seq 11), then two groups."""
    seq = 0
    for index in range(5):
        await memory.append_turn(session, {"role": "user", "ts": TS, "text": "uu"})
        seq += 1
        await memory.append_turn(
            session,
            {
                "role": "assistant",
                "ts": TS,
                "turn_id": f"t{index}",
                "display_text": "aa",
                "spoken_text": "aa",
                "reason": "complete",
            },
        )
        seq += 1
    await memory.append_turn(session, {"role": "user", "ts": TS, "text": "CURRENTTURN"})
    seq += 1
    assert seq == 11
    for index, (user_text, assistant_text) in enumerate(
        (("LATERUSER", "LATERANSWER"), ("LATERUSERX", "LATERANSWERX"))
    ):
        await memory.append_turn(session, {"role": "user", "ts": TS, "text": user_text})
        await memory.append_turn(
            session,
            {
                "role": "assistant",
                "ts": TS,
                "turn_id": f"later{index}",
                "display_text": assistant_text,
                "spoken_text": assistant_text,
                "reason": "complete",
            },
        )
    return seq


async def test_exclude_seq_keeps_the_current_user_record_out_of_the_span(cfg):
    small = _ctx_cfg(cfg, min_recent=2, summary_max=0)
    memory = Memory(small)
    memory.ensure_layout()
    session = "s30a"
    plain = "s30b"
    current_user_seq = await _seed_with_a_half_open_current_turn(memory, session)
    assert current_user_seq == 11
    assert await _seed_with_a_half_open_current_turn(memory, plain) == current_user_seq

    turns = memory.load_recent_turns(session)
    filtered = [turn for turn in turns if turn.seq != current_user_seq]
    assert all(
        current_user_seq not in [turn.seq for turn in group] for group in group_turns(filtered)
    ), "the excluded record is in no group"

    # A fixed overhead the target can never reach: the span is the largest eligible prefix.
    provider = MockProvider(
        [Script([ScriptToolCall("save_summary", {"summary": "User Assistant CURRENTTURN"})])]
    )
    compressor = Compressor(small, provider, memory)
    assert compressor.schedule(session, fixed_tokens=10_000, exclude_seq=current_user_seq)
    await asyncio.wait_for(compressor._tasks[session], timeout=5)
    assert compressor.schedule(plain, fixed_tokens=10_000)
    await asyncio.wait_for(compressor._tasks[plain], timeout=5)

    excluded_input = provider.calls[0][-1]["content"]
    whole_input = provider.calls[1][-1]["content"]
    assert "CURRENTTURN" not in excluded_input, "the current turn's own record is not summarised"
    assert "User: uu" in excluded_input, "the earlier groups are still in the span"
    assert "CURRENTTURN" in whole_input, "without the exclusion the record is inside the span"

    excluded = memory.load_summary(session)
    whole = memory.load_summary(plain)
    assert excluded is not None and whole is not None
    assert excluded.covers == (1, 10), "covers stops before the excluded record"
    assert whole.covers == (1, current_user_seq), "without the exclusion covers reaches it"


# ------------------------------------------------- coverage: policy edges


def test_choose_span_returns_none_when_the_summary_covers_every_turn():
    turns = _pairs(10)  # seq 1..20
    summary = SummaryRecord(seq=99, covers=(1, 20), text="all", model="m", fidelity=1.0)
    budget = PromptBudget(limit=1000, trigger=800, target=650)
    assert (
        choose_span(
            turns,
            summary,
            0,
            budget,
            min_recent_turns=2,
            min_compress_turns=1,
            max_compress_tokens=12000,
        )
        is None
    ), "a summary that already covers every turn leaves nothing to compress"


def test_choose_span_returns_none_below_min_compress_turns():
    turns = _pairs(10)  # ten groups; the last eight are reserved
    budget = PromptBudget(limit=1000, trigger=800, target=650)
    assert (
        choose_span(
            turns,
            None,
            0,
            budget,
            min_recent_turns=8,
            min_compress_turns=4,
            max_compress_tokens=12000,
        )
        is None
    ), "two eligible groups are not enough for a four-group minimum"


def test_choose_span_returns_none_when_the_first_group_exceeds_the_cap():
    turns = _pairs(20)  # 30 tokens per group
    budget = PromptBudget(limit=100_000, trigger=80_000, target=0)
    assert (
        choose_span(
            turns,
            None,
            0,
            budget,
            min_recent_turns=8,
            min_compress_turns=4,
            max_compress_tokens=29,
        )
        is None
    ), "a cap below one group leaves no legal prefix, not even a cap-sized one"


def test_span_as_heard_ignores_malformed_playback_records():
    records = [
        {"role": "user", "text": "q"},
        {"role": "assistant", "turn_id": "t1", "display_text": "answer", "spoken_text": "answer"},
        {"role": "playback", "turn_id": None, "heard_chars": 3},
        {"role": "playback", "turn_id": "", "heard_chars": 3},
        {"role": "playback", "turn_id": "t1", "heard_chars": "not a number"},
        {"role": "playback", "turn_id": "t1", "heard_chars": 2},
        {"role": "playback", "turn_id": "t1", "heard_chars": 5},
    ]
    lines = span_as_heard(records)
    assert lines[0] == "User: q"
    assert lines[1].startswith("Assistant: an\n")
    assert "character 2" in lines[1], "the first valid playback report wins"


def test_fit_leaves_content_that_cannot_shrink_alone():
    units = [
        Unit("system", ({"role": "system", "content": "s" * 200},), "pin"),
        Unit("empty", ({"role": "tool", "tool_call_id": "c0", "name": "t", "content": ""},), "shrink"),
        Unit("short", ({"role": "tool", "tool_call_id": "c1", "name": "t", "content": "abc"},), "shrink"),
        Unit("newest", ({"role": "tool", "tool_call_id": "c2", "name": "t", "content": "z" * 10},), "shrink"),
        Unit("reserved", ({"role": "assistant", "content": "done"},), "pin"),
    ]
    fitted = fit(units, PromptBudget(limit=1, trigger=0, target=0))
    contents = [message.get("content") for message in fitted]
    assert "" in contents, "an empty tool result is returned as it is"
    assert "abc" in contents, "a marker longer than the text is not an improvement"
    assert units[0].messages[0]["content"] == "s" * 200


def test_fit_is_a_noop_when_the_prompt_already_fits():
    units = [
        Unit("system", ({"role": "system", "content": "short"},), "pin"),
        Unit("retrieval", ({"role": "system", "content": "drop me"},), "drop"),
    ]
    before = _flatten_units(units)
    fitted = fit(units, PromptBudget(limit=10_000, trigger=0, target=0))
    assert fitted == before
    assert any(message["content"] == "drop me" for message in fitted)


# ------------------------------------------------- coverage: compressor edges


def test_schedule_refuses_when_compression_is_disabled(cfg):
    off = replace(cfg, context=replace(cfg.context, enabled=False))
    memory = Memory(off)
    memory.ensure_layout()
    compressor = Compressor(off, MockProvider([Script(["ok"])]), memory)
    assert compressor.schedule("s") is False
    assert compressor._tasks == {}, "a disabled compressor creates no task"


async def test_run_logs_and_swallows_an_unexpected_failure(cfg, caplog, monkeypatch):
    caplog.set_level(logging.INFO)
    small = _ctx_cfg(cfg)
    memory = Memory(small)
    memory.ensure_layout()
    session = "run-err"
    await _seed(memory, session, 6)

    def boom(*args, **kwargs):
        raise OSError("sessions directory disappeared")

    monkeypatch.setattr(memory, "load_summary", boom)
    compressor = Compressor(small, MockProvider([Script(["ok"])]), memory)
    assert compressor.schedule(session, fixed_tokens=0)
    await asyncio.wait_for(compressor._tasks[session], timeout=5)

    assert "ERR-CTX-001" in caplog.text
    assert compressor._failures == {}, "an escaping exception is not a span failure"
    assert not any(record.get("role") == "summary" for record in _records(memory, session))


async def test_compress_returns_at_the_failure_cap_without_a_request(cfg):
    small = _ctx_cfg(cfg)
    memory = Memory(small)
    memory.ensure_layout()
    session = "cap"
    await _seed(memory, session, 10)
    provider = MockProvider([Script(["no summary call"])])
    compressor = Compressor(small, provider, memory)
    for attempt in range(3):
        assert compressor.schedule(session, fixed_tokens=0)
        await asyncio.wait_for(compressor._tasks[session], timeout=5)
        assert compressor._failures[(session, 1)] == attempt + 1

    calls = len(provider.calls)
    await compressor._compress(session)  # direct call, past the cap
    assert len(provider.calls) == calls, "a capped span must not reach the model"
    assert memory.load_summary(session) is None


async def test_compress_does_nothing_when_no_group_is_eligible(cfg):
    small = _ctx_cfg(cfg, min_recent=2)
    memory = Memory(small)
    memory.ensure_layout()
    session = "nothing"
    await _seed(memory, session, 2)  # exactly the reservation window
    provider = MockProvider([Script([ScriptToolCall("save_summary", {"summary": "x"})])])
    compressor = Compressor(small, provider, memory)
    await _run(compressor, session)
    assert provider.calls == []
    assert memory.load_summary(session) is None
    assert compressor._failures == {}, "no eligible group is not a failure"


async def test_compress_reports_an_oversized_span_and_writes_nothing(cfg, caplog):
    caplog.set_level(logging.INFO)
    small = _ctx_cfg(cfg)
    small = replace(small, context=replace(small.context, max_span_bytes=32))
    memory = Memory(small)
    memory.ensure_layout()
    session = "oversized"
    await _seed(memory, session, 6)
    provider = MockProvider([Script([ScriptToolCall("save_summary", {"summary": "User Assistant"})])])
    compressor = Compressor(small, provider, memory)
    await _run(compressor, session)

    assert provider.calls == [], "an unreadable span is not sent"
    assert "ERR-MEM-009" in caplog.text
    assert memory.load_summary(session) is None


async def test_blank_summary_is_rejected(cfg, caplog):
    caplog.set_level(logging.INFO)
    small = _ctx_cfg(cfg)
    memory = Memory(small)
    memory.ensure_layout()
    session = "blank"
    await _seed(memory, session, 6)
    provider = MockProvider([Script([ScriptToolCall("save_summary", {"summary": "   "})])])
    compressor = Compressor(small, provider, memory)
    await _run(compressor, session)

    assert memory.load_summary(session) is None
    assert compressor._failures[(session, 1)] == 1
    assert "ERR-CTX-001" in caplog.text


async def test_a_different_tool_call_is_not_a_summary(cfg, caplog):
    caplog.set_level(logging.INFO)
    small = _ctx_cfg(cfg)
    memory = Memory(small)
    memory.ensure_layout()
    session = "other-tool"
    await _seed(memory, session, 6)
    provider = MockProvider(
        [Script([ScriptToolCall("save_memory", {"kind": "fact", "body": "x", "reason": "y"})])]
    )
    compressor = Compressor(small, provider, memory)
    await _run(compressor, session)

    assert memory.load_summary(session) is None
    assert compressor._failures[(session, 1)] == 1
    assert "did not call save_summary" in caplog.text


class _ErrorStream(MockProvider):
    async def stream(self, messages, tools=None, **kwargs):
        self.calls.append(list(messages))
        yield Done("error")


async def test_provider_error_during_compression_is_a_failure(cfg, caplog):
    caplog.set_level(logging.INFO)
    small = _ctx_cfg(cfg)
    memory = Memory(small)
    memory.ensure_layout()
    session = "provider-error"
    await _seed(memory, session, 6)
    compressor = Compressor(small, _ErrorStream(), memory)
    await _run(compressor, session)

    assert memory.load_summary(session) is None
    assert compressor._failures[(session, 1)] == 1
    assert "ERR-CTX-001" in caplog.text


@pytest.mark.parametrize(
    "candidate",
    [
        {"kind": "bogus", "body": "some durable fact", "reason": "why"},
        {"kind": "fact", "body": "   ", "reason": "why"},
        {"kind": "fact", "body": 42, "reason": "why"},
        {"kind": "fact", "body": "some durable fact"},
        {"kind": "fact", "body": "some durable fact", "reason": "   "},
    ],
)
async def test_an_invalid_memory_candidate_writes_nothing(cfg, candidate):
    small = _ctx_cfg(cfg)
    memory = Memory(small)
    memory.ensure_layout()
    session = "bad-candidate"
    await _seed(
        memory,
        session,
        6,
        user_text=lambda i: "我喜歡 neovim 編輯器",
        assistant_text=lambda i: "好的記下了",
    )
    provider = _candidate_provider("我喜歡 neovim 編輯器", candidate)
    compressor = Compressor(small, provider, memory)
    await _run(compressor, session)

    assert memory.load_summary(session) is not None
    assert list((memory._root / "memory" / "permanent").glob("MEM-*.md")) == []
    assert _memory_audit(memory) == []


async def test_a_valid_memory_candidate_is_written_and_audited(cfg):
    small = _ctx_cfg(cfg)
    memory = Memory(small)
    memory.ensure_layout()
    session = "good-candidate"
    await _seed(
        memory,
        session,
        6,
        user_text=lambda i: "我喜歡 neovim 編輯器",
        assistant_text=lambda i: "好的記下了",
    )
    provider = _candidate_provider(
        "我喜歡 neovim 編輯器",
        {"kind": "preference", "body": "使用者偏好 neovim 當主要編輯器", "reason": "stated twice"},
    )
    compressor = Compressor(small, provider, memory)
    await _run(compressor, session)

    summary = memory.load_summary(session)
    assert summary is not None
    files = list((memory._root / "memory" / "permanent").glob("MEM-*.md"))
    assert len(files) == 1
    text = files[0].read_text(encoding="utf-8")
    assert "kind: preference" in text
    assert f"source_session: {session}" in text
    assert f"reason: compression {summary.seq}: stated twice" in text

    audit = _memory_audit(memory)
    assert len(audit) == 1
    entry = audit[0]
    assert entry["source"] == "compression"
    assert entry["action"] == "add"
    assert entry["session_id"] == session
    assert entry["summary_seq"] == summary.seq
    assert entry["memory_id"] == "-".join(files[0].name.split("-")[:2])
    assert entry["reason"] == "stated twice"


async def test_a_failed_memory_write_keeps_the_summary(cfg, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    small = _ctx_cfg(cfg)
    memory = Memory(small)
    memory.ensure_layout()
    session = "memory-write-fail"
    await _seed(
        memory,
        session,
        6,
        user_text=lambda i: "我喜歡 neovim 編輯器",
        assistant_text=lambda i: "好的記下了",
    )

    def boom(**kwargs):
        raise OSError("memory directory read-only")

    monkeypatch.setattr(memory, "write_memory", boom)
    provider = _candidate_provider(
        "我喜歡 neovim 編輯器",
        {"kind": "preference", "body": "使用者偏好 neovim 當主要編輯器", "reason": "why"},
    )
    compressor = Compressor(small, provider, memory)
    await _run(compressor, session)

    assert memory.load_summary(session) is not None, "the summary is already written"
    assert "ERR-CTX-002" in caplog.text
    assert _memory_audit(memory) == [], "a failed write has nothing to audit"


# ------------------------------------------------- T-CTX-31 agent internals


async def test_build_units_puts_the_summary_before_history_and_pins_the_tail(cfg, mcp_server):
    provider = MockProvider([Script(["ok"])])
    async with agent_stack(cfg, mcp_server, provider=provider) as stack:
        memory = stack.memory
        session = "build-units"
        for index in range(20):
            await memory.append_turn(session, {"role": "user", "ts": TS, "text": f"hist{index:02d}"})
            await memory.append_turn(
                session,
                {
                    "role": "assistant",
                    "ts": TS,
                    "turn_id": f"t{index}",
                    "display_text": f"ans{index:02d}",
                    "spoken_text": f"ans{index:02d}",
                    "reason": "complete",
                },
            )
        current = await memory.append_turn(session, {"role": "user", "ts": TS, "text": "CURRENTTURN"})
        summary = SummaryRecord(seq=100, covers=(1, 10), text="EARLIER SUMMARY", model="m", fidelity=1.0)
        request = TurnRequest(
            kind="user", turn_id="now", session_id=session, text="CURRENTTURN"
        )
        units = await stack.agent._build_units(request, summary, current)

    labels = [unit.label for unit in units]
    assert labels[-1] == "user"
    summary_unit = units[labels.index("summary")]
    assert summary_unit.policy == "pin"
    assert summary_unit.messages == (
        {
            "role": "system",
            "content": f"{SUMMARY_SYSTEM_PREFIX}EARLIER SUMMARY\n{SUMMARY_MARKER}",
        },
    )

    history = [unit for unit in units if unit.label == "history"]
    assert history and all(unit.policy == "drop" for unit in history)
    reserved = units[labels.index("reserved")]
    assert reserved.policy == "pin"
    assert len(reserved.messages) == 2 * cfg.context.min_recent_turns
    reserved_text = "".join(message.get("content") or "" for message in reserved.messages)
    assert "hist18" in reserved_text and "ans19" in reserved_text

    chat = [
        message.get("content") or ""
        for unit in units
        if unit.label in ("history", "reserved")
        for message in unit.messages
    ]
    assert all("hist04" not in text for text in chat), "a covered record is not history"
    assert all("CURRENTTURN" not in text for text in chat), "the current user record is not history"


async def test_prepare_does_not_schedule_below_the_trigger(cfg, mcp_server):
    provider = MockProvider([Script(["ok"])])
    async with agent_stack(cfg, mcp_server, provider=provider) as stack:
        units = [Unit("system", ({"role": "system", "content": "short"},), "pin")]
        messages, estimate = stack.agent._prepare(units, None, "below")
    assert estimate == estimate_messages(messages)
    assert stack.compressor._tasks == {}, "no compression below 80% of the limit"


async def test_prepare_hands_the_compressor_only_the_fixed_overhead(cfg, mcp_server):
    small = _ctx_cfg(cfg, budget=400, reserve=0, min_recent=2)
    provider = MockProvider([Script(["ok"])])
    body = "s" * 200
    units = [
        Unit("system", ({"role": "system", "content": body},), "pin"),
        Unit("retrieval", ({"role": "system", "content": body},), "drop"),
        Unit("summary", ({"role": "system", "content": body},), "pin"),
        Unit("history", ({"role": "user", "content": body},), "drop"),
        Unit("history", ({"role": "user", "content": body},), "drop"),
        Unit("history", ({"role": "user", "content": body},), "drop"),
        Unit("reserved", ({"role": "assistant", "content": body},), "pin"),
        Unit("user", ({"role": "user", "content": "now"},), "pin"),
    ]
    async with agent_stack(small, mcp_server, provider=provider) as stack:
        messages, estimate = stack.agent._prepare(units, [], "fixed", user_seq=7)
        fixed = stack.compressor._fixed["fixed"]
        assert stack.compressor._exclude["fixed"] == 7
        stack.compressor.preempt("fixed")
        await asyncio.gather(*stack.compressor._tasks.values(), return_exceptions=True)

    assert 320 <= estimate < 400, "the prompt triggers compression but still fits"
    expected = estimate_messages(
        [
            message
            for unit in units
            if unit.label not in ("summary", "reserved", "history")
            for message in unit.messages
        ]
    )
    assert fixed == expected, "the summary and reserved history are not counted twice"


async def test_prepare_fits_an_over_budget_prompt(cfg, mcp_server):
    tight = _ctx_cfg(cfg, budget=120, reserve=0, min_recent=2)
    provider = MockProvider([Script(["ok"])])
    units = [
        Unit("system", ({"role": "system", "content": "s" * 100},), "pin"),
        Unit("retrieval", ({"role": "system", "content": "r" * 400},), "drop"),
        Unit("user", ({"role": "user", "content": "hi"},), "pin"),
    ]
    async with agent_stack(tight, mcp_server, provider=provider) as stack:
        messages, estimate = stack.agent._prepare(units, [], "fit", user_seq=0)
        stack.compressor.preempt("fit")
        await asyncio.gather(*stack.compressor._tasks.values(), return_exceptions=True)

    assert estimate <= 120
    assert not any(message.get("content") == "r" * 400 for message in messages)


async def test_prepare_logs_when_the_pinned_prompt_cannot_fit(cfg, mcp_server, caplog):
    caplog.set_level(logging.INFO)
    tight = _ctx_cfg(cfg, budget=50, reserve=0, min_recent=2)
    provider = MockProvider([Script(["ok"])])
    units = [
        Unit("system", ({"role": "system", "content": "s" * 400},), "pin"),
        Unit("user", ({"role": "user", "content": "hi"},), "pin"),
    ]
    async with agent_stack(tight, mcp_server, provider=provider) as stack:
        messages, estimate = stack.agent._prepare(units, [], "cannot-fit", user_seq=0)
        stack.compressor.preempt("cannot-fit")
        await asyncio.gather(*stack.compressor._tasks.values(), return_exceptions=True)

    assert estimate > 50
    assert "ERR-AGT-005" in caplog.text


# ------------------------------------------------- T-CTX-18 calibration outcomes


def _calibrator(cfg) -> OllamaProvider:
    return OllamaProvider(cfg.llm, client=object())


@pytest.mark.parametrize(
    "prompt_tokens,expected",
    [(0, 100), (100, None), (100, 0)],
)
def test_update_calibration_skips_without_evidence(cfg, prompt_tokens, expected):
    provider = _calibrator(cfg)
    provider._update_calibration(prompt_tokens, expected)
    assert provider.calibration_ratio == 1.0


def test_update_calibration_rejects_a_truncated_count(cfg, caplog):
    caplog.set_level(logging.INFO)
    provider = _calibrator(cfg)
    provider._update_calibration(50, 100)  # 50% of the estimate
    assert provider.calibration_ratio == 1.0
    assert "ERR-LLM-005" in caplog.text


def test_update_calibration_moves_by_ewma(cfg):
    provider = _calibrator(cfg)
    provider._update_calibration(120, 100)  # measured 1.2
    assert provider.calibration_ratio == pytest.approx(1.0 + 0.3 * 0.2)


@pytest.mark.parametrize(
    "start,prompt_tokens,expected,clamped",
    # The low clamp can only bind from an already-low state: a measured ratio
    # below 0.7 is rejected as truncation before it reaches the EWMA.
    [(1.49, 200, 100, 1.5), (0.69, 70, 100, 0.7)],
)
def test_update_calibration_clamps_to_the_safe_range(cfg, start, prompt_tokens, expected, clamped):
    provider = _calibrator(cfg)
    provider._calibration_ratio = start
    provider._update_calibration(prompt_tokens, expected)
    assert provider.calibration_ratio == pytest.approx(clamped)
