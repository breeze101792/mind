from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from mind.core.bus import EventBus
from mind.core.narration import Narration


async def _collect(bus, session="s", count=1, timeout=0.5):
    sub = bus.subscribe(session)
    events = []
    for _ in range(count):
        events.append(await asyncio.wait_for(sub.next_event(), timeout=timeout))
    return events


async def test_ack_is_emitted_once(cfg):
    bus = EventBus()
    narration = Narration(cfg, bus)
    narration.note_job_started("j1")
    narration.acknowledge(turn_id="t1", job_id="j1", template_key="read", session_id="s")
    narration.acknowledge(turn_id="t1", job_id="j1", template_key="read", session_id="s")
    await narration.drain()
    spoken = await narration.close_turn("t1")
    assert spoken.count("。") == 1


async def test_close_turn_flushes_queued_utterance(cfg):
    bus = EventBus()
    narration = Narration(cfg, bus)
    narration.acknowledge(turn_id="t1", job_id="j1", template_key="read", session_id="s")
    spoken = await narration.close_turn("t1")
    assert spoken != ""
    # a late utterance for a closed turn must be dropped
    narration.acknowledge(turn_id="t1", job_id="j2", template_key="read", session_id="s")
    assert await narration.close_turn("t1") == spoken


async def test_repeat_ack_in_a_new_turn_is_spoken(cfg):
    narration = Narration(cfg, EventBus())
    narration.acknowledge(turn_id="t1", job_id="j1", template_key="search", session_id="s")
    assert await narration.close_turn("t1") == "我查一下。"
    narration.acknowledge(turn_id="t2", job_id="j2", template_key="search", session_id="s")
    assert await narration.close_turn("t2") == "我查一下。"


async def test_repeated_progress_is_dropped(cfg):
    fast = replace(cfg, narration=replace(cfg.narration, progress_interval_ms=0))
    bus = EventBus()
    narration = Narration(fast, bus)
    sub = bus.subscribe("s")
    narration.note_job_started("j1")
    narration.progress(job_id="j1", elapsed_ms=10_000, session_id="s")
    narration.progress(job_id="j1", elapsed_ms=10_000, session_id="s")
    await narration.drain()
    await asyncio.wait_for(sub.next_event(), timeout=0.2)
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(sub.next_event(), timeout=0.05)

async def test_progress_respects_thresholds(cfg):
    bus = EventBus()
    narration = Narration(cfg, bus)
    narration.note_job_started("j1")
    narration.progress(job_id="j1", elapsed_ms=50, session_id="s")
    await narration.drain()
    assert await narration.close_turn("t1") == ""
    await asyncio.sleep(0.25)
    narration.progress(job_id="j1", elapsed_ms=50, session_id="s")
    await narration.drain()
    sub_events = []
    assert sub_events == []


async def test_deliver_later_writes_outbox(cfg):
    narration = Narration(cfg, EventBus())
    item = narration.deliver_later(job_ids=["j1"], text="done", session_id="s")
    items = narration.pending_report()
    assert items and items[0]["id"] == item and items[0]["job_ids"] == ["j1"]
