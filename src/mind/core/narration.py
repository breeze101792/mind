"""Narration policy and the single speech queue."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from .bus import EventBus, make_event, now_iso
from .config import Config
from .memory.store import new_id

PRIORITY = {"progress": 5, "ack": 10, "report": 20, "permission": 30}
DEDUPE_WINDOW = 5
DEDUPE_RATIO = 0.9


@dataclass
class Utterance:
    id: str
    text: str
    session_id: str
    turn_id: str | None
    job_id: str | None
    kind: str
    priority: int
    speakable: bool = True


def _load_phrases() -> dict[str, dict[str, str]]:
    import tomllib

    path = Path(__file__).resolve().parent.parent / "data" / "phrases.toml"
    with path.open("rb") as handle:
        return tomllib.load(handle)


class Narration:
    """Decides cadence (thin), owns the queue (dumb), keeps the spoken log."""

    def __init__(self, cfg: Config, bus: EventBus) -> None:
        self._cfg = cfg
        self._bus = bus
        self._phrases = _load_phrases()
        self._queue: list[Utterance] = []
        self._spoken: dict[str, list[str]] = {}
        self._closed_turns: set[str] = set()
        self._closed_jobs: set[str] = set()
        self._last_progress: dict[str, float] = {}
        self._job_started: dict[str, float] = {}
        self._recent: list[str] = []
        self._acked: set[tuple[str, str]] = set()
        self._lock = asyncio.Lock()
        self._wakeup = asyncio.Event()
        self._stop = asyncio.Event()
        self._quiet = _quiet_hours(cfg.narration.quiet_hours)

    def phrases(self, group: str, key: str | None = None) -> str:
        table = self._phrases.get(group, {})
        if key is not None:
            return table.get(key, "")
        return table.get("default", "")

    def note_job_started(self, job_id: str) -> None:
        self._job_started.setdefault(job_id, time.monotonic())

    def acknowledge(
        self, *, turn_id: str, job_id: str, template_key: str, session_id: str
    ) -> None:
        key = (turn_id, job_id)
        if key in self._acked:
            return
        text = self.phrases("ack", template_key) or self.phrases("ack", "search")
        self._acked.add(key)
        self._enqueue(
            Utterance(f"utt-{new_id()}", text, session_id, turn_id, job_id, "ack", PRIORITY["ack"])
        )

    def progress(self, *, job_id: str, elapsed_ms: int, session_id: str) -> None:
        if job_id in self._closed_jobs:
            return
        now = time.monotonic()
        if elapsed_ms < self._cfg.narration.progress_threshold_ms:
            return
        last = self._last_progress.get(job_id)
        if last is not None and (now - last) * 1000 < self._cfg.narration.progress_interval_ms:
            return
        self._last_progress[job_id] = now
        self._enqueue(
            Utterance(
                f"utt-{new_id()}",
                self.phrases("progress"),
                session_id,
                None,
                job_id,
                "progress",
                PRIORITY["progress"],
            )
        )

    async def close_turn(self, turn_id: str) -> str:
        async with self._lock:
            pending = [u for u in self._queue if u.turn_id == turn_id]
            self._queue = [u for u in self._queue if u.turn_id != turn_id]
            self._closed_turns.add(turn_id)
            for utter in pending:
                self._emit(utter)
        return "".join(self._spoken.get(turn_id, []))

    async def close_job(self, job_id: str) -> None:
        self._closed_jobs.add(job_id)
        self._queue = [u for u in self._queue if u.job_id != job_id]

    def spoken_for(self, turn_id: str) -> str:
        return "".join(self._spoken.get(turn_id, []))

    def deliver_later(self, *, job_ids: list[str], text: str, session_id: str) -> str:
        outbox = self._cfg.data_dir / "outbox"
        outbox.mkdir(parents=True, exist_ok=True)
        item_id = new_id()
        payload = {
            "schema_version": 1,
            "id": item_id,
            "job_ids": job_ids,
            "session_id": session_id,
            "text": text,
            "state": "pending",
            "created_at": now_iso(),
        }
        (outbox / f"{item_id}.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return item_id

    def pending_report(self) -> list[dict[str, Any]]:
        outbox = self._cfg.data_dir / "outbox"
        if not outbox.exists():
            return []
        items = []
        for path in sorted(outbox.glob("*.json")):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if payload.get("reported"):
                continue
            items.append(payload)
        return items

    def mark_reported(self, ids: list[str]) -> None:
        outbox = self._cfg.data_dir / "outbox"
        for item_id in ids:
            path = outbox / f"{item_id}.json"
            if not path.exists():
                continue
            payload = json.loads(path.read_text(encoding="utf-8"))
            payload["reported"] = True
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def _enqueue(self, utter: Utterance) -> None:
        if utter.turn_id is not None and utter.turn_id in self._closed_turns:
            return
        self._queue.append(utter)
        self._queue.sort(key=lambda u: -u.priority)
        self._wakeup.set()

    def _emit(self, utter: Utterance) -> None:
        # Only the progress line repeats by design. Acks belong to one
        # (turn, job) and must be spoken even when the same words were used
        # for an earlier turn; dropping one leaves the turn silent.
        if utter.kind == "progress" and _too_similar(utter.text, self._recent):
            return
        self._recent.append(_normalise(utter.text))
        self._recent = self._recent[-DEDUPE_WINDOW:]
        if utter.turn_id is not None:
            self._spoken.setdefault(utter.turn_id, []).append(utter.text)
        self._bus.publish(
            make_event(
                "narration",
                session_id=utter.session_id,
                job_id=utter.job_id,
                turn_id=utter.turn_id,
                kind=utter.kind,
                text=utter.text,
                speakable=utter.speakable and not self._quiet,
            )
        )

    async def run(self) -> None:
        while not self._stop.is_set():
            await self._wakeup.wait()
            self._wakeup.clear()
            while self._queue:
                utter = self._queue.pop(0)
                self._emit(utter)

    def stop(self) -> None:
        self._stop.set()
        self._wakeup.set()

    async def drain(self) -> None:
        while self._queue:
            self._emit(self._queue.pop(0))


def _normalise(text: str) -> str:
    return "".join(text.split()).rstrip("。！？.!?")


def _too_similar(text: str, recent: list[str]) -> bool:
    candidate = _normalise(text)
    for previous in recent:
        if not previous or not candidate:
            continue
        if candidate == previous:
            return True
        overlap = len(set(candidate) & set(previous)) / max(len(set(candidate) | set(previous)), 1)
        if overlap >= DEDUPE_RATIO:
            return True
    return False


def _quiet_hours(windows: tuple[str, ...]) -> bool:
    if not windows:
        return False
    current = time.strftime("%H:%M")
    for window in windows:
        try:
            start, end = window.split("-", 1)
        except ValueError:
            continue
        if start <= current < end or (start > end and (current >= start or current < end)):
            return True
    return False


OnUtterance = Callable[[Utterance], Awaitable[None]]
