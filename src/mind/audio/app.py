"""Voice frontend: microphone in, speech out, daemon in between."""

from __future__ import annotations

import argparse
import json
import logging
import os
import queue
import socket
import subprocess
import sys
import threading
import time
import warnings
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from ..core import config as config_module
from .asr import ModelMissing
from .aec import DoorGate, EchoCanceller, EchoGate, ReferenceBuffer, apply_to_chunk
from .capture import open_capture
from .devices import wav_frames
from .display import terminal
from .pipeline import Utterance, VoicePipeline
from .player import Speaker, open_speaker, select_backend
from .sanitize import sanitize_with_truncation
from .split import sentence_end
from .trim import NO_PADDING, SilenceTrimmer
from .supervisor import ManagedEngine, Supervisor
from .tts_edge import CONVERT_RATE
from .vad import EnergyVad
from .wavfile import rms


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mind-audio",
        description="Voice frontend for the mind assistant: recogniser, synthesis, and the session loop.",
        epilog=(
            "examples:\n"
            "  mind-audio session                 talk through microphone and speakers\n"
            "  mind-audio session --headphones    interrupt me while I speak (no echo path)\n"
            "  mind-audio session --wav q.wav --out a   file in, file out, no microphone\n"
            "  mind-audio calibrate --yes          measure this room once\n"
            "  mind-audio compare --out /tmp/ab    same sentences with every engine\n"
            "  mind-audio say \"hello\" --out x.wav  synthesize only\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--config", type=Path, default=None, help="config file (default: ./mind.toml)")
    sub = parser.add_subparsers(dest="command", required=True)

    say = sub.add_parser("say", help="synthesize text to a wav file")
    say.add_argument("text", help="text to synthesize")
    say.add_argument("--out", type=Path, required=True, help="write the audio here")
    say.add_argument("--speed", type=float, default=1.0, help="speaking rate, 1.0 is normal")

    transcribe = sub.add_parser("transcribe", help="transcribe a wav with the configured ASR engine")
    transcribe.add_argument("wav", type=Path, help="audio file to recognise")

    listen = sub.add_parser("listen", help="VAD plus ASR over a wav file, one line per utterance")
    listen.add_argument("wav", type=Path, help="audio file to split into utterances")
    listen.add_argument("--realtime", action="store_true", help="pace playback like a live microphone")

    calibrate = sub.add_parser("calibrate", help="measure this room and write .mind/calibration.toml")
    calibrate.add_argument(
        "steps",
        nargs="*",
        metavar="STEP",
        help="1 noise, 2 echo, 3 buffer; numbers or names; default: all three",
    )
    calibrate.add_argument("--yes", action="store_true", help="required: plays audio through the speakers")
    calibrate.add_argument("--dry-run", action="store_true", help="measure and report without writing calibration.toml")

    compare = sub.add_parser("compare", help="synthesize the same sentences with each engine")
    compare.add_argument("--out", type=Path, default=Path("/tmp/opencode/tts-compare"), help="directory for the wav files")
    compare.add_argument("--engines", default="", help="comma separated engine names; default: every registered engine")

    sub.add_parser("devices", help="list the devices the configured audio backend can see (read-only)")

    session = sub.add_parser("session", help="talk to the daemon through the microphone and speakers")
    session.add_argument("--headphones", action="store_true", help="no echo path: allow interrupting while speaking")
    session.add_argument("--wav", type=Path, default=None, help="feed a wav instead of the microphone (testing)")
    session.add_argument("--out", type=Path, default=None, help="write spoken answers to DIR-N.wav instead of playing")
    session.add_argument("--debug", action="store_true", help="print timestamped timing to stderr")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if getattr(args, "debug", False):
        global DEBUG
        DEBUG = True
        # `tts_edge` runs in this process and reads the switch from the
        # environment; `MIND_AUDIO_DEBUG` is the documented equivalent.
        os.environ["MIND_AUDIO_DEBUG"] = "1"
    _quiet_teardown_noise()
    try:
        cfg = config_module.load(args.config)
    except config_module.ConfigError as exc:
        print(f"{exc.code} {exc.field}: {exc.reason}", file=sys.stderr)
        return 4
    if not cfg.audio.enabled and args.command not in ("say", "devices"):
        print("audio is disabled in mind.toml: set [audio] enabled = true", file=sys.stderr)
        return 4

    if args.command == "say":
        return _say(cfg, args)
    if args.command == "transcribe":
        return _transcribe(cfg, args.wav)
    if args.command == "listen":
        return _listen(cfg, args.wav, args.realtime)
    if args.command == "devices":
        return _devices(cfg)
    if args.command == "calibrate":
        return _calibrate(cfg, yes=args.yes, dry_run=args.dry_run, steps=args.steps)
    if args.command == "compare":
        return _compare(cfg, args.out, args.engines)
    return _session(cfg, args.wav, args.out, headphones=getattr(args, "headphones", False))


class _DropPendingTaskNoise(logging.Filter):
    """Drops asyncio's report of a task we deliberately abandoned."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not str(record.getMessage()).startswith("Task was destroyed but it is pending")


def _quiet_teardown_noise() -> None:
    """Keep the two teardown messages of our own stream out of a normal session.

    Closing an edge_tts stream leaves asyncio and aiohttp reporting a pending
    task and an unclosed session. They name a leak on our side rather than
    something the user can act on, so a normal run does not print them; under
    `--debug` they stay, because that is where a leak is worth seeing.
    """
    if DEBUG:
        return
    logging.getLogger("asyncio").addFilter(_DropPendingTaskNoise())
    warnings.filterwarnings("ignore", message="Unclosed client session.*")
    warnings.filterwarnings("ignore", message="Unclosed connector.*")


def _tts(cfg):
    from .engines import create_tts

    return create_tts(cfg)


def _asr(cfg):
    from .engines import create_asr

    return create_asr(cfg)


def _say(cfg, args) -> int:
    from .wavfile import duration_s, write_wav

    spoken = _tts(cfg).synthesize(
        args.text, language=_language_for(cfg.audio.voice_policy, args.text), speed=args.speed
    )
    write_wav(args.out, spoken.samples, spoken.sample_rate)
    print(
        f"wrote {args.out} · {duration_s(spoken.samples, spoken.sample_rate):.2f}s "
        f"@ {spoken.sample_rate} Hz · rms {rms(spoken.samples):.3f}"
    )
    return 0


def _transcribe(cfg, path: Path) -> int:
    from .wavfile import read_wav

    asr = _asr(cfg)
    frame = int(cfg.audio.sample_rate * cfg.audio.frame_ms / 1000)
    asr.start()
    # The recogniser drops the first and last words without silence around the clip.
    lead = [0.0] * int(cfg.audio.sample_rate * cfg.audio.pre_roll_ms / 1000)
    tail = [0.0] * int(cfg.audio.sample_rate * cfg.audio.tail_pad_ms / 1000)
    first = True
    for chunk in wav_frames(path, frame, realtime=False, rate=cfg.audio.sample_rate):
        asr.accept(lead + chunk if first else chunk)
        first = False
    asr.accept(tail)
    transcript = asr.finish()
    print(transcript.text)
    return 0 if transcript.text else 1


def _listen(cfg, path: Path, realtime: bool) -> int:
    vad = EnergyVad(
        sample_rate=cfg.audio.sample_rate,
        frame_ms=cfg.audio.frame_ms,
        threshold=cfg.audio.vad_threshold,
        end_silence_ms=cfg.audio.end_silence_ms,
        min_speech_ms=cfg.audio.min_speech_ms,
    )
    pipeline = VoicePipeline(
        vad=vad,
        asr=_asr(cfg),
        on_partial=terminal.stream,
        trigger="continuous",
        pre_roll_ms=cfg.audio.pre_roll_ms,
        tail_pad_ms=cfg.audio.tail_pad_ms,
        frame_ms=cfg.audio.frame_ms,
        end_silence_ms=cfg.audio.end_silence_ms,
        vad_threshold=cfg.audio.vad_threshold,
    )
    count = 0
    for chunk in wav_frames(path, vad.frame_samples, realtime=realtime, rate=cfg.audio.sample_rate):
        utter = pipeline.feed(chunk)
        if utter is not None and utter.text:
            count += 1
            _finish_or_line(utter.text)
    if pipeline.capturing:
        tail = pipeline.finish()
        if tail.text:
            count += 1
            _finish_or_line(tail.text)
    terminal.close()
    return 0 if count else 1


COMPARE_SENTENCES = (
    "I checked the build logs and two tests failed.",
    "Would you like me to look at the failure first?",
    "That is surprising, the same test passed an hour ago.",
    "Here is what changed: the parser, the fixture, and the schema.",
    "Give me a moment, I will read the log and tell you what broke.",
)


def _compare(cfg, out: Path, engine_list: str) -> int:
    """Write the same sentences with every engine, so a human can judge by ear."""
    from dataclasses import replace as _replace

    from .engines import TTS_FACTORIES, create_tts
    from .wavfile import write_wav

    names = [name.strip() for name in engine_list.split(",") if name.strip()] or sorted(TTS_FACTORIES)
    out.mkdir(parents=True, exist_ok=True)
    index = 0
    for name in names:
        if name not in TTS_FACTORIES:
            print(f"skip {name}: no such engine", file=sys.stderr)
            continue
        try:
            engine = create_tts(_replace(cfg, audio=_replace(cfg.audio, tts_engine=name)))
            engine.warmup()
        except Exception as exc:
            print(f"skip {name}: {exc}", file=sys.stderr)
            continue
        for number, sentence in enumerate(COMPARE_SENTENCES, start=1):
            started = time.monotonic()
            try:
                spoken = engine.synthesize(
                    sentence,
                    language=_language_for(cfg.audio.voice_policy, sentence),
                    speaker=cfg.audio.tts_speaker,
                    speed=cfg.audio.tts_speed,
                )
            except Exception as exc:
                print(f"{name} {number}: failed ({exc})", file=sys.stderr)
                continue
            elapsed = time.monotonic() - started
            path = out / f"{name}-{number}.wav"
            write_wav(path, spoken.samples, spoken.sample_rate)
            print(f"{name} {number}: {elapsed:.2f}s synth, {spoken.duration_s:.2f}s audio -> {path}")
            index += 1
    return 0 if index else 1


def _calibrate(cfg, *, yes: bool, dry_run: bool, steps: list[str]) -> int:
    from . import calibrate as cal

    try:
        selected = cal.resolve_steps(steps)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if not yes:
        print("This plays audio through the speakers. Re-run with --yes.", file=sys.stderr)
        return 2
    needs_capture = cal.STEP_NOISE in selected or cal.STEP_ECHO in selected
    failure = _probe_audio(cfg, speaker=True, capture=needs_capture)
    if failure is not None:
        print(f"{ERR_AUD_001} {failure}", file=sys.stderr)
        return 1

    ports = cal.open_ports(cfg)
    out_dir = cfg.data_dir / "calibration"
    values = cal.load_calibration(cal.calibration_path(cfg.data_dir))
    measured: set[str] = set()
    refreshed: set[str] = set()

    for step in selected:
        print(f"[{cal.STEPS.index(step) + 1}/{len(cal.STEPS)} {step}] {cal.STEP_TITLES[step]}")
        if step == cal.STEP_NOISE:
            result = cal.measure_noise(ports)
        elif step == cal.STEP_ECHO:
            result = cal.measure_echo(
                cal.build_stimulus(
                    _tts(cfg),
                    out_dir,
                    language=_language_for(cfg.audio.voice_policy, cal.STIMULUS_SENTENCE),
                ),
                ports,
            )
        else:
            result = cal.measure_buffer(ports)
        values.update(result)
        measured.update(result)
        _print_measurement(step, result)
        derived = cal.derive(values, fresh=frozenset(measured))
        values.update(derived)
        refreshed.update(derived)

    _print_derived(values, refreshed)
    if dry_run:
        print("dry run: nothing written")
        return 0
    print(f"wrote {cal.write_values(values, cfg.data_dir)}")
    return 0


def _devices(cfg) -> int:
    """List what the configured backend can see; read-only and never opens a device."""
    from .player import list_devices, select_backend

    backend = select_backend(cfg.audio.player)
    try:
        outputs, inputs = list_devices(cfg.audio.player)
    except Exception as exc:  # noqa: BLE001 - the message is the whole output
        print(f"{ERR_AUD_001} cannot list {backend} devices: {exc}", file=sys.stderr)
        return 1
    if not outputs and not inputs:
        print(f"no audio devices: the {backend} backend reported none", file=sys.stderr)
        return 1
    for device in (*outputs, *inputs):
        mark = " (default)" if device.default else ""
        print(f"{device.kind} {device.index}: {device.name}{mark}")
    return 0


def _print_measurement(step: str, values: dict[str, object]) -> None:
    from . import calibrate as cal

    if step == cal.STEP_NOISE:
        print(f"  noise floor  : {float(values['noise_floor_rms']):.5f}")
    elif step == cal.STEP_ECHO:
        print(f"  delay        : {int(values['delay_ms'])} ms")
        print(f"  speech level : {float(values['speech_level_rms']):.5f}  (my voice at your microphone)")
        print(
            f"  echo residual: {float(values['echo_residual_rms']):.5f}  "
            "(what my voice leaves after echo cancellation)"
        )
        print(f"  ERLE         : {float(values['echo_erle_db']):.2f} dB  (a real sentence, not a tone)")
        door = cal.barge_in_door(values)
        if door is not None:
            print(
                f"  barge-in door: {door:.5f}  (what is left of my voice after AEC, "
                f"x{cal.DOOR_RESIDUAL_MARGIN:g}; you must be louder than this at the microphone)"
            )
    else:
        print(f"  buffer       : {int(values['playback_buffer_ms']) / 1000:.2f} s")


def _print_derived(values: dict[str, object], refreshed: set[str]) -> None:
    print("[derived]")
    for key, label in (
        ("echo_path", "echo path"),
        ("vad_threshold", "vad threshold"),
        ("barge_in", "barge-in mode"),
        ("barge_in_door", "door threshold"),
    ):
        if key not in values:
            print(f"  {label:<14}: unknown; run steps 1 and 2")
            continue
        note = "updated" if key in refreshed else "kept from calibration.toml"
        print(f"  {label:<14}: {values[key]}  ({note})")


def _supervise(cfg) -> Supervisor:
    """Start an engine that runs as its own process, if the config asks for it."""
    supervisor = Supervisor()
    if cfg.audio.tts_engine == "gpt_sovits" and cfg.audio.gpt_sovits_autostart:
        if not cfg.audio.gpt_sovits_repo:
            raise SystemExit("gpt_sovits_autostart needs [audio] gpt_sovits_repo")
        port = urlparse(cfg.audio.gpt_sovits_url).port or 9880
        supervisor.manage(
            ManagedEngine(
                name="gpt_sovits",
                command=[
                    cfg.audio.gpt_sovits_python,
                    "api_v2.py",
                    "-a",
                    "127.0.0.1",
                    "-p",
                    str(port),
                    "-c",
                    cfg.audio.gpt_sovits_config or "GPT_SoVITS/configs/tts_infer.yaml",
                ],
                cwd=Path(cfg.audio.gpt_sovits_repo),
                health_url=cfg.audio.gpt_sovits_url,
                startup_timeout_s=300,
            )
        )
    if cfg.audio.tts_engine == "qwen3_tts" and cfg.audio.qwen3_tts_autostart:
        port = urlparse(cfg.audio.qwen3_tts_url).port or QWEN3_TTS_PORT_DEFAULT
        # `speech.cpp` keeps its models in its own cache folder unless told
        # otherwise; the project keeps them under .mind/ with everything else.
        env = (
            {"SPEECH_MODEL_DIR": cfg.audio.qwen3_tts_model_dir}
            if cfg.audio.qwen3_tts_model_dir
            else {}
        )
        supervisor.manage(
            ManagedEngine(
                name="qwen3_tts",
                command=[
                    cfg.audio.qwen3_tts_binary,
                    "serve",
                    cfg.audio.qwen3_tts_model,
                    "--device",
                    cfg.audio.qwen3_tts_device,
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                ],
                env=env,
                health_url=cfg.audio.qwen3_tts_url,
                startup_timeout_s=QWEN3_TTS_STARTUP_TIMEOUT_S,
            )
        )
    return supervisor


def headphones_mode(cfg):
    """Headphones mean the microphone cannot hear the speaker: listen while talking."""
    from dataclasses import replace as _replace

    return _replace(cfg, barge_in=BARGE_IN_AEC, audio=_replace(cfg.audio, aec=False))


def door_mode(cfg):
    """The door gate judges the AEC residual, so the canceller must run."""
    from dataclasses import replace as _replace

    return _replace(cfg, audio=_replace(cfg.audio, aec=True))


def _open_player(rate: int, device: str = "", *, player: str, margin_ms: int) -> Speaker:
    """The only place the play thread asks for a player, so tests can patch one name."""
    return open_speaker(rate, device=device, player=player, margin_ms=margin_ms)


def _probe_audio(cfg, *, speaker: bool, capture: bool) -> str | None:
    """Open and close each device the command will use; the first failure is the message.

    A missing device is an ordinary condition (no microphone, headphones
    unplugged), so it is reported as ERR-AUD-001 with the backend and the
    selector the user configured, not as a traceback.
    """
    backend = select_backend(cfg.audio.player)
    if speaker:
        try:
            player = _open_player(
                CONVERT_RATE,
                cfg.audio.output_device,
                player=backend,
                margin_ms=cfg.audio.playback_margin_ms,
            )
            player.close(drain=False)
        except (OSError, config_module.ConfigError) as exc:
            return (
                f"cannot open the {backend} output device "
                f"{cfg.audio.output_device or 'default'}: {exc}"
            )
    if capture:
        try:
            port = open_capture(
                rate=cfg.audio.sample_rate,
                frame_samples=int(cfg.audio.sample_rate * cfg.audio.frame_ms / 1000),
                device=cfg.audio.input_device,
                backend=backend,
            )
            port.close()
        except (OSError, config_module.ConfigError) as exc:
            return (
                f"cannot open the {backend} input device "
                f"{cfg.audio.input_device or 'default'}: {exc}"
            )
    return None


def _session(cfg, wav: Path | None = None, out: Path | None = None, *, headphones: bool = False) -> int:
    _dbg(
        f"config: barge_in={cfg.barge_in} door={cfg.barge_in_door:.4f} "
        f"vad={cfg.audio.vad_threshold:.4f} aec_delay_ms={cfg.audio.aec_delay_ms} "
        f"margin_ms={cfg.audio.playback_margin_ms} trigger={cfg.audio.trigger}"
    )
    if headphones:
        cfg = headphones_mode(cfg)
        terminal.line("headphones mode: you can interrupt while I speak", err=True)
    elif cfg.barge_in == BARGE_IN_DOOR:
        cfg = door_mode(cfg)
        terminal.line(
            f"door mode: speak above {cfg.barge_in_door:.4f} to interrupt while I talk",
            err=True,
        )
    failure = _probe_audio(cfg, speaker=out is None, capture=wav is None)
    if failure is not None:
        terminal.line(f"{ERR_AUD_001} {failure}", err=True)
        return 1
    supervisor = _supervise(cfg)
    if wav is None and supervisor.managed:
        terminal.line(CUE_STARTING, err=True)
    supervisor.start_all()
    _dbg(f"engines started ({supervisor.managed} managed)")
    try:
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.connect(str(cfg.socket_path))
    except OSError:
        terminal.line("daemon is not running. start it in another terminal:\n  uv run mind daemon", err=True)
        supervisor.stop_all()
        return 3

    connection.sendall(
        (
            json.dumps(
                {
                    "type": "hello",
                    "protocol": 1,
                    "client": "mind-audio",
                    "frontend": "voice",
                    "session_id": None,
                    "mode": "interactive",
                }
            )
            + "\n"
        ).encode()
    )

    _dbg(f"connected {cfg.socket_path}")
    ledger = PlaybackLedger()
    speech: "queue.Queue[SpeechItem]" = queue.Queue(maxsize=cfg.audio.speech_queue_max)
    stop = threading.Event()
    interrupt = threading.Event()
    # A tentative barge-in: the player stops writing, everything else stays.
    pause = threading.Event()
    # Set while an utterance is in progress. The speak thread holds every new
    # sentence until it clears; the capture thread owns the edges (ADR-0015).
    capture_active = threading.Event()
    utterance_active = [False]
    aec_fault = threading.Event()
    active_turn: list[str | None] = [None]
    # ADR-0017: the turn whose output has been cut; the reader mutes it.
    cut_turn: list[str | None] = [None]
    reference = ReferenceBuffer(cfg.audio.sample_rate) if cfg.audio.aec else None
    # Opened before the speak thread starts: the thread owns resetting the
    # canceller when playback drains.
    aec = _open_aec(cfg)
    barge_in_mode = [cfg.barge_in]
    if barge_in_mode[0] in (BARGE_IN_AEC, BARGE_IN_DOOR) and aec is None and cfg.audio.aec:
        # `_open_aec` has said why it failed. The door has no other threshold:
        # without the residual it has nothing to judge, so it must not run.
        _warn(f"{ERR_AUD_007} {_aec_off_note(barge_in_mode[0])}")
        if barge_in_mode[0] == BARGE_IN_DOOR:
            barge_in_mode[0] = HALF_DUPLEX_MODE
    far_active = threading.Event()
    finished = threading.Event()
    idle = threading.Event()
    idle.set()
    reader = threading.Thread(
        target=_read_events,
        args=(connection, speech, stop, finished, ledger, active_turn, cut_turn, cfg.audio.voice_policy),
        daemon=True,
    )
    reader.start()
    threading.Thread(
        target=_speak_loop,
        args=(
            cfg,
            speech,
            stop,
            idle,
            out,
            reference,
            far_active,
            interrupt,
            active_turn,
            ledger,
            aec_fault,
            aec,
            pause,
            capture_active,
        ),
        daemon=True,
    ).start()

    vad = EnergyVad(
        sample_rate=cfg.audio.sample_rate,
        frame_ms=cfg.audio.frame_ms,
        threshold=cfg.audio.vad_threshold,
        end_silence_ms=cfg.audio.end_silence_ms,
        min_speech_ms=cfg.audio.min_speech_ms,
    )
    speech_onset = [0.0]

    def _speech_started() -> None:
        speech_onset[0] = time.monotonic()
        _dbg(f"speech started (playback_active={far_active.is_set()})")

    def _partial(text: str) -> None:
        terminal.stream(f"you › {text}")

    # ERR-AUD-002: a fresh checkout has no ASR model. Name the missing file
    # instead of letting ModelMissing reach the user as a traceback.
    try:
        asr = _asr(cfg)
    except (ModelMissing, FileNotFoundError) as exc:
        terminal.line(f"{ERR_AUD_002} {exc}", err=True)
        return 1

    pipeline = VoicePipeline(
        vad=vad,
        asr=asr,
        on_partial=_partial,
        on_speech_start=_speech_started,
        trigger=cfg.audio.trigger,
        pre_roll_ms=cfg.audio.pre_roll_ms,
        tail_pad_ms=cfg.audio.tail_pad_ms,
        frame_ms=cfg.audio.frame_ms,
        end_silence_ms=cfg.audio.end_silence_ms,
        vad_threshold=cfg.audio.vad_threshold,
    )
    # `pipeline.capturing` is an utterance edge only in continuous: ptt primes it
    # from construction and again after every finalise, and the key edges that
    # would delimit a ptt utterance are not read here yet.
    continuous = cfg.audio.trigger == "continuous"

    def _sync_capture_state(capturing: bool) -> None:
        """Tell the daemon an utterance started or ended; a repeat is not sent."""
        if capturing == utterance_active[0]:
            return
        utterance_active[0] = capturing
        if capturing:
            capture_active.set()
        else:
            capture_active.clear()
        try:
            connection.sendall((json.dumps({"type": "input.state", "capturing": capturing}) + "\n").encode())
        except OSError:
            return

    echo_gate = EchoGate() if barge_in_mode[0] == BARGE_IN_AEC else None
    door_gate = DoorGate(threshold=cfg.barge_in_door) if barge_in_mode[0] == BARGE_IN_DOOR else None
    arbiter = BargeInArbiter(frame_ms=cfg.audio.frame_ms)
    dropped_periods = [0]
    ready = False
    capture_port = None
    try:
        if wav is not None:
            stream = wav_frames(wav, vad.frame_samples, realtime=False, rate=cfg.audio.sample_rate)
        else:
            try:
                capture_port = open_capture(
                    rate=cfg.audio.sample_rate,
                    frame_samples=vad.frame_samples,
                    device=cfg.audio.input_device,
                    backend=cfg.audio.player,
                )
            except (OSError, config_module.ConfigError) as exc:
                # ERR-AUD-001: nothing to listen through. The finally below still
                # owns the socket, the reader and the engines.
                terminal.line(
                    f"{ERR_AUD_001} cannot open the {select_backend(cfg.audio.player)} "
                    f"input device {cfg.audio.input_device or 'default'}: {exc}",
                    err=True,
                )
                return 1
            stream = capture_port.frames()
        for chunk in stream:
            if not ready:
                # The device opens on the first frame, so this is the honest
                # moment to say the microphone is live.
                if wav is None:
                    _cue(CUE_READY)
                _dbg("first frame captured")
                ready = True
            # This thread is the only one that writes the socket, so it is also
            # the only one that sends speech.report and input.state.
            _emit_reports(connection, ledger, idle)
            if capture_port is not None and capture_port.dropped != dropped_periods[0]:
                # Dropping is a symptom: the consumer could not keep up and the
                # recogniser is missing audio. Counted by the bridge, printed here.
                dropped_periods[0] = capture_port.dropped
                _dbg(f"capture dropped {dropped_periods[0]} periods (queue full)")
            # Before every branch that can `continue`: the half-duplex drop and
            # the door gate below would otherwise miss the frame.
            _sync_capture_state(pipeline.capturing if continuous else False)
            if aec_fault.is_set() and aec is not None:
                _warn(f"{ERR_AUD_007} the reference signal is unusable; {_aec_off_note(barge_in_mode[0])}")
                aec = None
                barge_in_mode[0] = HALF_DUPLEX_MODE
                # A tentative pause would otherwise keep the watchdog holding the
                # gate, and half-duplex skips every frame that could clear it.
                pause.clear()
                arbiter.reset()
            far = far_active.is_set()
            if far and barge_in_mode[0] == HALF_DUPLEX_MODE:
                # While we are speaking, captured audio is our own voice: AEC
                # attenuates it by a couple of dB on speech, which is not enough
                # for the VAD. Calibration decides whether we may listen anyway.
                # Keeping the reference in step is what makes it usable again
                # the moment playback ends.
                if reference is not None:
                    reference.read(len(chunk))
                continue
            near_rms = rms(chunk)
            residual = chunk
            aec_ran = False
            if far and aec is not None:
                try:
                    residual = apply_to_chunk(aec, chunk, reference, far_active)
                except Exception as exc:  # noqa: BLE001 - any failure means no AEC at all
                    # ERR-AUD-007: an uncancelled residual is the near signal, so
                    # the gate would be judging our own echo. Stop listening.
                    _warn(
                        f"{ERR_AUD_007} echo cancellation failed during playback ({exc}); "
                        f"{_aec_off_note(barge_in_mode[0])}"
                    )
                    aec = None
                    barge_in_mode[0] = HALF_DUPLEX_MODE
                    if reference is not None:
                        reference.clear()
                    # Half-duplex drops every later frame, so nothing else can
                    # release a pause set before the canceller failed.
                    pause.clear()
                    arbiter.reset()
                    continue
                aec_ran = True
            residual_rms = rms(residual)
            if far and aec_ran and echo_gate is not None:
                # Double talk, judged on the residual only: the near signal is
                # our own echo, which is exactly what AEC removed. Once the
                # writer is paused the user is already talking over us, so the
                # ratio gate would reject a quiet voice (residual/near stays
                # low while our tail plays); the plain level applies instead,
                # the same rule ADR-0016 gave the door.
                if pause.is_set():
                    user_speech = residual_rms > cfg.audio.vad_threshold
                else:
                    user_speech = echo_gate.is_user_speech(
                        near_rms=near_rms, residual_rms=residual_rms, far_active=True
                    )
            elif far and door_gate is not None:
                # The door is measured on the residual, so it is judged there.
                # It exists to keep what is left of our own echo from starting an
                # interruption. Once the writer is paused the user is already
                # talking over us, so the normal threshold applies to both the
                # counter and the recogniser from that instant (ADR-0016).
                if pause.is_set():
                    user_speech = residual_rms > cfg.audio.vad_threshold
                else:
                    user_speech = door_gate.is_user_speech(residual_rms=residual_rms)
            else:
                user_speech = near_rms > cfg.audio.vad_threshold
            if far and barge_in_mode[0] != HALF_DUPLEX_MODE:
                # Every frame feeds the arbiter, including the ones below the
                # door: silence is what ends a pause, so it has to be seen.
                decision = arbiter.feed(user_speech, time.monotonic())
            else:
                if arbiter.paused:
                    # Playback ended (or the mode degraded) while we were paused:
                    # nothing is left to resume, and the flag must not leak into
                    # the next answer.
                    pause.clear()
                arbiter.reset()
                decision = None
            if decision == "pause":
                pause.set()
                _dbg("barge-in: playback paused, waiting to see whether it was real")
            elif decision == "resume":
                pause.clear()
                # The burst that paused us is still inside the recogniser. Left
                # there it ends an utterance of its own and a stray syllable
                # becomes a turn once playback stops.
                pipeline.discard()
                if capture_port is not None:
                    # Frames captured while paused were never played with: left
                    # queued they would arrive after playback ends.
                    capture_port.discard()
                _dbg("barge-in: false alarm, playback resumes")
            # "ready" needs no action: it only says the burst was long enough
            # for words to count. The recogniser decides.
            if far and door_gate is not None and not pause.is_set() and not user_speech:
                # Before the pause only residual frames above the door may enter:
                # the rest is what is left of our own echo. The canceller has
                # already consumed the reference for this frame, so there is
                # nothing to read here. Once paused the user is talking over us,
                # and the whole segment belongs to the utterance.
                continue
            utter = pipeline.feed(residual)
            if utter is not None and pause.is_set():
                if utter.text and arbiter.burst_ms >= BARGE_IN_COMMIT_MS:
                    _dbg(f"barge-in: confirmed by {len(utter.text)} chars after {arbiter.burst_ms} ms")
                    _commit_barge_in(connection, active_turn[0], interrupt, pause, cut_turn)
                    _send_input(connection, utter)
                else:
                    # Either no words at all, or a syllable the recogniser
                    # turned into one. Not enough to throw away an answer.
                    _dbg(
                        f"barge-in: dropped {len(utter.text)} chars "
                        f"after {arbiter.burst_ms} ms of speech"
                    )
            elif utter is not None and utter.text:
                _dbg(
                    f"utterance after {(time.monotonic() - speech_onset[0]) if speech_onset[0] else 0.0:.2f}s "
                    f"(includes {cfg.audio.end_silence_ms} ms hangover), {len(utter.text)} chars, "
                    f"partials={len(utter.partials)}, playback_active={far_active.is_set()}"
                )
                _send_input(connection, utter)
        if aec is not None:
            # The cleaned stream lags capture by up to one frame, so the last
            # 10-20 ms of the final utterance is still held inside the canceller.
            tail = _flush_canceller(aec)
            tail_utter = pipeline.feed(tail) if tail else None
            if tail_utter is not None and tail_utter.text:
                _send_input(connection, tail_utter)
        if pipeline.capturing:
            utter = pipeline.finish()
            if utter.text:
                _send_input(connection, utter)
        # `input.text` for a finalised utterance has already gone out: the
        # release is sent only now, so the daemon sees the text first.
        _sync_capture_state(False)
        if wav is not None:
            finished.wait(timeout=cfg.llm.request_timeout_ms / 1000)
            _drain(speech, idle, timeout_s=DRAIN_TIMEOUT_S)
            # The capture loop is over, but playback can have been cut after the
            # file ended: one last flush so the cut point is not lost.
            _emit_reports(connection, ledger, idle)
    except KeyboardInterrupt:
        if pipeline.capturing:
            utter = pipeline.finish()
            if utter.text:
                _send_input(connection, utter)
        _sync_capture_state(False)
    finally:
        stop.set()
        # The loop can also end mid-utterance; the release must still go out.
        _sync_capture_state(False)
        if capture_port is not None:
            capture_port.close()
        connection.close()
        # The reader is the only thread that opens a streamed answer line;
        # joining it makes terminal.close() the last writer.
        reader.join(timeout=READER_JOIN_S)
        try:
            supervisor.stop_all()
        finally:
            terminal.close()
    return 0


def _aec_off_note(mode: str) -> str:
    """Why losing the canceller changes this mode, in the user's terms."""
    if mode == BARGE_IN_DOOR:
        return "door mode has no threshold without echo cancellation; half-duplex for this session"
    return "half-duplex for this session, recalibrate before using aec"


def _open_aec(cfg) -> EchoCanceller | None:
    """Echo cancellation, or None with a warning: the session still has to run."""
    if not cfg.audio.aec:
        return None
    try:
        return EchoCanceller(sample_rate=cfg.audio.sample_rate, delay_ms=cfg.audio.aec_delay_ms)
    except Exception as exc:  # noqa: BLE001 - a missing binding must not stop the session
        _warn(f"{ERR_AUD_007} echo cancellation unavailable ({exc})")
        return None


def _flush_canceller(aec: EchoCanceller | None) -> list[float]:
    """The cleaned samples the canceller still holds, at end of stream.

    A canceller that keeps no carry has nothing to flush and need not implement
    it; only `process_chunk` is required of the object the session runs with.
    """
    flush = getattr(aec, "flush", None)
    return flush() if flush is not None else []


def _idle_canceller(aec: EchoCanceller | None) -> None:
    """Playback ended: drop the carried samples before the next answer starts."""
    mark_idle = getattr(aec, "mark_idle", None)
    if mark_idle is not None:
        mark_idle()


def _emit_reports(connection: socket.socket, ledger: PlaybackLedger, idle: threading.Event) -> None:
    """Send the reports that are ready. Only the capture thread calls this."""
    now = time.monotonic()
    for report in ledger.take_ready(now=now, drained=idle.is_set()):
        _dbg(f"speech.report {report.turn_id} heard_chars={report.heard_chars} reason={report.reason}")
        message = {
            "type": "speech.report",
            "id": SOCKET_ID,
            "turn_id": report.turn_id,
            "heard_chars": report.heard_chars,
            "reason": report.reason,
        }
        try:
            connection.sendall((json.dumps(message) + "\n").encode())
        except OSError:
            return


def _drain(speech: "queue.Queue[SpeechItem]", idle: threading.Event, *, timeout_s: float) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if speech.empty() and idle.is_set():
            return
        time.sleep(DRAIN_POLL_S)


def _finish_or_line(text: str) -> None:
    """A sentence the recogniser already streamed needs its newline, not a reprint."""
    if terminal.streaming_partial:
        terminal.end()
    else:
        terminal.line(text)


def _commit_barge_in(
    connection: socket.socket,
    turn_id: str | None,
    interrupt: threading.Event,
    pause: threading.Event,
    cut_turn: list[str | None] | None = None,
) -> None:
    """Give up on the answer: the user's words are on record, so this is final.

    The order matters. `interrupt` is what stops the player, so it is set before
    the pause is cleared; a writer that woke up first would put one more slice
    into a turn that is about to be thrown away.
    """
    # The reader must be muted before the queue is cleared and before any
    # further event for this turn arrives; `_handle_interrupt()` can be late.
    if cut_turn is not None and turn_id:
        cut_turn[0] = turn_id
    interrupt.set()
    pause.clear()
    if not turn_id:
        return
    message = {"type": "turn.cancel", "id": SOCKET_ID, "turn_id": turn_id}
    try:
        connection.sendall((json.dumps(message) + "\n").encode())
    except OSError:
        pass


def _send_input(connection: socket.socket, utter: Utterance) -> None:
    if terminal.streaming_partial:
        terminal.end()
    else:
        terminal.line(f"you › {utter.text}")
    connection.sendall(
        (json.dumps({"type": "input.text", "id": "audio", "text": utter.text, "source": "voice"}) + "\n").encode()
    )


PLAYBACK_MARGIN_S = 0.2
# A candidate barge-in pauses playback at this much speech over the gate. It
# is committed only if the user keeps talking; otherwise it is resumed. A cough
# is 200-400 ms, a real interruption runs longer, and the pause costs nothing
# when it turns out to be nothing.
BARGE_IN_SPEECH_MS = 200
BARGE_IN_COMMIT_MS = 500
BARGE_IN_GRACE_MS = 1500
SPEECH_GET_TIMEOUT_S = 0.05
# ADR-0019: one ready clip, two chunks inside it. A full clip queue is
# backpressure, never truncation; a full ready queue is how far synthesis
# may run ahead of playback.
READY_DEPTH = 1
CHUNK_QUEUE_DEPTH = 2
# ADR-0020: narration with no turn (`progress`) and `voice_policy=zh`.
DEFAULT_LANGUAGE = "zh"
VOICE_POLICY_ZH = "zh"
VOICE_POLICY_AUTO = "auto_turn"
# Qwen3-TTS runs behind speech.cpp: the port `qwen3_tts_url` omits, and how long
# a cold ggml model may take to answer.
QWEN3_TTS_PORT_DEFAULT = 8080
QWEN3_TTS_STARTUP_TIMEOUT_S = 120.0
WATCHDOG_TICK_S = 0.05
DRAIN_TIMEOUT_S = 90.0
DRAIN_POLL_S = 0.1
READER_JOIN_S = 1.0
# A failsafe, not a product knob: the core gives up merging after 60 s, the
# frontend gives up silence last.
CAPTURE_HOLD_MAX_S = 120.0
HALF_DUPLEX_MODE = "half-duplex"
BARGE_IN_AEC = "aec"
BARGE_IN_DOOR = "door"
REPORT_BARGE_IN = "barge_in"
REPORT_TRUNCATED = "truncated"
REPORTED_TURNS_MEMORY = 16
TRUSTED_TURNS_MEMORY = 16
TRACKED_TURNS_MAX = 16
SOCKET_ID = "audio"
ERR_AUD_001 = "ERR-AUD-001"
ERR_AUD_002 = "ERR-AUD-002"
ERR_AUD_003 = "ERR-AUD-003"
ERR_AUD_007 = "ERR-AUD-007"
ERR_AUD_008 = "ERR-AUD-008"
ERR_AUD_009 = "ERR-AUD-009"
DEBUG = bool(os.environ.get("MIND_AUDIO_DEBUG"))
CUE_STARTING = "starting voice engine..."
CUE_READY = "listening - talk now (Ctrl-C to quit)"
CUE_YOUR_TURN = "listening - your turn"


class BargeInArbiter:
    """Pause on the first burst, then confirm, resume, or stay paused.

    The gate can fire on a cough, a door, or one of our own stressed syllables.
    Killing the turn for that costs the whole answer, so playback is paused
    first: the queued audio stays in the player and a resume continues at the
    same sample. `feed()` is called once per captured frame with that frame's
    verdict and returns "pause", "ready", "resume", or None.

    "ready" only says the burst was long enough for words to count; it is not a
    decision. What confirms an interruption is text from the recogniser, so the
    length is a floor under that evidence rather than evidence of its own.
    """

    def __init__(
        self,
        *,
        frame_ms: int,
        pause_ms: int = BARGE_IN_SPEECH_MS,
        commit_ms: int = BARGE_IN_COMMIT_MS,
        grace_ms: int = BARGE_IN_GRACE_MS,
    ) -> None:
        self._frame_ms = frame_ms
        self._pause_ms = pause_ms
        self._commit_ms = commit_ms
        self._grace_s = grace_ms / 1000
        self._speech_ms = 0
        self._burst_ms = 0
        self._paused = False
        self._ready = False
        self._last_speech: float | None = None

    @property
    def paused(self) -> bool:
        return self._paused

    @property
    def burst_ms(self) -> int:
        """Longest continuous speech since the pause began."""
        return self._burst_ms

    def reset(self) -> None:
        """Forget a pause that can no longer apply (playback ended, mode changed)."""
        self._paused = False
        self._ready = False
        self._speech_ms = 0
        self._burst_ms = 0

    def feed(self, speech: bool, now: float) -> str | None:
        self._speech_ms = self._speech_ms + self._frame_ms if speech else 0
        if speech:
            self._last_speech = now
            self._burst_ms = max(self._burst_ms, self._speech_ms)
        if not self._paused:
            if self._speech_ms >= self._pause_ms:
                self._paused = True
                self._burst_ms = self._speech_ms
                return "pause"
            return None
        if not self._ready and self._speech_ms >= self._commit_ms:
            # Long enough to count, but only the recogniser can say whether it
            # was words. Stay paused until it reports back.
            self._ready = True
            return "ready"
        if self._last_speech is not None and now - self._last_speech >= self._grace_s:
            self._paused = False
            self._ready = False
            return "resume"
        return None



def should_cue_turn(*, turn_active: bool, pending_speech: bool) -> bool:
    """Say "your turn" when playback ends, before the user starts guessing.

    In half-duplex the microphone is closed for the whole answer, so the only
    moment the user learns it is open again is this cue. An ack clip also ends
    its playback while the answer is still being produced; that is not the
    user's turn, and cuing there would invite an interruption mid-answer.
    """
    return not turn_active and not pending_speech


def _dbg(message: str) -> None:
    if not DEBUG:
        return
    now = time.time()
    stamp = time.strftime("%H:%M:%S", time.localtime(now)) + f".{int(now % 1 * 1000):03d}"
    terminal.line(f"[{stamp}] {message}", err=True)


def _warn(message: str) -> None:
    """Say something once, without landing in the middle of a partial line."""
    terminal.line(f"warning: {message}", err=True)


def _cue(text: str) -> None:
    terminal.line(text)


class PlaybackGate:
    """Keeps the microphone closed until the queued audio has actually played.

    Writing a chunk to the player returns immediately; the sound lasts for the
    chunk's duration. Clearing the gate at write time is what let the assistant
    hear itself, so the gate owns the end time instead of the writer.

    The deadline and the flag are one state under one lock. Written separately
    they tore: the 50 ms watchdog could read the old deadline, then `mark()`
    moved it, and `clear()` opened the microphone in the middle of a clip that
    had just been queued.
    """

    def __init__(
        self,
        active: threading.Event,
        *,
        margin_s: float = PLAYBACK_MARGIN_S,
        now: Callable[[], float] | None = None,
    ) -> None:
        # `active` is published for the capture thread, which only reads the
        # event; `_closed` is the gate's own copy, so no reader calls out of the
        # lock into an event that might call back in.
        self._active = active
        self._lock = threading.Lock()
        self._until = 0.0
        self._closed = False
        self._margin_s = margin_s
        self._now = now or time.monotonic
        # Set while playback is paused for a tentative barge-in: the queue is
        # not draining, so the deadline must not move either.
        self._held_at: float | None = None

    @property
    def active(self) -> bool:
        with self._lock:
            return self._closed

    @property
    def pending_s(self) -> float:
        """Audio written but not yet played, in seconds."""
        with self._lock:
            until = self._until
            now = self._held_at if self._held_at is not None else self._now()
        return max(0.0, until - now)

    def hold(self) -> None:
        """Pause the timeline: a paused player is not playing the queue."""
        with self._lock:
            if self._held_at is None:
                self._held_at = self._now()

    def resume(self) -> None:
        """Push the deadline by however long the timeline was held."""
        with self._lock:
            if self._held_at is None:
                return
            if self._closed:
                self._until += self._now() - self._held_at
            self._held_at = None

    def mark(self, duration_s: float) -> float:
        """Queue a clip and return the moment its last sample has been played.

        `max(now + duration)` was wrong as soon as two clips were queued while
        the first was still playing: it opened the microphone before the second
        clip had been heard, and the tail of every answer was captured.

        The margin is not added here: streaming synthesis marks every chunk, so
        a per-chunk margin kept the microphone closed for 0.2 s times the chunk
        count — ten seconds of dead air after a long answer.

        The returned time is the sentence's cut point: "played" means this
        moment has passed, never that the samples were handed to the player.
        """
        with self._lock:
            start = max(self._until, self._now())
            self._until = start + duration_s
            self._closed = True
            self._active.set()
            return self._until

    def release(self) -> None:
        """Open the microphone now, regardless of queued audio."""
        with self._lock:
            self._until = 0.0
            self._closed = False
            self._held_at = None
            self._active.clear()

    def tick(self) -> bool:
        """Close the gate if the queued audio has played. True on that edge."""
        with self._lock:
            if self._held_at is not None:
                return False
            if not self._closed or self._now() < self._until + self._margin_s:
                return False
            self._closed = False
            self._active.clear()
            return True


@dataclass(frozen=True)
class SpeechItem:
    """One thing to say, and where it ends in its turn's `display_text`.

    `cum_chars` is the count at the end of this item, or None for narration,
    which is not part of any `display_text` and never advances the cut point.
    `turn_id` still names the owning turn: a cut during narration belongs to it.
    `language` is resolved once per turn (ADR-0020); None lets the engine use
    its default, which is only right for one-off commands such as `say`.
    """

    turn_id: str | None
    text: str
    cum_chars: int | None
    language: str | None = None


@dataclass(frozen=True)
class SpeechReport:
    turn_id: str
    reason: str
    heard_chars: int = 0


@dataclass
class _TurnPlayback:
    """What one turn has played, and what it may report. Dropped when it is over."""

    ends: list[tuple[int, float]] = field(default_factory=list)
    first_dropped: int | None = None
    frozen: int | None = None
    trusted: bool | None = None


class PlaybackLedger:
    """Where each turn's sentences end, shared by the speak and capture threads.

    The speak thread owns the player and writes here; the capture thread owns
    the socket and is the only reader that sends. A turn is reported once: a
    second report would move the cut point backwards, and the daemon keeps the
    first one anyway.

    A turn only becomes reportable when `assistant.delta` reconstructs a prefix
    of `assistant.end.display_text`. If a delta was dropped the character offset
    is a lie, and "no cut point" beats a wrong one (ADR-0012).

    A sentence the queue dropped leaves a hole the user never heard, so the
    first dropped count caps what may be reported as heard: the last played
    sentence can be past the hole, and reporting it would tell the model the
    whole answer was heard.

    The newest finished turn is kept in `_linger`, outside the in-flight table:
    its last sentence's end time has passed, but the device buffer is still
    audible, and a cut in that tail is the common case. Deleted on the spot, the
    turn would be rebuilt empty and report a cut point of zero.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._turns: dict[str, _TurnPlayback] = {}
        self._pending: list[SpeechReport] = []
        self._reported: deque[str] = deque(maxlen=REPORTED_TURNS_MEMORY)
        # The trust decision outlives the turn's playback state: a turn can be
        # rebuilt by a late record() or request(), and a rebuilt state must not
        # come back as "assistant.end never arrived".
        self._trust: dict[str, bool] = {}
        # Exactly one finished turn, so a cut in its audible tail still has a
        # state to resolve against.
        self._linger: dict[str, _TurnPlayback] = {}

    def record(self, turn_id: str | None, *, cum_chars: int, end_monotonic: float) -> None:
        """A sentence of this turn stops playing at `end_monotonic`."""
        if not turn_id:
            return
        with self._lock:
            self._turn(turn_id).ends.append((cum_chars, end_monotonic))

    def begin(self, turn_id: str | None) -> None:
        """This turn has audio reaching the player, so it is in flight.

        Another turn reaching the player retires the lingering one: no cut can
        arrive for it any more. The same turn reaching it again takes its state
        back, because its audio is playing once more.
        """
        if not turn_id:
            return
        with self._lock:
            state = self._linger.pop(turn_id, None)
            self._linger.clear()
            if state is not None:
                self._turns[turn_id] = state
            self._turn(turn_id)

    def mark_truncated(self, item: SpeechItem, *, heard_chars: int | None = None) -> None:
        """This item was not spoken in full: playback has a hole here.

        The clamp is where the unheard part starts. For a dropped sentence that
        is its start, not its end: reporting the end would claim the user heard
        what nobody spoke. A sentence cut by the length cap passes the number of
        characters that were actually spoken, so the part before the cut still
        counts as heard (REQ-VOICE-019).
        """
        if not item.turn_id:
            return
        if item.cum_chars is not None:
            start = max(0, item.cum_chars - len(item.text))
            if heard_chars is not None:
                start = min(item.cum_chars, max(start, heard_chars))
            with self._lock:
                state = self._turn(item.turn_id)
                state.first_dropped = start if state.first_dropped is None else min(state.first_dropped, start)
        self.request(item.turn_id, REPORT_TRUNCATED)

    def request(self, turn_id: str, reason: str) -> None:
        with self._lock:
            if turn_id in self._reported:
                return
            if turn_id in self._turns or turn_id in self._trust or turn_id in self._linger:
                self._request_locked(turn_id, reason)
                return
        # Nothing recorded it, no assistant.end described it, and no audio
        # reached the player for it: a report here would wait for a trust
        # decision that is already behind us. Logged outside the lock, so a slow
        # terminal cannot stall the capture thread.
        _dbg(f"speech.report dropped: {reason} for unknown turn {turn_id}")

    def _request_locked(self, turn_id: str, reason: str) -> None:
        if reason == REPORT_BARGE_IN:
            # The barge-in is the precise fact; keep only that one. Its cut
            # point is frozen here: a sentence still in the speak thread can be
            # recorded after the interrupt and must not move it forward.
            state = self._turn(turn_id)
            if state.frozen is None:
                state.frozen = self._heard_locked(turn_id, time.monotonic())
            self._pending = [report for report in self._pending if report.turn_id != turn_id]
        elif any(report.turn_id == turn_id for report in self._pending):
            return
        self._pending.append(SpeechReport(turn_id, reason))

    def resolve(self, turn_id: str, *, trusted: bool) -> None:
        """Record whether this turn's locally reconstructed text can be trusted."""
        with self._lock:
            self._turn(turn_id).trusted = trusted
            self._trust[turn_id] = trusted
            while len(self._trust) > TRUSTED_TURNS_MEMORY:
                del self._trust[next(iter(self._trust))]

    def heard_chars(self, turn_id: str, *, now: float) -> int:
        """Characters heard so far: the last sentence whose end time has passed.

        Capped by the first dropped sentence and by a frozen barge-in cut point.
        """
        with self._lock:
            return self._heard_locked(turn_id, now)

    def drained(self, turn_id: str, *, now: float) -> bool:
        with self._lock:
            return self._drained_locked(turn_id, now)

    def take_ready(self, *, now: float, drained: bool) -> list[SpeechReport]:
        """Reports that may be sent now; the rest wait for the next frame.

        The cut point is resolved here, under the lock, so the send is one
        message and the turn's state can be dropped in the same step.
        """
        ready: list[SpeechReport] = []
        keep: list[SpeechReport] = []
        with self._lock:
            for report in self._pending:
                state = self._state_locked(report.turn_id)
                if state is None or state.trusted is False or any(r.turn_id == report.turn_id for r in ready):
                    continue
                if state.trusted is None:
                    # assistant.end has not arrived: the prefix check is not done.
                    keep.append(report)
                    continue
                if report.reason == REPORT_TRUNCATED and not (drained and self._drained_locked(report.turn_id, now)):
                    keep.append(report)
                    continue
                ready.append(
                    SpeechReport(report.turn_id, report.reason, self._heard_locked(report.turn_id, now))
                )
            self._pending = keep
            for report in ready:
                self._reported.append(report.turn_id)
                self._turns.pop(report.turn_id, None)
                self._linger.pop(report.turn_id, None)
            self._forget_finished_locked(now, keep)
        return ready

    def _heard_locked(self, turn_id: str, now: float) -> int:
        state = self._state_locked(turn_id)
        if state is None:
            return 0
        heard = 0
        for cum_chars, end_monotonic in state.ends:
            if end_monotonic <= now:
                heard = cum_chars
        if state.first_dropped is not None:
            heard = min(heard, state.first_dropped)
        if state.frozen is not None:
            heard = min(heard, state.frozen)
        return heard

    def _drained_locked(self, turn_id: str, now: float) -> bool:
        state = self._state_locked(turn_id)
        if state is None:
            return True
        return all(end_monotonic <= now for _, end_monotonic in state.ends)

    def _forget_finished_locked(self, now: float, pending: list[SpeechReport]) -> None:
        """Keep only turns in flight, and the newest one that has just finished.

        A turn is over once it has recorded something, its text is final, and
        everything it recorded has played. A turn with no recordings is *not*
        over: `assistant.end` arrives while the first sentence is still being
        synthesized, and treating that as finished deleted the state before the
        barge-in that was about to report against it — the report then waited
        for a `resolve()` that had already happened, and was lost.

        The newest finished turn moves to `_linger` instead of being deleted:
        its last sentence's end time has passed, but the card is still playing
        the buffered tail, and that is exactly where a barge-in lands.
        """
        busy = {report.turn_id for report in pending}
        finished = [t for t in self._turns if t not in busy and self._finished_locked(t, now)]
        if not finished:
            return
        newest = finished[-1]
        for turn_id in finished:
            if turn_id != newest:
                del self._turns[turn_id]
        self._linger = {newest: self._turns.pop(newest)}

    def _finished_locked(self, turn_id: str, now: float) -> bool:
        state = self._turns[turn_id]
        return bool(state.ends) and state.trusted is not None and self._drained_locked(turn_id, now)

    def _state_locked(self, turn_id: str) -> _TurnPlayback | None:
        """The turn's state, in flight or lingering after its tail played."""
        state = self._turns.get(turn_id)
        if state is not None:
            return state
        return self._linger.get(turn_id)

    def _turn(self, turn_id: str) -> _TurnPlayback:
        state = self._turns.get(turn_id)
        if state is None:
            # A late sentence, or a cut inside the audible tail: the lingering
            # turn is playing again, so it takes back its own state.
            state = self._linger.pop(turn_id, None)
            if state is None:
                state = _TurnPlayback(trusted=self._trust.get(turn_id))
            self._turns[turn_id] = state
            self._trim_locked()
        return state

    def _trim_locked(self) -> None:
        # A turn that never resolved would otherwise stay for the session; the
        # oldest one is the safest to forget, and a report for it never came.
        # The cap covers turns in flight; the single linger turn lives outside
        # it, so the ledger holds at most one turn more than the cap.
        while len(self._turns) > TRACKED_TURNS_MAX:
            oldest = next(iter(self._turns))
            del self._turns[oldest]
            self._linger.pop(oldest, None)
            self._pending = [report for report in self._pending if report.turn_id != oldest]


def _language_for(policy: str, text: str) -> str:
    """ADR-0020: the turn's language, decided from its first non-blank text."""
    if policy == VOICE_POLICY_ZH:
        return "zh"
    return "zh" if any("\u4e00" <= char <= "\u9fff" for char in text) else "en"


def _read_events(
    connection: socket.socket,
    speech: "queue.Queue[SpeechItem]",
    stop: threading.Event,
    finished: threading.Event,
    ledger: PlaybackLedger,
    active_turn: list[str | None] | None = None,
    cut_turn: list[str | None] | None = None,
    policy: str = DEFAULT_LANGUAGE,
) -> None:
    buffer = b""
    turn_id: str | None = None
    pending = ""
    consumed = 0
    shown = ""
    first_delta = False
    warned_truncation = False
    turn_languages: dict[str, str] = {}

    def language_for(named_turn: str | None, text: str) -> str:
        """One voice per turn, chosen by the first non-blank text (ADR-0020)."""
        if policy != VOICE_POLICY_AUTO or not named_turn:
            return DEFAULT_LANGUAGE
        known = turn_languages.get(named_turn)
        if known is not None:
            return known
        if not text.strip():
            return DEFAULT_LANGUAGE
        chosen = _language_for(policy, text)
        turn_languages[named_turn] = chosen
        while len(turn_languages) > TRACKED_TURNS_MAX:
            turn_languages.pop(next(iter(turn_languages)))
        return chosen

    def muted(turn: str | None) -> bool:
        return bool(cut_turn and cut_turn[0] and turn == cut_turn[0])

    def enqueue(item: SpeechItem) -> None:
        nonlocal warned_truncation
        if muted(item.turn_id):
            # ADR-0017: a committed barge-in mutes the rest of that turn.
            return
        try:
            speech.put_nowait(item)
        except queue.Full:
            # ERR-AUD-005: drop the new sentence, never the oldest. Dropping the
            # oldest would leave a silence hole mid-answer while display_text
            # still contains that sentence; dropping the new one lets the answer
            # simply end where it fell behind, or carry on once the queue drains.
            # Either way the hole caps what may be reported as heard.
            ledger.mark_truncated(item)
            if not warned_truncation:
                _warn(f"speech queue is full ({speech.maxsize} sentences): dropping new sentences")
                warned_truncation = True

    def flush_pending(named_turn: str | None) -> None:
        """Speak what is left of the answer; the turn is over, so a period ends it."""
        nonlocal pending, consumed, first_delta
        rest, pending, first_delta = pending, "", False
        while (boundary := sentence_end(rest, final=True)) is not None:
            piece, rest = rest[: boundary + 1], rest[boundary + 1 :]
            consumed += len(piece)
            if piece.strip():
                enqueue(SpeechItem(named_turn, piece, consumed, language_for(named_turn, piece)))
        if rest.strip():
            consumed += len(rest)
            enqueue(SpeechItem(named_turn, rest, consumed, language_for(named_turn, rest)))

    while not stop.is_set():
        try:
            chunk = connection.recv(65536)
        except OSError:
            return
        if not chunk:
            return
        buffer += chunk
        while b"\n" in buffer:
            raw, buffer = buffer.split(b"\n", 1)
            if not raw.strip():
                continue
            try:
                event = json.loads(raw)
            except json.JSONDecodeError:
                continue
            kind = event.get("type")
            if kind in ("turn.start", "turn.end", "assistant.end", "job.report"):
                _dbg(f"event {kind} {event.get('reason') or ''}".rstrip())
            if kind == "turn.start":
                turn_id = event.get("turn_id")
                pending, consumed, shown = "", 0, ""
                if active_turn is not None:
                    active_turn[0] = turn_id
            elif kind == "turn.end":
                # A turn can end without `assistant.end` (a cancelled or
                # suspended answer). The deferred tail must not be lost: this is
                # the last chance to speak it.
                if pending.strip() and not muted(event.get("turn_id") or turn_id):
                    terminal.end(pending)
                flush_pending(event.get("turn_id") or turn_id)
                if cut_turn is not None and event.get("turn_id") == cut_turn[0]:
                    cut_turn[0] = None
                if active_turn is not None:
                    active_turn[0] = None
                if event.get("reason") != "suspended":
                    # A suspended turn is normal here: the answer arrives later as a report.
                    finished.set()
            elif kind == "narration":
                text = event.get("text") or ""
                if text.strip() and not muted(event.get("turn_id")):
                    terminal.line(f"mind › {text}")
                    if event.get("speakable", False):
                        # Narration is not part of any display_text: it never
                        # advances the cut point, so it carries no count.
                        enqueue(SpeechItem(event.get("turn_id"), text, None, language_for(event.get("turn_id"), text)))
            elif kind == "assistant.delta":
                # Speak sentence by sentence while the model is still writing:
                # waiting for the full answer is what made a reply feel slow.
                text = event.get("text") or ""
                delta_turn = event.get("turn_id") or turn_id
                if not muted(delta_turn) and not first_delta:
                    _dbg("first delta")
                    terminal.chunk("mind › ")
                    first_delta = True
                if not muted(delta_turn):
                    terminal.chunk(text)
                shown += text
                pending += text
                while (boundary := sentence_end(pending)) is not None:
                    sentence, pending = pending[: boundary + 1], pending[boundary + 1 :]
                    consumed += len(sentence)
                    if sentence.strip() and not muted(delta_turn):
                        enqueue(SpeechItem(delta_turn, sentence, consumed, language_for(delta_turn, sentence)))
            elif kind == "assistant.end":
                # The report turn prints its text through job.report instead, so
                # the answer is not shown twice.
                had_line = first_delta
                ended_turn = event.get("turn_id") or turn_id
                if not muted(ended_turn):
                    if pending.strip():
                        terminal.end(pending)
                    elif not pending:
                        terminal.end()
                    flush_pending(ended_turn)
                else:
                    pending, first_delta = "", False
                    if had_line:
                        # The answer line is open; close it without printing the
                        # tail that the user never heard.
                        terminal.end()
                display_text = event.get("display_text") or ""
                if not ended_turn:
                    continue
                if display_text.startswith(shown):
                    ledger.resolve(ended_turn, trusted=True)
                else:
                    # assistant.delta is the only droppable event on the bus: our
                    # character offset no longer maps onto display_text, so this
                    # turn gets no cut point at all.
                    ledger.resolve(ended_turn, trusted=False)
                    _warn(f"assistant.delta for {ended_turn} is not a prefix of display_text: no speech.report for it")
            elif kind == "job.report":
                text = event.get("text") or ""
                if text.strip() and not muted(event.get("turn_id") or turn_id):
                    terminal.line(f"mind › {text}")
                    # A report turn's text arrives only here, in one piece, and
                    # it is that turn's whole display_text.
                    report_turn = event.get("turn_id") or turn_id
                    enqueue(SpeechItem(report_turn, text, len(text), language_for(report_turn, text)))


def _close_stream(stream: list[Iterator[list[float]] | None]) -> None:
    """Close the TTS generator without letting its teardown end the thread.

    `tts_edge.stream` waits on its decoder in `finally`; closing it mid-clip can
    raise `TimeoutExpired`, and an uncaught one kills the speak thread for good.
    Safe to call twice and safe when the slot is already empty: the slot is
    cleared first, so a second call finds None.
    """
    generator, stream[0] = stream[0], None
    if generator is None:
        return
    _close_generator(generator)


def _close_generator(generator: Iterator[list[float]]) -> None:
    try:
        generator.close()
    except BaseException as exc:  # noqa: BLE001 - a teardown must not escape its thread
        _warn(f"closing the tts stream raised {type(exc).__name__}: {exc}")


def _close_stream_async(stream: list[Iterator[list[float]] | None]) -> None:
    """Close the TTS generator off the interrupt path.

    `tts_edge.stream` spends up to 12 s in teardown (`wait(10)` plus `join(2)`)
    before it returns. Run there, it delayed reopening the microphone and
    reporting the cut by the same amount, so the teardown moves to its own
    thread. The slot is emptied here, in the caller's thread, so the speak loop
    can start the next stream without racing this one.

    The thread is a daemon: Ctrl-C must not wait twelve seconds for a decoder
    that is being abandoned anyway. If the process exits first, the decoder sees
    EOF on its pipes and stops.
    """
    generator, stream[0] = stream[0], None
    if generator is None:
        return
    threading.Thread(target=_close_generator, args=(generator,), name="tts-close", daemon=True).start()


class _SpeakerSlot:
    """The live player, shared by the speak thread and the mute watchdog.

    The speak thread blocks inside the synthesizer for the first chunk of a
    sentence, and the audio already written keeps playing from `aplay` during
    that block. A handle in a local variable is invisible to anyone else, so the
    player lives here instead: one owner at a time, taken atomically.

    `mute` is idempotent and never blocks on a player it just took, so the
    watchdog and the interrupt path cannot abort the same process twice.
    """

    def __init__(self, backend: str = "auto", margin_ms: int = 0) -> None:
        self._lock = threading.Lock()
        self._speaker: Speaker | None = None
        self._cut = False
        self._backend = backend
        self._margin_ms = margin_ms

    def open(self, rate: int, device: str = "") -> Speaker:
        """The player at this rate, replacing one that speaks at another."""
        with self._lock:
            current = self._speaker
            if current is not None and current.rate == rate:
                return current
            self._speaker = None
        if current is not None:
            current.close(drain=True)
        player = _open_player(rate, device, player=self._backend, margin_ms=self._margin_ms)
        with self._lock:
            self._speaker = player
        return player

    def take(self) -> Speaker | None:
        with self._lock:
            player, self._speaker = self._speaker, None
        return player

    def discard(self, player: Speaker) -> None:
        """Drop a player that died, so the next sentence reopens the device.

        ERR-AUD-003: a player that stopped accepting audio is not reused. Left in
        the slot, `open()` would hand the same dead process to every sentence and
        the rest of the session would be silent.
        """
        with self._lock:
            if self._speaker is not player:
                return
            self._speaker = None
        try:
            player.abort()
            player.close(drain=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            _warn(f"could not stop the player cleanly: {exc}")

    def mute(self, *, playing: bool) -> bool:
        """Abort and close the live player. Returns whether there was one.

        `playing` records whether audio was still buffered at this moment. The
        interrupt handler can run after the gate's own deadline has passed, so
        the kill itself is the only reliable trace that a sentence was cut.

        The player is taken out of the slot, so nothing will close it later: it
        is closed here. `abort()` is terminal (ADR-0023), and a miniaudio device
        would otherwise keep pulling silence until the cyclic GC got to it.
        """
        player = self.take()
        if player is None:
            return False
        if playing:
            with self._lock:
                self._cut = True
        try:
            player.abort()
            player.close(drain=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            _warn(f"could not stop the player cleanly: {exc}")
        return True

    def take_cut(self) -> bool:
        """Whether a mute cut audio since the last check; clears it."""
        with self._lock:
            cut, self._cut = self._cut, False
        return cut

    def close(self) -> None:
        player = self.take()
        if player is not None:
            player.close(drain=True)


def _write(
    player: Speaker,
    samples: list[float],
    cancel: threading.Event,
    pause: threading.Event | None = None,
) -> int:
    """Write, counting a player killed mid-clip as a cancelled write."""
    try:
        return player.write(samples, cancel=cancel, pause=pause)
    except (OSError, ValueError) as exc:
        # The watchdog aborts the player between two slices, so the pipe can be
        # closed under the writer: that is the mute path, not a crash.
        _dbg(f"player write stopped: {type(exc).__name__}: {exc}")
        return 0


def _handle_interrupt(
    *,
    speaker: Speaker | None,
    gate: PlaybackGate | None,
    stages: "_StageQueues",
    interrupt: threading.Event,
    ledger: PlaybackLedger,
    reference: ReferenceBuffer | None = None,
    turn_id: str | None = None,
    muted_mid_clip: bool = False,
    aec: EchoCanceller | None = None,
    pause: threading.Event | None = None,
) -> None:
    """Stop playback now. The only place that clears `interrupt`.

    The order is load-bearing. The epoch moves first: queue clearing has a race
    (the synthesizer can push the clip in its hand just after the clear), and
    the epoch is what makes "anything synthesized from now on" stale. Aborting
    the player is what silences the room — on Linux `aplay` dies with its
    buffer, on macOS the queued audio is dropped and the device stops — so it
    comes next; the gate, the queues
    and `idle` follow, because they are what reopens the microphone and tells
    the user it is their turn; the report comes next, while the cut point is
    still the current one. Only then is the flag cleared.

    The TTS generator is not closed here: it belongs to the synthesizer thread
    now, and closing a generator another thread is iterating raises. That thread
    sees `interrupt` and the epoch, and closes it in its own thread.

    `speaker` is whatever `_SpeakerSlot.take()` returned, so None means the mute
    watchdog already aborted and closed it: there is nothing left to stop.
    """
    audio_cut = muted_mid_clip or (gate is not None and gate.active)
    stages.commit()
    if speaker is not None:
        # Abort is terminal: take it out of service entirely, or a miniaudio
        # device keeps pulling silence until the GC reclaims it.
        try:
            speaker.abort()
            speaker.close(drain=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            _warn(f"could not stop the player cleanly: {exc}")
    if gate is not None:
        gate.release()
    if reference is not None:
        reference.clear()
    # Playback is over here too, so the canceller must not carry the cut clip's
    # tail into the next answer.
    _idle_canceller(aec)
    stages.drain()
    if audio_cut and turn_id:
        # What the user actually heard is settled here; the capture thread,
        # which owns the socket, sends it on its next frame.
        ledger.request(turn_id, REPORT_BARGE_IN)
    if pause is not None:
        # A pause that ended in a commit must not outlive it: the next answer
        # would never start writing.
        pause.clear()
    interrupt.clear()


@dataclass
class Clip:
    """One item being synthesized: a header plus the chunks as they arrive.

    The header is immutable. The chunks are what lets playback start on the
    first one instead of waiting for the whole sentence, while the trimmer still
    gets to see the end of the stream before it releases the tail.
    """

    item: SpeechItem
    text: str
    rate: int
    epoch: int
    chunks: "queue.Queue[list[float] | None]"
    aborted: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)
    produced: int = 0
    failed: bool = False
    last_progress: float = 0.0


class _StageQueues:
    """The two queues and the one fact two threads share: what is still owed.

    `idle` used to mean "the speech queue is empty". With synthesis and playback
    in separate threads that is no longer the same thing as "this answer is
    done": an item can sit in the synthesizer's hand with both queues empty, and
    a `truncated` report sent then costs the turn its cut point. The debt below
    is counted per epoch, so a barge-in can forget everything at once and a
    stale `finish()` from a cut clip cannot decrement a newer item.
    """

    def __init__(self, speech: "queue.Queue[SpeechItem]", idle: threading.Event) -> None:
        self.speech = speech
        self.ready: "queue.Queue[Clip]" = queue.Queue(maxsize=READY_DEPTH)
        self.idle = idle
        self._lock = threading.Lock()
        self._owed: dict[int, int] = {}
        self._epoch = 0

    @property
    def epoch(self) -> int:
        return self._epoch

    def commit(self) -> None:
        """A barge-in: anything synthesized from now on belongs to a dead turn."""
        with self._lock:
            self._epoch += 1

    def take(self, timeout: float) -> tuple[SpeechItem, int]:
        """Pop one sentence and count it owed in the same breath.

        Counting after a bare `get()` left a window where the player could see
        `owed == 0` with both queues empty and set `idle` while the synthesizer
        was already holding the item. Raises `queue.Empty` like `Queue.get`.
        """
        with self._lock:
            try:
                item = self.speech.get_nowait()
            except queue.Empty:
                item = None
            if item is not None:
                self._owed[self._epoch] = self._owed.get(self._epoch, 0) + 1
                self.idle.clear()
                return item, self._epoch
        item = self.speech.get(timeout=timeout)
        # Stamped at dequeue, not at enqueue: `drain()` empties the queue, so an
        # item still here belongs to the epoch it is read in. The one window
        # where a pre-cut item survives `drain()` is inside `_handle_interrupt()`
        # between `commit()` and `drain()`; `interrupt` is still set throughout,
        # and the caller drops whatever comes out of `take()` while it is.
        with self._lock:
            key = self._epoch
            self._owed[key] = self._owed.get(key, 0) + 1
            self.idle.clear()
            return item, key

    def finish(self, epoch: int | None = None) -> None:
        """One owed item is done, played or dropped. Unknown epochs are ignored."""
        with self._lock:
            key = self._epoch if epoch is None else epoch
            if key in self._owed:
                self._owed[key] -= 1
                if self._owed[key] <= 0:
                    del self._owed[key]
            owed = sum(self._owed.values())
            if owed == 0 and self.speech.empty() and self.ready.empty():
                # Inside the lock: a `take()` that ran between the decision and
                # the set() would leave the flag true with an item on the way.
                self.idle.set()

    def drain(self) -> None:
        """Interrupt: nothing is owed any more; the epoch already moved.

        Both queues are emptied and the debt is forgotten with them. The
        synthesizer may still hold an item and the player a clip; their later
        `finish()` calls name an older epoch and change nothing.
        """
        while True:
            try:
                clip = self.ready.get_nowait()
            except queue.Empty:
                break
            # Nobody will read its chunks now; tell the worker to stop.
            clip.aborted.set()
        while True:
            try:
                self.speech.get_nowait()
            except queue.Empty:
                break
        with self._lock:
            self._owed.clear()
            self.idle.set()


def _put_chunk(
    clip: Clip,
    samples: list[float],
    *,
    stages: _StageQueues,
    stop: threading.Event,
    interrupt: threading.Event,
) -> bool:
    """Hand one chunk to the player; False means the clip is stale or stopping."""
    while not stop.is_set() and not clip.aborted.is_set():
        if interrupt.is_set() or stages.epoch != clip.epoch:
            return False
        try:
            clip.chunks.put(samples, timeout=SPEECH_GET_TIMEOUT_S)
            clip.produced += len(samples)
            clip.last_progress = time.monotonic()
            return True
        except queue.Full:
            # The player is behind, not the service: holding a chunk counts as
            # progress, or a paused player would look like a stalled engine.
            clip.last_progress = time.monotonic()
            continue
    return False


def _close_own_stream(
    slot: list[Iterator[list[float]] | None],
    clip: Clip,
    interrupt: threading.Event,
    stages: _StageQueues,
) -> None:
    """Close the generator in the thread that owns it, or hand it off.

    `tts_edge` must not be closed from another thread while it is iterating,
    and its teardown can take twelve seconds. A cut clip's generator is handed
    to its own thread so the next sentence never waits for it.
    """
    if slot[0] is None:
        return
    if clip.aborted.is_set() or interrupt.is_set() or stages.epoch != clip.epoch:
        _close_stream_async(slot)
        return
    try:
        slot[0].close()
        slot[0] = None
    except BaseException as exc:  # noqa: BLE001 - a teardown must not escape its thread
        _warn(f"closing the tts stream raised {type(exc).__name__}: {exc}")
        _close_stream_async(slot)


def _trim_into(
    clip: Clip,
    trimmer: SilenceTrimmer,
    chunks,
    *,
    stages: _StageQueues,
    stop: threading.Event,
    interrupt: threading.Event,
) -> None:
    for chunk in chunks:
        if clip.aborted.is_set() or interrupt.is_set() or stages.epoch != clip.epoch:
            return
        trimmed = trimmer.feed(chunk)
        if trimmed and not _put_chunk(clip, trimmed, stages=stages, stop=stop, interrupt=interrupt):
            return


def _put_end_marker(
    clip: Clip,
    stop: threading.Event,
    interrupt: threading.Event,
    stages: _StageQueues,
) -> None:
    """The end marker must not be lost to a full queue, or the player waits forever.

    The queue is full exactly when the player is behind, which is also when the
    stream ends; a single `put` with a timeout would drop the marker and leave
    the player looping on an empty queue with nothing to tell it the clip is
    over. A stale clip has nobody to tell: it is abandoned instead of waiting
    for a reader that `drain()` already threw away.
    """
    while not stop.is_set() and not clip.aborted.is_set():
        if interrupt.is_set() or stages.epoch != clip.epoch:
            clip.aborted.set()
            return
        try:
            clip.chunks.put(None, timeout=SPEECH_GET_TIMEOUT_S)
            return
        except queue.Full:
            continue


def _finish_clip(
    clip: Clip,
    trimmer: SilenceTrimmer,
    ledger: PlaybackLedger,
    *,
    stages: _StageQueues,
    stop: threading.Event,
    interrupt: threading.Event,
) -> None:
    tail = trimmer.finish()
    if tail:
        _put_chunk(clip, tail, stages=stages, stop=stop, interrupt=interrupt)
    if clip.produced == 0 and not clip.aborted.is_set():
        # All silence, or a failed synthesis: the item was never spoken.
        ledger.mark_truncated(clip.item)
        if not clip.failed:
            clip.failed = True
            _warn(f"{ERR_AUD_008} nothing speakable in {len(clip.text)} characters")
    _put_end_marker(clip, stop, interrupt, stages)
    clip.done.set()


def _synth_worker(
    cfg,
    tts,
    clip: Clip,
    stages: _StageQueues,
    ledger: PlaybackLedger,
    stop: threading.Event,
    interrupt: threading.Event,
) -> None:
    """Stream one item into its clip. The supervisor owns the deadline."""
    lead_ms, tail_ms = getattr(tts, "padding_ms", NO_PADDING)
    trimmer = SilenceTrimmer(rate=clip.rate, lead_ms=lead_ms, tail_ms=tail_ms)
    slot: list[Iterator[list[float]] | None] = [None]
    try:
        slot[0] = tts.stream(clip.text, language=clip.item.language, speed=cfg.audio.tts_speed)
        _trim_into(clip, trimmer, slot[0], stages=stages, stop=stop, interrupt=interrupt)
        if not clip.aborted.is_set() and not interrupt.is_set() and stages.epoch == clip.epoch:
            _finish_clip(clip, trimmer, ledger, stages=stages, stop=stop, interrupt=interrupt)
            return
    except Exception as exc:  # noqa: BLE001 - one bad sentence must not end the voice
        clip.failed = True
        # Even a partial clip is a hole: the sentence was not spoken in full,
        # so the model must not be told it was.
        ledger.mark_truncated(clip.item)
        _warn(f"{ERR_AUD_008} synthesis failed: {type(exc).__name__}: {exc}")
    finally:
        _close_own_stream(slot, clip, interrupt, stages)
    # A cut clip still needs its end marker, or the player waits forever.
    _put_end_marker(clip, stop, interrupt, stages)
    clip.done.set()


def _offer_clip(
    stages: _StageQueues,
    clip: Clip,
    *,
    stop: threading.Event,
    interrupt: threading.Event,
) -> bool:
    while not stop.is_set():
        if interrupt.is_set() or stages.epoch != clip.epoch:
            return False
        try:
            stages.ready.put(clip, timeout=SPEECH_GET_TIMEOUT_S)
            return True
        except queue.Full:
            continue
    return False


def _hold_while_capturing(
    capture_active: threading.Event | None,
    interrupt: threading.Event,
    stop: threading.Event,
    warned: list[bool],
) -> bool:
    """ADR-0015: do not start a sentence while the user is speaking.

    Returns False when the hold was abandoned because of an interrupt or stop.
    `warned` is the session's one-shot flag: a stuck capture state is warned
    about once, and the next hold starts its own clock without warning again.
    """
    if capture_active is None or not capture_active.is_set():
        warned[0] = False
        return True
    held_at = time.monotonic()
    while capture_active.is_set() and not interrupt.is_set() and not stop.is_set():
        if time.monotonic() - held_at >= CAPTURE_HOLD_MAX_S:
            # The capture side may have lost the edge. Silence is the cheaper
            # failure here only up to a point, so speak anyway.
            if not warned[0]:
                _warn(f"still capturing after {CAPTURE_HOLD_MAX_S:.0f}s; speaking anyway")
                warned[0] = True
            return True
        time.sleep(WATCHDOG_TICK_S)
    if not capture_active.is_set():
        # Recovered: a later stuck episode deserves its own warning.
        warned[0] = False
    return not interrupt.is_set() and not stop.is_set()


def _synthesize_whole(
    cfg,
    tts,
    item: SpeechItem,
    speakable: str,
    epoch: int,
    stages: _StageQueues,
    ledger: PlaybackLedger,
    stop: threading.Event,
    interrupt: threading.Event,
) -> bool:
    """Non-streaming engines: the clip's rate is only known after the call."""
    try:
        spoken = tts.synthesize(
            speakable,
            language=item.language,
            speaker=cfg.audio.tts_speaker,
            speed=cfg.audio.tts_speed,
        )
    except Exception as exc:  # noqa: BLE001 - one bad sentence must not end the voice
        _warn(f"{ERR_AUD_008} synthesis failed: {type(exc).__name__}: {exc}")
        ledger.mark_truncated(item)
        stages.finish(epoch)
        return False
    clip = Clip(
        item=item,
        text=speakable,
        rate=spoken.sample_rate,
        epoch=epoch,
        chunks=queue.Queue(maxsize=CHUNK_QUEUE_DEPTH),
    )
    if not _offer_clip(stages, clip, stop=stop, interrupt=interrupt):
        stages.finish(epoch)
        return False
    lead_ms, tail_ms = getattr(tts, "padding_ms", NO_PADDING)
    trimmer = SilenceTrimmer(rate=clip.rate, lead_ms=lead_ms, tail_ms=tail_ms)
    _trim_into(clip, trimmer, [list(spoken.samples)], stages=stages, stop=stop, interrupt=interrupt)
    if clip.aborted.is_set() or interrupt.is_set() or stages.epoch != clip.epoch:
        _put_end_marker(clip, stop, interrupt, stages)
        return True
    _finish_clip(clip, trimmer, ledger, stages=stages, stop=stop, interrupt=interrupt)
    return True


def _synth_loop(
    cfg,
    stages: _StageQueues,
    stop: threading.Event,
    interrupt: threading.Event,
    capture_active: threading.Event | None,
    ledger: PlaybackLedger,
) -> None:
    """Everything that happens before the player: sanitize, hold, synthesize."""
    tts = _tts(cfg)
    started_at = time.monotonic()
    # Kokoro builds its engine on the first call (~1.5 s). Do that now, while the
    # user is still talking, instead of when the first reply is ready.
    # Warm the languages the session may speak (ADR-0020): Kokoro builds one
    # engine per language, and a cold engine costs ~1.5 s on the first reply.
    for warm_language in dict.fromkeys((DEFAULT_LANGUAGE, _language_for(cfg.audio.voice_policy, ""))):
        try:
            tts.synthesize("ok", language=warm_language)
        except Exception as exc:  # noqa: BLE001 - a warmup failure must not stop the voice
            _warn(f"warmup failed for {warm_language!r}: {type(exc).__name__}: {exc}")
    _dbg(f"tts warmed up in {time.monotonic()-started_at:.2f}s")
    deadline_s = cfg.audio.tts_timeout_ms / 1000
    hold_warned = [False]

    while not stop.is_set():
        try:
            item, epoch = stages.take(SPEECH_GET_TIMEOUT_S)
        except queue.Empty:
            continue
        if interrupt.is_set() or epoch != stages.epoch:
            # A barge-in crossed the take: this item belongs to the cut turn.
            stages.finish(epoch)
            continue
        try:
            speakable, truncated = sanitize_with_truncation(item.text)
        except Exception as exc:  # noqa: BLE001 - one bad sentence must not end the voice
            _warn(f"could not sanitize a sentence; dropped: {type(exc).__name__}: {exc}")
            ledger.mark_truncated(item)
            stages.finish(epoch)
            continue
        if not speakable:
            stages.finish(epoch)
            continue
        if truncated:
            # The cap dropped the tail of this sentence: report the hole where
            # it was cut, so the model does not believe it said all of it
            # (REQ-VOICE-019) and the part it did say still counts as heard.
            # Sanitizing is not length-preserving (numbers are spelled out,
            # links and code are substituted), so no offset inside the sanitized
            # string maps back onto display_text. Report the sentence start: it
            # is always at or before the cut, which is the safe direction.
            ledger.mark_truncated(item)
        if not _hold_while_capturing(capture_active, interrupt, stop, hold_warned):
            stages.finish(epoch)
            continue
        if not hasattr(tts, "stream"):
            # A non-streaming engine cannot start before the whole clip exists,
            # and its sample rate is only known after the call. Keep the old
            # shape: synthesize here, then hand the player a finished clip.
            if not _synthesize_whole(
                cfg, tts, item, speakable, epoch, stages, ledger, stop, interrupt
            ):
                continue
            continue
        clip = Clip(
            item=item,
            text=speakable,
            rate=getattr(tts, "stream_rate", CONVERT_RATE),
            epoch=epoch,
            chunks=queue.Queue(maxsize=CHUNK_QUEUE_DEPTH),
        )
        if not _offer_clip(stages, clip, stop=stop, interrupt=interrupt):
            stages.finish(epoch)
            continue
        _dbg(f"speak queued: {item.text[:48]!r}")
        worker = threading.Thread(
            target=_synth_worker,
            args=(cfg, tts, clip, stages, ledger, stop, interrupt),
            name="tts-clip",
            daemon=True,
        )
        clip.last_progress = time.monotonic()
        worker.start()
        # The deadline measures the service, not the sink. Waiting on `done`
        # with the full timeout would fire on a healthy clip whenever playback
        # is paused behind a full chunk queue (the pause path, a slow player).
        while not clip.done.wait(timeout=SPEECH_GET_TIMEOUT_S):
            if stop.is_set():
                break
            if time.monotonic() - clip.last_progress < deadline_s:
                continue
            # A stalled service must not hold the microphone shut for the rest
            # of the session (REQ-SYS-010): abandon this clip, keep the stage.
            clip.aborted.set()
            _warn(f"{ERR_AUD_008} synthesis stalled for {cfg.audio.tts_timeout_ms} ms; sentence dropped")
            ledger.mark_truncated(item)
            break


def _speak_loop(
    cfg,
    speech: "queue.Queue[SpeechItem]",
    stop: threading.Event,
    idle: threading.Event,
    out: Path | None = None,
    reference: ReferenceBuffer | None = None,
    far_active: threading.Event | None = None,
    interrupt: threading.Event | None = None,
    active_turn: list[str | None] | None = None,
    ledger: PlaybackLedger | None = None,
    aec_fault: threading.Event | None = None,
    aec: EchoCanceller | None = None,
    pause: threading.Event | None = None,
    capture_active: threading.Event | None = None,
) -> None:
    from .wavfile import write_wav

    index = 0
    players = _SpeakerSlot(cfg.audio.player, cfg.audio.playback_margin_ms)
    gate = (
        PlaybackGate(far_active, margin_s=cfg.audio.playback_margin_ms / 1000)
        if far_active is not None
        else None
    )
    cancel = interrupt if interrupt is not None else threading.Event()
    ledger = ledger if ledger is not None else PlaybackLedger()
    stages = _StageQueues(speech, idle)
    playing_turn: str | None = None
    underrun_warned = [False]
    threading.Thread(
        target=_synth_loop,
        args=(cfg, stages, stop, cancel, capture_active, ledger),
        name="tts-synth",
        daemon=True,
    ).start()

    def stop_playback() -> None:
        """The single interrupt entry point; it also owns clearing the flag."""
        _handle_interrupt(
            speaker=players.take(),
            gate=gate,
            stages=stages,
            interrupt=cancel,
            ledger=ledger,
            reference=reference,
            turn_id=playing_turn,
            muted_mid_clip=players.take_cut(),
            aec=aec,
            pause=pause,
        )

    held = False

    def watch_playback() -> None:
        nonlocal held
        while not stop.is_set():
            if pause is not None and gate is not None:
                if pause.is_set() and not held:
                    gate.hold()
                    held = True
                elif not pause.is_set() and held:
                    gate.resume()
                    held = False
            if cancel.is_set() and players.mute(playing=gate is not None and gate.active):
                # The player can sit with the previous sentence still playing
                # while the synthesizer is busy with the next one. Silence is
                # needed now, not when that call returns. Muting is all this
                # does: the flag, the queues and the ledger stay with
                # `_handle_interrupt`.
                _dbg("barge-in: muted the player while the synthesizer was busy")
            if gate is not None and gate.tick() and out is None:
                if reference is not None:
                    # Playback drained: nothing in the buffer is still ahead of
                    # the microphone, and the next answer starts a new timeline.
                    reference.clear()
                # The capture side only calls the canceller while we are
                # talking, so this is the reset that actually runs: it still
                # holds up to one frame of the answer that just ended.
                _idle_canceller(aec)
                turn_active = bool(active_turn and active_turn[0])
                _dbg(f"playback finished, mic reopens (turn_active={turn_active})")
                if should_cue_turn(turn_active=turn_active, pending_speech=not idle.is_set()):
                    _cue(CUE_YOUR_TURN)
            time.sleep(WATCHDOG_TICK_S)

    threading.Thread(target=watch_playback, daemon=True).start()
    while not stop.is_set():
        try:
            clip = stages.ready.get(timeout=SPEECH_GET_TIMEOUT_S)
        except queue.Empty:
            # The most common barge-in lands while the last sentence is still in
            # the player and the queues are already empty: the timeout branch
            # has to act, not just loop.
            if cancel.is_set():
                stop_playback()
            continue
        if cancel.is_set() or clip.epoch != stages.epoch:
            stages.finish(clip.epoch)
            continue
        item = clip.item
        if item.turn_id is not None:
            # The ledger must know the turn before a cut can be reported for it.
            # Not earlier: `begin()` clears the previous turn's lingering cut
            # point, and that turn may still be audible.
            ledger.begin(item.turn_id)
            playing_turn = item.turn_id
        gate_reported = False
        failed_player: Speaker | None = None
        was_playing = gate is not None and gate.active
        ended_at: float | None = None
        written = 0
        spoken: list[float] = []
        player = None
        if out is None:
            try:
                player = players.open(clip.rate, cfg.audio.output_device)
            except (OSError, config_module.ConfigError, subprocess.TimeoutExpired) as exc:
                # ERR-AUD-001: the device could not be opened at all. Drop this
                # sentence and keep the thread alive; the next one retries.
                _warn(
                    f"{ERR_AUD_001} could not open the {select_backend(cfg.audio.player)} "
                    f"output device {cfg.audio.output_device or 'default'}: {exc}"
                )
                stages.finish(clip.epoch)
                continue
        while True:
            try:
                chunk = clip.chunks.get(timeout=SPEECH_GET_TIMEOUT_S)
            except queue.Empty:
                if cancel.is_set():
                    # A barge-in landed while the synthesizer was between
                    # chunks: this clip is cut, and `stop_playback()` cleared the
                    # flag, so the clip itself has to remember.
                    stop_playback()
                    clip.aborted.set()
                    break
                # The producer sets `done` once it has pushed everything it has,
                # marker included; an empty queue after that is the end of the
                # clip, not a reason to wait for a marker that was never queued.
                if stop.is_set() or clip.aborted.is_set() or (clip.done.is_set() and clip.chunks.empty()):
                    break
                continue
            if chunk is None:
                break
            if cancel.is_set():
                clip.aborted.set()
                break
            # A barge-in moves the epoch; this clip is stale from that moment,
            # even though it is already in the player's hand.
            if clip.epoch != stages.epoch or clip.aborted.is_set():
                clip.aborted.set()
                break
            if out is not None:
                spoken.extend(chunk)
                written += len(chunk)
                continue
            if reference is not None and not reference.push(chunk, clip.rate) and aec_fault is not None:
                aec_fault.set()
            if gate is not None:
                # Mark before writing: a blocking write would otherwise push the
                # estimate past the real end of the clip.
                ended_at = gate.mark(len(chunk) / clip.rate)
                if not gate_reported:
                    _dbg(f"audio queued (device playing={was_playing})")
                    gate_reported = True
            count = _write(player, chunk, cancel, pause)
            written += count
            if player is not None and player.take_underrun() and not underrun_warned[0]:
                # ERR-AUD-009: the device starved once and the port padded
                # silence. The player stays; only the first one is worth a warning.
                underrun_warned[0] = True
                _warn(ERR_AUD_009 + " playback starved; padded the gap with silence")
            if player is not None and player.error is not None:
                # ERR-AUD-003: the device is gone. The rest of this sentence is
                # dropped, not replayed, and the next one reopens the device.
                failed_player = player
                clip.aborted.set()
                break
            if count < len(chunk):
                # A short write is a cancel or a mute, never a dead device: the
                # port reports device loss through `error` alone.
                clip.aborted.set()
                break
        if out is not None and spoken and not clip.aborted.is_set() and clip.epoch == stages.epoch:
            path = out.with_name(f"{out.stem}-{index}{out.suffix or '.wav'}")
            write_wav(path, spoken, clip.rate)
            terminal.line(f"spoke -> {path}", err=True)
            index += 1
        if cancel.is_set():
            stop_playback()
            stages.finish(clip.epoch)
            continue
        if failed_player is not None:
            # ERR-AUD-003: do not claim the sentence was heard, do not replay
            # it, and do not hand the dead player to the next sentence.
            _warn(
                ERR_AUD_003
                + f" the player lost its device ({failed_player.error}); the rest of the sentence was dropped"
            )
            players.discard(failed_player)
        elif ended_at is not None and item.cum_chars is not None and written:
            ledger.record(item.turn_id, cum_chars=item.cum_chars, end_monotonic=ended_at)
        _dbg(f"tts streamed {written / clip.rate:.2f}s audio for {item.text[:32]!r}")
        stages.finish(clip.epoch)
    players.close()

if __name__ == "__main__":
    raise SystemExit(main())
