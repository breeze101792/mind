"""The ALSA backend: one long-lived `aplay` process behind the playback port.

Stopping the writer is how a tentative barge-in pauses playback, so what sits in
the pipe is the delay between "stop" and silence at the speaker. The default
pipe holds about two seconds of 24 kHz mono, far too much; 4 KiB is about 85 ms,
plus the player's own 150 ms buffer. `F_SETPIPE_SZ` is Linux-only and may be
refused; playback then keeps the old, slower pause.
"""

from __future__ import annotations

import fcntl
import logging
import subprocess
import threading

from .player import BYTES_PER_S16_SAMPLE, DeviceInfo, write_slices

SPEAKER_PIPE_BYTES = 4096
SPEAKER_BUFFER_US = 150_000
SPEAKER_PERIOD_US = 25_000
ABORT_TIMEOUT_S = 5
DRAIN_TIMEOUT_S = 10
DEVICE_LIST_TIMEOUT_S = 5
# The ALSA name that means "whatever the system default is".
ALSA_DEFAULT_NAME = "default"


class Speaker:
    """One long-lived playback process instead of one per sentence.

    Spawning `aplay` per chunk leaves a gap of tens to hundreds of milliseconds
    between sentences, which is heard as choppiness even when the synthesis is
    continuous.
    """

    def __init__(self, rate: int, device: str = "") -> None:
        command = [
            "aplay", "-q",
            "--buffer-time", str(SPEAKER_BUFFER_US),
            "--period-time", str(SPEAKER_PERIOD_US),
            "-f", "S16_LE", "-r", str(rate), "-c", "1", "-t", "raw",
        ]
        if device:
            command[1:1] = ["-D", device]
        self._process = subprocess.Popen(command, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self._rate = rate
        self._error: OSError | None = None
        _cap_pipe(self._process.stdin)

    @property
    def rate(self) -> int:
        return self._rate

    @property
    def lag_ms(self) -> float:
        """Pipe plus the player's own buffer: written but not yet heard."""
        pipe_ms = SPEAKER_PIPE_BYTES / (BYTES_PER_S16_SAMPLE * self._rate) * 1000
        return pipe_ms + SPEAKER_BUFFER_US / 1000

    @property
    def error(self) -> OSError | None:
        return self._error

    def take_underrun(self) -> bool:
        """`aplay` blocks instead of starving, so there is no underrun to report."""
        return False

    def write(
        self,
        samples: list[float],
        *,
        cancel: threading.Event | None = None,
        pause: threading.Event | None = None,
    ) -> int:
        """Write in 20 ms slices and return how many samples actually went out.

        A whole-sentence write blocks for seconds, so the interrupt flag was
        only ever seen after the sentence had been spoken. Slicing bounds that
        to one slice: the caller calls `abort()` once this returns early.
        """
        if self._process.stdin is None:
            return 0
        try:
            return write_slices(
                self._process.stdin, samples, self._rate, cancel=cancel, pause=pause
            )
        except OSError as exc:
            # The pipe closes when `aplay` exits or `abort()` kills it; that is
            # the device failure the caller reads back through `error`.
            self._error = exc
            raise

    def abort(self) -> None:
        """Stop mid-sentence: used when the user starts talking over us."""
        if self._process.poll() is None:
            self._process.kill()
        if self._process.stdin is not None:
            try:
                self._process.stdin.close()
            except OSError:
                pass
        self._process.wait(timeout=ABORT_TIMEOUT_S)

    def close(self, drain: bool = True) -> None:
        """Close the player; `drain` lets `aplay` finish what it was given."""
        if not drain and self._process.poll() is None:
            self._process.kill()
        if self._process.stdin is not None:
            try:
                self._process.stdin.close()
            except OSError:
                pass
        self._process.wait(timeout=DRAIN_TIMEOUT_S)


def _cap_pipe(stream) -> None:
    """Shrink the OS pipe so stopping the writer is heard within ~250 ms."""
    if stream is None:
        return
    try:
        fcntl.fcntl(stream.fileno(), fcntl.F_SETPIPE_SZ, SPEAKER_PIPE_BYTES)
    except (AttributeError, OSError) as exc:
        logging.getLogger(__name__).warning(
            "could not cap the playback pipe (%s); pausing playback will be slow", exc
        )


def list_devices() -> tuple[list[DeviceInfo], list[DeviceInfo]]:
    """ALSA PCMs from `aplay -L` and `arecord -L`; the selector is the PCM name.

    The listing is a read-only query and never opens a device. `default` is the
    system default by definition, not by position.
    """
    return (
        _alsa_pcms(["aplay", "-L"], "output"),
        _alsa_pcms(["arecord", "-L"], "input"),
    )


def _alsa_pcms(command: list[str], kind: str) -> list[DeviceInfo]:
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=DEVICE_LIST_TIMEOUT_S
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logging.getLogger(__name__).warning("%s is unavailable: %s", command[0], exc)
        return []
    # `aplay -L` prints a PCM name at column zero and its description indented.
    names = [line.strip() for line in result.stdout.splitlines() if line and not line[:1].isspace()]
    return [
        DeviceInfo(kind=kind, index=index, name=name, default=name == ALSA_DEFAULT_NAME, selector=name)
        for index, name in enumerate(names)
    ]
