from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

from mind.core.config import ReportConfig
from mind.core.jobs import SUMMARY_TRUNCATION_MARK, Budget, Job, RunContext, ToolRunner
from mind.core.llm.base import ToolCall
from mind.core.tools.gateway import ToolOutcome

SMALL_MAX_CHARS = 20
SHORT_CONTENT = "short"
LONG_CONTENT = "abcdefghijklmnopqrstuvwxyz"


class _FakeGateway:
    def __init__(self, outcomes: list[ToolOutcome]) -> None:
        self._outcomes = list(outcomes)

    async def call(self, **kwargs: Any) -> ToolOutcome:
        return self._outcomes.pop(0)


class _FakeMemory:
    async def append_turn(self, session_id: str, entry: dict[str, Any]) -> None:
        return None


def _outcome(call_id: str, content: str, structured: dict[str, Any] | None = None) -> ToolOutcome:
    return ToolOutcome(call_id, True, content, structured=structured)


def _context(cfg, outcomes: list[ToolOutcome]) -> RunContext:
    job = Job(
        job_id="job-1",
        session_id="s",
        turn_id="t",
        title="title",
        state="running",
        budget=Budget(),
        created_at="now",
    )
    return RunContext(
        gateway=_FakeGateway(outcomes),
        memory=_FakeMemory(),
        cancel=asyncio.Event(),
        origin_session="s",
        frontend="cli",
        turn_id="t",
        job=job,
        progress=lambda: None,
        cfg=cfg,
    )


async def _run(cfg, outcomes: list[ToolOutcome]):
    ctx = _context(cfg, outcomes)
    calls = [ToolCall(outcome.call_id, "t.echo", {}) for outcome in outcomes]
    return await ToolRunner(calls, "title").run(ctx.job, ctx)


async def test_summary_prefers_the_structured_summary(cfg):
    result = await _run(cfg, [_outcome("c1", LONG_CONTENT, {"summary": "structured answer"})])
    assert result.summary == "structured answer"


async def test_summary_falls_back_to_content_without_structured(cfg):
    result = await _run(cfg, [_outcome("c1", SHORT_CONTENT)])
    assert result.summary == SHORT_CONTENT


async def test_summary_falls_back_to_content_without_a_structured_summary(cfg):
    result = await _run(cfg, [_outcome("c1", SHORT_CONTENT, {"items": []})])
    assert result.summary == SHORT_CONTENT


async def test_summary_is_truncated_at_reports_max_chars(cfg):
    small = replace(cfg, reports=ReportConfig(max_chars=SMALL_MAX_CHARS))
    result = await _run(small, [_outcome("c1", LONG_CONTENT)])
    kept = SMALL_MAX_CHARS - len(SUMMARY_TRUNCATION_MARK)
    assert result.summary == LONG_CONTENT[:kept] + SUMMARY_TRUNCATION_MARK
    assert len(result.summary) == SMALL_MAX_CHARS


async def test_summary_under_the_limit_is_not_truncated(cfg):
    small = replace(cfg, reports=ReportConfig(max_chars=SMALL_MAX_CHARS))
    result = await _run(small, [_outcome("c1", SHORT_CONTENT)])
    assert result.summary == SHORT_CONTENT


async def test_payload_keeps_structured_per_result(cfg):
    structured = {"summary": "answer", "sources": ["cwa"]}
    result = await _run(
        cfg,
        [_outcome("c1", SHORT_CONTENT, structured), _outcome("c2", "plain")],
    )
    assert result.payload[0]["structured"] == structured
    assert result.payload[1]["structured"] is None
    assert result.payload[0]["content"] == SHORT_CONTENT
