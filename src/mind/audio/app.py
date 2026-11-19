"""Voice frontend: microphone in, speech out, daemon in between."""

from __future__ import annotations

import argparse
import json
import os
import queue
import socket
import time
import sys
import threading
from urllib.parse import urlparse
from pathlib import Path

from ..core import config as config_module
from .aec import EchoCanceller, ReferenceBuffer, apply_to_chunk
from .supervisor import ManagedEngine, Supervisor
from .tts_edge import CONVERT_RATE
from .devices import Speaker, microphone_frames, play, wav_frames
from .pipeline import Utterance, VoicePipeline
from .sanitize import sanitize_for_speech
from .vad import EnergyVad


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

    transcribe = sub.add_parser("transcribe", help="run streaming ASR over a wav file")
    transcribe.add_argument("wav", type=Path, help="audio file to recognise")

    listen = sub.add_parser("listen", help="VAD plus ASR over a wav file, one line per utterance")
    listen.add_argument("wav", type=Path, help="audio file to split into utterances")
    listen.add_argument("--realtime", action="store_true", help="pace playback like a live microphone")

    calibrate = sub.add_parser("calibrate", help="measure this room and write .mind/calibration.toml")
    calibrate.add_argument("--yes", action="store_true", help="required: plays audio through the speakers")
    calibrate.add_argument("--dry-run", action="store_true", help="measure and report without writing calibration.toml")

    compare = sub.add_parser("compare", help="synthesize the same sentences with each engine")
    compare.add_argument("--out", type=Path, default=Path("/tmp/opencode/tts-compare"), help="directory for the wav files")
    compare.add_argument("--engines", default="", help="comma separated engine names; default: every registered engine")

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
    try:
        cfg = config_module.load(args.config)
    except config_module.ConfigError as exc:
        print(f"{exc.code} {exc.field}: {exc.reason}", file=sys.stderr)
        return 4
    if not cfg.audio.enabled and args.command != "say":
        print("audio is disabled in mind.toml: set [audio] enabled = true", file=sys.stderr)
        return 4

    if args.command == "say":
        return _say(cfg, args)
    if args.command == "transcribe":
        return _transcribe(cfg, args.wav)
    if args.command == "listen":
        return _listen(cfg, args.wav, args.realtime)
    if args.command == "calibrate":
        return _calibrate(cfg, yes=args.yes, dry_run=args.dry_run)
    if args.command == "compare":
        return _compare(cfg, args.out, args.engines)
    return _session(cfg, args.wav, args.out, headphones=getattr(args, "headphones", False))


def _tts(cfg):
    from .engines import create_tts

    return create_tts(cfg)


def _asr(cfg):
    from .engines import create_asr

    return create_asr(cfg)


def _say(cfg, args) -> int:
    from .wavfile import duration_s, rms, write_wav

    spoken = _tts(cfg).synthesize(args.text, speed=args.speed)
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
        on_partial=lambda text: print(f"\r… {text}", end="", file=sys.stderr),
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
            print(utter.text)
    if pipeline.capturing:
        tail = pipeline.finish()
        if tail.text:
            count += 1
            print(tail.text)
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
                spoken = engine.synthesize(sentence, speaker=cfg.audio.tts_speaker, speed=cfg.audio.tts_speed)
            except Exception as exc:
                print(f"{name} {number}: failed ({exc})", file=sys.stderr)
                continue
            elapsed = time.monotonic() - started
            path = out / f"{name}-{number}.wav"
            write_wav(path, spoken.samples, spoken.sample_rate)
            print(f"{name} {number}: {elapsed:.2f}s synth, {spoken.duration_s:.2f}s audio -> {path}")
            index += 1
    return 0 if index else 1


def _calibrate(cfg, *, yes: bool, dry_run: bool) -> int:
    from .calibrate import PLAYBACK_RATE, build_stimulus, run_measurements, write
    from .devices import Speaker

    if not yes:
        print("This plays audio through the speakers twice (~6 s). Re-run with --yes.", file=sys.stderr)
        return 2
    out_dir = cfg.data_dir / "calibration"
    stimulus = build_stimulus(_tts(cfg), out_dir)
    calibration = run_measurements(
        stimulus=stimulus,
        out_dir=out_dir,
        open_speaker=lambda: Speaker(PLAYBACK_RATE, device=cfg.audio.output_device),
    )
    print(f"noise floor : {calibration.noise_floor_rms:.5f}")
    print(f"speech level: {calibration.speech_level_rms:.5f}")
    print(f"echo delay  : {calibration.delay_ms} ms")
    print(f"echo ERLE   : {calibration.echo_erle_db:.1f} dB")
    print(f"vad threshold: {calibration.vad_threshold}")
    print(f"barge-in mode: {calibration.barge_in}")
    print(f"playback buffer: {calibration.playback_buffer_ms / 1000:.2f} s")
    if dry_run:
        return 0
    path = write(calibration, cfg.data_dir)
    print(f"wrote {path}")
    return 0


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
    return supervisor


def headphones_mode(cfg):
    """Headphones mean the microphone cannot hear the speaker: listen while talking."""
    from dataclasses import replace as _replace

    return _replace(cfg, barge_in="aec", audio=_replace(cfg.audio, aec=False))


def _session(cfg, wav: Path | None = None, out: Path | None = None, *, headphones: bool = False) -> int:
    _dbg(
        f"config: barge_in={cfg.barge_in} vad={cfg.audio.vad_threshold:.4f} "
        f"aec_delay_ms={cfg.audio.aec_delay_ms} margin_ms={cfg.audio.playback_margin_ms} "
        f"trigger={cfg.audio.trigger}"
    )
    if headphones:
        cfg = headphones_mode(cfg)
        print("headphones mode: you can interrupt while I speak", file=sys.stderr)
    supervisor = _supervise(cfg)
    if wav is None and supervisor.managed:
        print(CUE_STARTING, file=sys.stderr, flush=True)
    supervisor.start_all()
    _dbg(f"engines started ({supervisor.managed} managed)")
    try:
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.connect(str(cfg.socket_path))
    except OSError:
        print("daemon is not running. start it in another terminal:\n  uv run mind daemon", file=sys.stderr)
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
    speech: "queue.Queue[str]" = queue.Queue()
    stop = threading.Event()
    interrupt = threading.Event()
    active_turn: list[str | None] = [None]
    reference = ReferenceBuffer()
    far_active = threading.Event()
    finished = threading.Event()
    idle = threading.Event()
    idle.set()
    threading.Thread(target=_read_events, args=(connection, speech, stop, finished, active_turn), daemon=True).start()
    threading.Thread(
        target=_speak_loop,
        args=(cfg, speech, stop, idle, out, reference, far_active, interrupt, active_turn),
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
        global PARTIAL_LINE_OPEN
        sys.stderr.write(f"\r… {text}")
        sys.stderr.flush()
        PARTIAL_LINE_OPEN = True

    pipeline = VoicePipeline(
        vad=vad,
        asr=_asr(cfg),
        on_partial=_partial,
        on_speech_start=_speech_started,
        trigger=cfg.audio.trigger,
        pre_roll_ms=cfg.audio.pre_roll_ms,
        tail_pad_ms=cfg.audio.tail_pad_ms,
        frame_ms=cfg.audio.frame_ms,
        end_silence_ms=cfg.audio.end_silence_ms,
        vad_threshold=cfg.audio.vad_threshold,
    )
    if wav is not None:
        stream = wav_frames(wav, vad.frame_samples, realtime=False, rate=cfg.audio.sample_rate)
    else:
        stream = microphone_frames(
            rate=cfg.audio.sample_rate,
            frame_samples=vad.frame_samples,
            device=cfg.audio.input_device,
        )
    aec = EchoCanceller(sample_rate=cfg.audio.sample_rate, delay_ms=cfg.audio.aec_delay_ms) if cfg.audio.aec else None
    speech_ms = 0
    ready = False
    try:
        for chunk in stream:
            if not ready:
                # The device opens on the first frame, so this is the honest
                # moment to say the microphone is live.
                if wav is None:
                    _cue(CUE_READY)
                _dbg("first frame captured")
                ready = True
            loud = sum(sample * sample for sample in chunk) / max(len(chunk), 1) > cfg.audio.vad_threshold ** 2
            speech_ms = speech_ms + cfg.audio.frame_ms if loud else 0
            if should_interrupt(far_active=far_active.is_set(), barge_in=cfg.barge_in, speech_ms=speech_ms):
                interrupt.set()
                speech_ms = 0
                if active_turn[0]:
                    try:
                        connection.sendall(
                            (json.dumps({"type": "turn.cancel", "id": "audio", "turn_id": active_turn[0]}) + "\n").encode()
                        )
                    except OSError:
                        pass
            if far_active.is_set() and cfg.barge_in == "half-duplex":
                # While we are speaking, captured audio is our own voice: AEC
                # attenuates it by a couple of dB on speech, which is not enough
                # for the VAD. Calibration decides whether we may listen anyway.
                reference.read(len(chunk))
                continue
            if aec is not None:
                chunk = apply_to_chunk(aec, chunk, reference, far_active)
            utter = pipeline.feed(chunk)
            if utter is not None and utter.text:
                _dbg(
                    f"utterance after {(time.monotonic() - speech_onset[0]) if speech_onset[0] else 0.0:.2f}s "
                    f"(includes {cfg.audio.end_silence_ms} ms hangover), {len(utter.text)} chars, "
                    f"partials={len(utter.partials)}, playback_active={far_active.is_set()}"
                )
                _send_input(connection, utter)
        if pipeline.capturing:
            utter = pipeline.finish()
            if utter.text:
                _send_input(connection, utter)
        if wav is not None:
            finished.wait(timeout=cfg.llm.request_timeout_ms / 1000)
            _drain(speech, idle, timeout_s=90)
    except KeyboardInterrupt:
        if pipeline.capturing:
            utter = pipeline.finish()
            if utter.text:
                _send_input(connection, utter)
    finally:
        stop.set()
        connection.close()
        supervisor.stop_all()
    return 0


def _drain(speech: "queue.Queue[str]", idle: threading.Event, *, timeout_s: float) -> None:
    import time

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if speech.empty() and idle.is_set():
            return
        time.sleep(0.1)


def _send_input(connection: socket.socket, utter: Utterance) -> None:
    global PARTIAL_LINE_OPEN
    # Partials already streamed on this line; erase it so the finished sentence
    # appears once instead of looking like the same speech was printed twice.
    if PARTIAL_LINE_OPEN:
        sys.stderr.write("\n")
        PARTIAL_LINE_OPEN = False
    if sys.stdout.isatty():
        sys.stdout.write("\r\033[K")
    print(f"you › {utter.text}", flush=True)
    connection.sendall(
        (json.dumps({"type": "input.text", "id": "audio", "text": utter.text, "source": "voice"}) + "\n").encode()
    )


PLAYBACK_MARGIN_S = 0.2
BARGE_IN_SPEECH_MS = 200
DEBUG = bool(os.environ.get("MIND_AUDIO_DEBUG"))
PARTIAL_LINE_OPEN = False
CUE_STARTING = "starting voice engine..."
CUE_READY = "listening - talk now (Ctrl-C to quit)"
CUE_YOUR_TURN = "listening - your turn"
CLEAR_LINE = "\r\033[K"


def should_interrupt(*, far_active: bool, barge_in: str, speech_ms: int) -> bool:
    """The user talking over us is only actionable when we are allowed to listen."""
    return far_active and barge_in != "half-duplex" and speech_ms >= BARGE_IN_SPEECH_MS


def should_cue_turn(*, turn_active: bool, pending_speech: bool) -> bool:
    """Say "your turn" when playback ends, before the user starts guessing.

    In half-duplex the microphone is closed for the whole answer, so the only
    moment the user learns it is open again is this cue. An ack clip also ends
    its playback while the answer is still being produced; that is not the
    user's turn, and cuing there would invite an interruption mid-answer.
    """
    return not turn_active and not pending_speech


def _dbg(message: str) -> None:
    global PARTIAL_LINE_OPEN
    if not DEBUG:
        return
    now = time.time()
    stamp = time.strftime("%H:%M:%S", time.localtime(now)) + f".{int(now % 1 * 1000):03d}"
    if PARTIAL_LINE_OPEN:
        # Never erase: stdout may be mid-line on the same terminal, and erasing
        # what another stream wrote is what scrambled the log.
        sys.stderr.write("\n")
        PARTIAL_LINE_OPEN = False
    print(f"[{stamp}] {message}", file=sys.stderr, flush=True)


def _cue(text: str) -> None:
    if sys.stdout.isatty():
        sys.stdout.write(CLEAR_LINE)
    print(text, flush=True)


class PlaybackGate:
    """Keeps the microphone closed until the queued audio has actually played.

    Writing a chunk to the player returns immediately; the sound lasts for the
    chunk's duration. Clearing the gate at write time is what let the assistant
    hear itself, so the gate owns the end time instead of the writer.
    """

    def __init__(self, active: threading.Event, *, margin_s: float = PLAYBACK_MARGIN_S) -> None:
        self._active = active
        self._until = 0.0
        self._margin_s = margin_s

    @property
    def active(self) -> bool:
        return self._active.is_set()

    @property
    def pending_s(self) -> float:
        """Audio written but not yet played, in seconds."""
        return max(0.0, self._until - time.monotonic())

    def mark(self, duration_s: float) -> None:
        """Queue a clip: playback is FIFO, so durations add up.

        `max(now + duration)` was wrong as soon as two clips were queued while
        the first was still playing: it opened the microphone before the second
        clip had been heard, and the tail of every answer was captured.

        The margin is not added here: streaming synthesis marks every chunk, so
        a per-chunk margin kept the microphone closed for 0.2 s times the chunk
        count — ten seconds of dead air after a long answer.
        """
        start = max(self._until, time.monotonic())
        self._until = start + duration_s
        self._active.set()

    def release(self) -> None:
        """Open the microphone now, regardless of queued audio."""
        self._until = 0.0
        self._active.clear()

    def tick(self) -> bool:
        deadline = self._until + self._margin_s
        if self._active.is_set() and time.monotonic() >= deadline:
            self._active.clear()
            return True
        return False


def _sentence_end(text: str) -> int | None:
    """Split at sentence ends only, never at commas.

    Every fragment costs a fresh synthesis round trip, and the first packet of
    each takes about a second; splitting a sentence at its commas would add
    more waiting than it removes. Speech starts when the first sentence is
    complete.
    """
    for index, char in enumerate(text):
        if char in "。！？.!?\n":
            return index
    return None


def _read_events(
    connection: socket.socket,
    speech: "queue.Queue[str]",
    stop: threading.Event,
    finished: threading.Event,
    active_turn: list[str | None] | None = None,
) -> None:
    buffer = b""
    pending = ["", ""]
    while not stop.is_set():
        try:
            chunk = connection.recv(65536)
        except OSError:
            return
        if not chunk:
            return
        buffer += chunk
        while b"\n" in buffer:
            line, buffer = buffer.split(b"\n", 1)
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            kind = event.get("type")
            if kind in ("turn.start", "turn.end", "assistant.end", "job.report"):
                _dbg(f"event {kind} {event.get('reason') or ''}".rstrip())
            if kind == "turn.start" and active_turn is not None:
                active_turn[0] = event.get("turn_id")
            elif kind == "turn.end" and active_turn is not None:
                active_turn[0] = None
            if kind == "narration":
                text = event.get("text") or ""
                if text.strip():
                    print(f"mind › {text}", flush=True)
                    if event.get("speakable", False):
                        speech.put(text)
            elif kind == "assistant.delta":
                # Speak sentence by sentence while the model is still writing:
                # waiting for the full answer is what made a reply feel slow.
                if not pending[1]:
                    _dbg("first delta")
                    print("mind › ", end="", flush=True)
                    pending[1] = "1"
                print(event.get("text", ""), end="", flush=True)
                pending[0] += event.get("text", "")
                while (boundary := _sentence_end(pending[0])) is not None:
                    sentence, pending[0] = pending[0][: boundary + 1], pending[0][boundary + 1 :]
                    if sentence.strip():
                        speech.put(sentence)
            elif kind == "assistant.end":
                # The report turn prints its text through job.report instead, so
                # the answer is not shown twice.
                rest, pending[0], pending[1] = pending[0], "", ""
                if rest.strip():
                    print(rest, flush=True)
                    speech.put(rest)
                elif not rest:
                    print(flush=True)
                if event.get("kind") == "report":
                    continue
            elif kind == "job.report":
                text = event.get("text") or ""
                if text.strip():
                    print(f"mind › {text}", flush=True)
                    speech.put(text)
            elif kind == "turn.end" and event.get("reason") != "suspended":
                # A suspended turn is normal here: the answer arrives later as a report.
                finished.set()


def _speak_loop(
    cfg,
    speech: "queue.Queue[str]",
    stop: threading.Event,
    idle: threading.Event,
    out: Path | None = None,
    reference: ReferenceBuffer | None = None,
    far_active: threading.Event | None = None,
    interrupt: threading.Event | None = None,
    active_turn: list[str | None] | None = None,
) -> None:
    from .wavfile import write_wav

    t=time.monotonic(); tts = _tts(cfg)
    # Kokoro builds its engine on the first call (~1.5 s). Do that now, while the
    # user is still talking, instead of when the first reply is ready.
    tts.synthesize("ok")
    _dbg(f"tts warmed up in {time.monotonic()-t:.2f}s")
    index = 0
    speaker: Speaker | None = None
    gate = (
        PlaybackGate(far_active, margin_s=cfg.audio.playback_margin_ms / 1000)
        if far_active is not None
        else None
    )

    def watch_playback() -> None:
        while not stop.is_set():
            if gate is not None and gate.tick() and out is None:
                turn_active = bool(active_turn and active_turn[0])
                _dbg(f"playback finished, mic reopens (turn_active={turn_active})")
                if should_cue_turn(turn_active=turn_active, pending_speech=not idle.is_set()):
                    _cue(CUE_YOUR_TURN)
            time.sleep(0.05)

    threading.Thread(target=watch_playback, daemon=True).start()
    while not stop.is_set():
        try:
            text = speech.get(timeout=0.5)
        except queue.Empty:
            continue
        if interrupt is not None and interrupt.is_set():
            # The user talked over us: drop the rest and stop the player.
            interrupt.clear()
            if speaker is not None:
                speaker.abort()
                speaker = None
            if gate is not None:
                gate.release()
            while not speech.empty():
                speech.get_nowait()
            idle.set()
            continue
        _dbg(f"speak queued: {text[:48]!r}")
        speakable = sanitize_for_speech(text)
        if not speakable:
            idle.set()
            continue
        idle.clear()
        queued_at = time.monotonic()
        if hasattr(tts, "stream") and out is None:
            # Engines that can stream start playing after the first chunk; the
            # gate is marked per chunk so the microphone stays closed for the
            # whole clip without waiting for it to finish downloading.
            streamed: list[float] = []
            speaker_rate = None
            gate_reported = False
            was_playing = gate is not None and gate.active
            for chunk in tts.stream(speakable, speed=cfg.audio.tts_speed):
                if speaker is None:
                    speaker = Speaker(CONVERT_RATE, device=cfg.audio.output_device)
                    speaker_rate = CONVERT_RATE
                if gate is not None:
                    # Mark before writing: a blocking write would otherwise push
                    # the estimate past the real end of the clip.
                    gate.mark(len(chunk) / (speaker_rate or CONVERT_RATE))
                    if not gate_reported:
                        # The device is already speaking when a second clip is
                        # queued behind the first; saying "playback starts" there
                        # was wrong and made the log look scrambled.
                        _dbg(f"audio queued (device playing={was_playing})")
                        gate_reported = True
                speaker.write(chunk)
                streamed.extend(chunk)
            synth_s = time.monotonic() - queued_at
            _dbg(
                f"tts streamed {synth_s:.2f}s for {len(streamed) / CONVERT_RATE:.2f}s audio"
                + (f", queue ends in {gate.pending_s:.2f}s" if gate is not None else "")
            )
            if reference is not None:
                reference.push(streamed)
            if speech.empty():
                idle.set()
            continue
        spoken = tts.synthesize(speakable, speaker=cfg.audio.tts_speaker, speed=cfg.audio.tts_speed)
        synth_s = time.monotonic() - queued_at
        _dbg(f"tts synth={synth_s:.2f}s audio={spoken.duration_s:.2f}s")
        if out is not None:
            path = out.with_name(f"{out.stem}-{index}{out.suffix or '.wav'}")
            write_wav(path, spoken.samples, spoken.sample_rate)
            print(f"spoke -> {path}", file=sys.stderr)
            index += 1
        else:
            if reference is not None:
                reference.push(spoken.samples)
            if speaker is None or speaker.rate != spoken.sample_rate:
                if speaker is not None:
                    speaker.close()
                speaker = Speaker(spoken.sample_rate, device=cfg.audio.output_device)
            if gate is not None:
                # Before the write: this one blocks for the whole clip.
                gate.mark(spoken.duration_s)
                _dbg(
                    f"audio queued {spoken.duration_s:.2f}s "
                    f"(device playing={gate.active}, queue ends in {gate.pending_s:.2f}s)"
                )
            speaker.write(spoken.samples)
        if speech.empty():
            idle.set()
    if speaker is not None:
        speaker.close()


if __name__ == "__main__":
    raise SystemExit(main())
