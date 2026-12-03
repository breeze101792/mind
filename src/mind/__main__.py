"""Command-line entry point."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from .core import config as config_module
from .daemon import main as daemon_main
from .frontends import cli

EXIT_OK = 0
EXIT_CONFIG = 4
EXIT_NO_DAEMON = 3


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mind",
        description="Local personal assistant. Text CLI; the daemon owns all behaviour.",
        epilog=(
            "examples:\n"
            "  mind daemon                 run the daemon in the foreground (terminal A)\n"
            "  mind daemon --restart       stop it, then run it again\n"
            "  mind daemon --stop          ask it to shut down\n"
            "  mind                        talk to it (terminal B)\n"
            "  mind status                 config, data dir, socket, model, servers\n"
            "  mind --json                 same, but print raw events for scripts\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--config", type=Path, default=None, help="config file (default: ./mind.toml)")
    parser.add_argument("--json", action="store_true", help="emit raw events as JSON lines instead of plain text")
    parser.add_argument("--session", dest="session_id", default=None, help="resume this session id")
    parser.add_argument("--new", action="store_true", help="start a new session")
    sub = parser.add_subparsers(dest="command")
    daemon = sub.add_parser("daemon", help="run, stop, or restart the daemon")
    action = daemon.add_mutually_exclusive_group()
    action.add_argument(
        "--start",
        dest="action",
        action="store_const",
        const="start",
        help="run it in the foreground (default)",
    )
    action.add_argument(
        "--stop", dest="action", action="store_const", const="stop", help="ask the running daemon to shut down"
    )
    action.add_argument(
        "--restart",
        dest="action",
        action="store_const",
        const="restart",
        help="stop the running daemon, then run it again",
    )
    daemon.set_defaults(action="start")
    sub.add_parser("status", help="show daemon and configuration status")
    sub.add_parser("sessions", help="list recorded sessions")
    sub.add_parser("tools", help="list configured MCP tool servers")
    sub.add_parser("version", help="print the version")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cfg = config_module.load(args.config)
    except config_module.ConfigError as exc:
        print(f"{exc.code} {exc.field}: {exc.reason}", file=sys.stderr)
        return EXIT_CONFIG

    if args.command == "version":
        print("mind 0.1.0")
        return EXIT_OK
    if args.command == "daemon":
        if args.action in ("stop", "restart"):
            print(daemon_main.stop(cfg), flush=True)
        if args.action == "stop":
            return EXIT_OK
        try:
            asyncio.run(daemon_main.run(cfg))
        except KeyboardInterrupt:
            pass
        return EXIT_OK
    if args.command == "status":
        return _status(cfg)
    if args.command == "sessions":
        return _sessions(cfg)
    if args.command == "tools":
        return _tools(cfg)
    return asyncio.run(cli.run(cfg, json_mode=args.json, session_id=args.session_id, new=args.new))


def _status(cfg: config_module.Config) -> int:
    print(f"config      {cfg.path}")
    print(f"data        {cfg.data_dir}")
    pid, identity = daemon_main.pid_status(cfg)
    if pid is None:
        print("pid         (not running)")
    elif identity is True:
        print(f"pid         {pid}")
    elif identity is None:
        print(f"pid         {pid} (cannot verify)")
    else:
        print(f"pid         {pid} (not mind)")
    print(f"socket      {cfg.socket_path} ({'present' if cfg.socket_path.exists() else 'absent'})")
    print(f"model       {cfg.llm.provider}/{cfg.llm.model}")
    print(f"servers     {', '.join(server.name for server in cfg.servers) or '(none)'}")
    active = len(list((cfg.data_dir / "sessions").glob("*.jsonl"))) if (cfg.data_dir / "sessions").exists() else 0
    print(f"sessions    {active}")
    return EXIT_OK


def _sessions(cfg: config_module.Config) -> int:
    directory = cfg.data_dir / "sessions"
    if not directory.exists():
        return EXIT_OK
    for path in sorted(directory.glob("*.jsonl"))[-20:]:
        first = ""
        count = 0
        try:
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                record = json.loads(line)
                count += 1
                if not first and record.get("role") == "user":
                    first = str(record.get("text", ""))[:60]
        except Exception:
            continue
        print(f"{path.stem}  {count:4d}  {first}")
    return EXIT_OK


def _tools(cfg: config_module.Config) -> int:
    for server in cfg.servers:
        target = server.command if server.transport == "stdio" else server.url
        print(f"{server.name:12s} {server.transport:6s} {target}")
        for command in server.allowed_commands:
            decision = cfg.decision_for(server.name, command, {})
            print(f"  {command:16s} {decision.action}")
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
