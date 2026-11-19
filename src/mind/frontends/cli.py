"""Text frontend. Dumb by design: renders events, sends input."""

from __future__ import annotations

import asyncio
import json
import sys
from typing import Any

from ..core.config import Config

PROTOCOL = 1
EXIT_OK = 0
EXIT_USAGE = 2
EXIT_NO_DAEMON = 3
EXIT_CONFIG = 4
EXIT_PROTOCOL = 5

HELP = """commands:
  /exit      leave
  /new       start a new session
  /jobs      show jobs seen in this session
  /help      this text
Anything else is sent to the assistant."""


class Renderer:
    def __init__(self, *, json_mode: bool) -> None:
        self.json_mode = json_mode
        self.jobs: dict[str, dict[str, Any]] = {}
        self.pending_permission: str | None = None
        self.active_turn: str | None = None
        self.streaming = False
        self.session_id: str | None = None

    def render(self, event: dict[str, Any]) -> None:
        if self.json_mode:
            print(json.dumps(event, ensure_ascii=False), flush=True)
            return
        kind = event.get("type")
        if kind == "hello.ok":
            self.session_id = event.get("session_id")
            print(
                f"session {self.session_id} · {event.get('tool_count', 0)} tools · "
                f"{len(event.get('servers', []))} servers",
                file=sys.stderr,
            )
        elif kind == "assistant.delta":
            print(event.get("text", ""), end="", flush=True)
            self.streaming = True
        elif kind == "assistant.end":
            self._finish_stream()
        elif kind == "narration":
            self._finish_stream()
            print(f"mind › {event.get('text', '')}")
        elif kind == "tool.call":
            self._finish_stream()
            print(f"  · {event.get('server')}.{event.get('tool')}", file=sys.stderr)
        elif kind == "tool.result" and not event.get("ok", True):
            print(f"    ! {event.get('error') or 'failed'}", file=sys.stderr)
        elif kind == "permission.request":
            self.pending_permission = event.get("request_id")
            print(
                f"allow {event.get('tool')} on {event.get('server')} with {json.dumps(event.get('args', {}), ensure_ascii=False)}? [y/N]",
                end=" ",
                flush=True,
            )
        elif kind == "job.update":
            self.jobs[event.get("job_id", "")] = event
        elif kind == "job.report":
            self._finish_stream()
            print(f"mind › {event.get('text', '')}")
        elif kind == "notice":
            print(f"[{event.get('level', 'info')}] {event.get('text', '')}", file=sys.stderr)
        elif kind == "error":
            print(f"error {event.get('code')}: {event.get('message')}", file=sys.stderr)
        elif kind == "turn.start":
            self.active_turn = event.get("turn_id")
        elif kind == "turn.end":
            self._finish_stream()
            reason = event.get("reason")
            if reason not in (None, "complete", "suspended"):
                print(f"  [{reason}]", file=sys.stderr)
            if reason != "suspended":
                self.active_turn = None

    def _finish_stream(self) -> None:
        if self.streaming:
            print()
            self.streaming = False


async def run(cfg: Config, *, json_mode: bool = False, session_id: str | None = None, new: bool = False) -> int:
    try:
        reader, writer = await asyncio.open_unix_connection(str(cfg.socket_path))
    except (FileNotFoundError, ConnectionRefusedError, OSError):
        print("daemon is not running. start it in another terminal:\n  uv run mind daemon", file=sys.stderr)
        log = cfg.data_dir / "logs" / "mind.log"
        if log.exists():
            tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-20:]
            if tail:
                print("\n".join(tail), file=sys.stderr)
        return EXIT_NO_DAEMON

    writer.write(
        (
            json.dumps(
                {
                    "type": "hello",
                    "protocol": PROTOCOL,
                    "client": "cli",
                    "frontend": "cli",
                    "session_id": None if new else session_id,
                    "mode": "interactive",
                }
            )
            + "\n"
        ).encode()
    )
    await writer.drain()

    hello = json.loads(await reader.readline())
    if hello.get("type") != "hello.ok":
        print(f"handshake failed: {hello}", file=sys.stderr)
        writer.close()
        return EXIT_PROTOCOL

    renderer = Renderer(json_mode=json_mode)
    renderer.render(hello)
    if not json_mode:
        print("type /help for commands", file=sys.stderr)

    async def pump() -> None:
        while True:
            line = await reader.readline()
            if not line:
                return
            try:
                renderer.render(json.loads(line))
            except json.JSONDecodeError:
                continue

    pump_task = asyncio.create_task(pump())
    try:
        while True:
            prompt = "you › " if not renderer.pending_permission else "answer › "
            line = await asyncio.to_thread(sys.stdin.readline)
            if not line:
                break
            text = line.strip()
            if not text and not renderer.pending_permission:
                continue
            if renderer.pending_permission:
                await _send(writer, {"type": "permission.answer", "id": "cli", "request_id": renderer.pending_permission, "decision": "allow" if text.lower().startswith("y") else "deny"})
                renderer.pending_permission = None
                continue
            if text in ("/exit", "/quit"):
                break
            if text == "/help":
                print(HELP)
                continue
            if text == "/new":
                await _send(writer, {"type": "session.new", "id": "cli"})
                continue
            if text == "/jobs":
                for job in renderer.jobs.values():
                    print(f"  {job.get('job_id')} · {job.get('title')} · {job.get('state')}")
                continue
            await _send(writer, {"type": "input.text", "id": "cli", "text": text, "source": "cli"})
    except KeyboardInterrupt:
        if renderer.active_turn:
            await _send(writer, {"type": "turn.cancel", "id": "cli", "turn_id": renderer.active_turn})
        return EXIT_OK
    finally:
        await asyncio.sleep(0.2)
        pump_task.cancel()
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
    return EXIT_OK


async def _send(writer: asyncio.StreamWriter, payload: dict[str, Any]) -> None:
    writer.write((json.dumps(payload, ensure_ascii=False) + "\n").encode())
    await writer.drain()
