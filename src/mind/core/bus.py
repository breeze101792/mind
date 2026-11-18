"""In-process typed event bus."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

DROPPABLE_TYPES = frozenset({"assistant.delta"})
DEFAULT_QUEUE_SIZE = 256


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")


@dataclass(frozen=True)
class Event:
    type: str
    at: str
    payload: dict[str, Any] = field(default_factory=dict)
    session_id: str | None = None


def make_event(event_type: str, *, session_id: str | None = None, **payload: Any) -> Event:
    return Event(type=event_type, at=now_iso(), payload=payload, session_id=session_id)


class SubscriptionClosed(Exception):
    """The subscriber fell too far behind and was dropped."""


class Subscription:
    """Bounded queue for one frontend connection."""

    def __init__(self, session_id: str, maxsize: int = DEFAULT_QUEUE_SIZE) -> None:
        self.session_id = session_id
        self._items: deque[Event] = deque()
        self._maxsize = maxsize
        self._wakeup = asyncio.Event()
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def offer(self, event: Event) -> bool:
        if self._closed:
            return False
        if len(self._items) >= self._maxsize:
            for index, item in enumerate(self._items):
                if item.type in DROPPABLE_TYPES:
                    del self._items[index]
                    break
            else:
                self.close()
                return False
        self._items.append(event)
        self._wakeup.set()
        return True

    async def next_event(self) -> Event:
        while not self._items:
            if self._closed:
                raise SubscriptionClosed()
            self._wakeup.clear()
            await self._wakeup.wait()
        return self._items.popleft()

    def close(self) -> None:
        self._closed = True
        self._wakeup.set()


class EventBus:
    """Fan-out only. Addressing is `session_id`; filtering happens in the daemon."""

    def __init__(self, queue_size: int = DEFAULT_QUEUE_SIZE) -> None:
        self._queue_size = queue_size
        self._subscribers: list[Subscription] = []

    def subscribe(self, session_id: str) -> Subscription:
        subscription = Subscription(session_id, self._queue_size)
        self._subscribers.append(subscription)
        return subscription

    def unsubscribe(self, subscription: Subscription) -> None:
        subscription.close()
        if subscription in self._subscribers:
            self._subscribers.remove(subscription)

    def publish(self, event: Event) -> None:
        for subscription in list(self._subscribers):
            if event.session_id is not None and event.session_id != subscription.session_id:
                continue
            if not subscription.offer(event):
                if subscription in self._subscribers:
                    self._subscribers.remove(subscription)

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)
