"""`-h` must be useful: every command listed, every flag explained, examples given."""

from __future__ import annotations

from mind.__main__ import build_parser as build_mind_parser
from mind.audio.app import build_parser as build_audio_parser


def test_mind_help_lists_commands_and_examples():
    text = build_mind_parser().format_help()
    for command in ("daemon", "status", "sessions", "tools", "version"):
        assert command in text
    assert "examples:" in text
    assert "run the daemon in the foreground" in text


def test_audio_help_lists_commands_and_examples():
    text = build_audio_parser().format_help()
    for command in ("say", "transcribe", "listen", "calibrate", "compare", "session"):
        assert command in text
    assert "examples:" in text
    assert "--headphones" in text


def test_every_session_flag_has_help():
    parser = build_audio_parser()
    sub = [action for action in parser._subparsers._group_actions[0].choices.items()]
    session = dict(sub)["session"]
    for action in session._actions:
        if action.dest in ("help",):
            continue
        assert action.help, f"{action.dest} has no help text"
