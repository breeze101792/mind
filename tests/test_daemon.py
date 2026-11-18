from __future__ import annotations

import asyncio

from mind.core.bus import EventBus, make_event
from mind.daemon.server import Connection, _pump


class FakeWriter:
    def __init__(self) -> None:
        self.chunks: list[bytes] = []

    def write(self, data: bytes) -> None:
        self.chunks.append(data)

    def close(self) -> None:
        pass

    async def wait_closed(self) -> None:
        pass

    def lines(self) -> list[str]:
        return [chunk.decode() for chunk in self.chunks]


async def test_pump_survives_session_switch():
    bus = EventBus()
    first = bus.subscribe("s1")
    connection = Connection("c1", "s1", FakeWriter())  # type: ignore[arg-type]
    connection.subscription = first
    pump = asyncio.create_task(_pump(connection))

    bus.publish(make_event("assistant.delta", session_id="s1", text="a"))
    await asyncio.sleep(0.05)

    second = bus.subscribe("s2")
    connection.subscription = second
    connection.session_id = "s2"
    bus.unsubscribe(first)

    bus.publish(make_event("assistant.delta", session_id="s2", text="b"))
    await asyncio.sleep(0.05)
    pump.cancel()

    written = "".join(connection.writer.lines())  # type: ignore[attr-defined]
    assert '"text": "a"' in written
    assert '"text": "b"' in written
