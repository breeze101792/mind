from __future__ import annotations

import asyncio

import pytest

from mind.core.bus import EventBus, SubscriptionClosed, make_event


async def test_order_preserved():
    bus = EventBus()
    sub = bus.subscribe("s")
    for index in range(100):
        bus.publish(make_event("assistant.delta", session_id="s", text=str(index)))
    seen = [int((await sub.next_event()).payload["text"]) for _ in range(100)]
    assert seen == list(range(100))


async def test_overflow_drops_deltas_not_terminal_events():
    bus = EventBus(queue_size=3)
    sub = bus.subscribe("s")
    bus.publish(make_event("assistant.delta", session_id="s", text="1"))
    bus.publish(make_event("assistant.delta", session_id="s", text="2"))
    bus.publish(make_event("assistant.delta", session_id="s", text="3"))
    bus.publish(make_event("turn.end", session_id="s", reason="complete"))
    types = []
    for _ in range(3):
        types.append((await sub.next_event()).type)
    assert "turn.end" in types


async def test_targeted_events_do_not_leak():
    bus = EventBus()
    mine = bus.subscribe("a")
    other = bus.subscribe("b")
    bus.publish(make_event("permission.request", session_id="a", request_id="r"))
    assert (await mine.next_event()).type == "permission.request"
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(other.next_event(), timeout=0.05)


async def test_slow_subscriber_is_closed():
    bus = EventBus(queue_size=1)
    sub = bus.subscribe("s")
    bus.publish(make_event("permission.request", session_id="s"))
    bus.publish(make_event("permission.request", session_id="s"))
    await sub.next_event()
    with pytest.raises(SubscriptionClosed):
        await sub.next_event()
    assert bus.subscriber_count == 0
