"""The playback port: one contract, one implementation per platform (ADR-0023).

The port owns only "get the samples to the device". The timeline, the reference
buffer, the ledger and the cut point stay on the playback side, so replacing the
backend does not change the order `trim -> reference.push -> gate.mark -> write`.

The contract, in full:

- `write` blocks until the device accepts the samples and returns how many this
  call accepted. A short write is just a smaller number; a dead device is
  `error`, never the count.
- `pause` does not consume: the queue stays as it is and the next `write`
  continues at the same sample.
- `abort` is terminal. It clears the queue, silences the device, and unblocks a
  `write` that is running; the caller closes the player afterwards and opens a
  new one rather than writing to it again.
- `close(drain=True)` plays what the device already holds, bounded by
  `lag_ms + the player's margin`; `close(drain=False)` stops now. A rate change
  and the end of a session drain; a barge-in aborts.
- `take_underrun()` reports ERR-AUD-009 once per call: a slice had to be padded
  with silence. That is not device loss and must not discard the player.
"""

from __future__ import annotations

import array
import sys
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, BinaryIO, Protocol

from ..core import config as config_module
from ..core.config import PLAYER_ALSA, PLAYER_AUTO

WRITE_SLICE_MS = 20
PAUSE_POLL_S = 0.005
# S16_LE mono, the only format either backend writes.
BYTES_PER_S16_SAMPLE = 2


@dataclass(frozen=True)
class DeviceInfo:
    """One device the active backend can open, as `mind-audio devices` prints it."""

    kind: str
    index: int
    name: str
    default: bool
    selector: Any = None


class Speaker(Protocol):
    """A playback device as the playback side sees it."""

    def write(
        self,
        samples: list[float],
        *,
        cancel: threading.Event | None = None,
        pause: threading.Event | None = None,
    ) -> int:
        """Block until accepted; return how many samples this call accepted."""
        ...

    def abort(self) -> None:
        """Clear the queue, silence the device, and unblock a running `write`.

        Terminal: the player is closed after this, never written to again.
        """
        ...

    def close(self, drain: bool = True) -> None:
        """Close the device; `drain` plays what is already queued first."""
        ...

    @property
    def rate(self) -> int:
        """Playback sample rate."""
        ...

    @property
    def lag_ms(self) -> float:
        """Accepted but not yet heard: the queue plus the device buffer."""
        ...

    @property
    def error(self) -> Exception | None:
        """The failure that lost the device, or None while it is healthy."""
        ...

    def take_underrun(self) -> bool:
        """Whether a slice had to be padded with silence since the last call (ERR-AUD-009)."""
        ...


def write_slice_samples(rate: int) -> int:
    """How many samples one cancellable write slice holds at this rate."""
    return max(1, int(rate * WRITE_SLICE_MS / 1000))


def write_slices(
    sink: BinaryIO,
    samples: list[float],
    rate: int,
    *,
    cancel: threading.Event | None = None,
    pause: threading.Event | None = None,
) -> int:
    """Write in 20 ms slices, standing still at a boundary while `pause` is set.

    Pausing instead of killing the player is what makes a false barge-in
    recoverable: the queued audio stays queued and the loop resumes at the next
    slice, so the sentence continues where it stopped rather than being
    repeated. `cancel` still wins: it is the committed interrupt.
    """
    step = write_slice_samples(rate)
    written = 0
    for index in range(0, len(samples), step):
        if cancel is not None and cancel.is_set():
            break
        while pause is not None and pause.is_set():
            if cancel is not None and cancel.is_set():
                return written
            time.sleep(PAUSE_POLL_S)
        piece = samples[index : index + step]
        sink.write(_encode(piece))
        sink.flush()
        written += len(piece)
    return written


def open_speaker(
    rate: int, *, device: str = "", player: str = PLAYER_AUTO, margin_ms: int = 0
) -> Speaker:
    """Open the playback device behind the port, or refuse loudly.

    `auto` is miniaudio on macOS and `aplay` on Linux. A named backend that this
    platform does not have is a configuration error, never a silent fallback
    (ERR-CFG-004). `margin_ms` is the slack `close(drain=True)` allows on top of
    `lag_ms`.
    """
    backend = select_backend(player)
    if backend == PLAYER_ALSA:
        from .player_alsa import Speaker as AlsaSpeaker

        return AlsaSpeaker(rate, device=device)
    from .player_miniaudio import Speaker as MiniaudioSpeaker

    return MiniaudioSpeaker(rate, device=device, margin_ms=margin_ms)


def list_devices(player: str = PLAYER_AUTO) -> tuple[Sequence[DeviceInfo], Sequence[DeviceInfo]]:
    """Outputs and inputs of the active backend, read-only (ADR-0023)."""
    backend = select_backend(player)
    if backend == PLAYER_ALSA:
        from .player_alsa import list_devices as alsa_devices

        return alsa_devices()
    from .player_miniaudio import list_devices as miniaudio_devices

    return miniaudio_devices()


def select_backend(player: str) -> str:
    """Resolve `auto` and enforce this platform's backend, in the one place that decides."""
    return config_module.resolve_player(player)


def _encode(samples: list[float]) -> bytes:
    values = array.array("h", (max(-32768, min(32767, int(sample * 32767))) for sample in samples))
    if sys.byteorder == "big":
        values.byteswap()
    return values.tobytes()
