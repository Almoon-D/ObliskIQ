"""The witness: a small process beside the service that looks at it once a minute and writes down
what it saw (DECISIONS D257).

A service that is killed, or that hangs, cannot say so, and a machine that is then switched off
leaves the same trace as one switched off under a healthy service: a last heartbeat and nothing
after it. The witness is what differs. It goes on looking for as long as the machine is on, so its
file says whether the service was still there when the machine went. Its looks are counted in the
time the machine was running (the monotonic clock stands still while it sleeps).

It is the service's child in a session of its own: what closes the service's terminal does not
close it. In a container it ends with the service, so a start judges what the last one left before
anything else (``attendance.close_left``), while the boot is still the same one. It ends when the
service stops it, or when a newer witness writes the same file. It holds no secret (its environment
is emptied), no lock and no connection, and decides nothing: the next start of the service reads the
file (``orchestration/attendance.py``).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import contextlib
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Final

from ..util.timeutil import parse_stamp, utc_stamp

#: Seconds between looks.
LOOK_SECONDS: Final = 60.0
#: Looks in a row that must find the service gone: a machine going off may end it a moment before
#: it ends the witness.
GONE_LOOKS: Final = 2
#: The kernel's id of this boot: a new one each time the machine (or its virtual machine) starts.
BOOT_ID: Final = Path("/proc/sys/kernel/random/boot_id")
#: The id where the kernel gives none: every start then reads as the same boot, so a service that
#: ended unasked is never excused by a restart nobody can show.
UNKNOWN_BOOT: Final = "unknown"
#: What the witness keeps of the service's environment: how to find Python, and no secret.
KEPT_ENVIRONMENT: Final = ("PATH", "PYTHONPATH")
#: Seconds the service waits for the witness to end.
STOP_SECONDS: Final = 5.0


def boot_id(path: Path = BOOT_ID) -> str:
    try:
        return path.read_text(encoding="ascii").strip() or UNKNOWN_BOOT
    except OSError, ValueError:
        return UNKNOWN_BOOT


@dataclass(frozen=True, slots=True)
class Seen:
    """The witness's last look: in which boot, how many looks in a row found the service gone, and
    for how long of a running machine no heartbeat had come."""

    at: datetime
    boot: str
    gone: int
    silent_seconds: float


def _read(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def read_witness(path: Path) -> Seen | None:
    """What the last witness wrote; ``None`` when there is nothing whole to read."""
    data = _read(path)
    at = parse_stamp(str(data.get("at", "")))
    try:
        return (
            None
            if at is None
            else Seen(at, str(data["boot"]), int(data["gone"]), float(data["silent_seconds"]))
        )
    except KeyError, TypeError, ValueError:
        return None


def _write(path: Path, payload: dict[str, Any]) -> None:
    """Rewrite the file whole: a machine cut off at any moment leaves the last look or this one."""
    staging = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    with staging.open("w", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, sort_keys=True))
        handle.flush()
        os.fsync(handle.fileno())
    staging.replace(path)


def _changed_at(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def watch(state: Path, heartbeat: Path, *, service: int, look_seconds: float) -> None:
    """Look at the process ``service`` and at its heartbeat file until a newer witness writes
    ``state``. A look that cannot be written is tried again at the next one."""
    boot, began = boot_id(), time.time()
    gone, silent = 0, 0.0
    beat, last = _changed_at(heartbeat), time.monotonic()
    while True:
        now, changed = time.monotonic(), _changed_at(heartbeat)
        silent = 0.0 if changed != beat else silent + now - last
        beat, last = changed, now
        gone = 0 if os.getppid() == service else gone + 1
        other = _read(state)
        if other.get("witness") != os.getpid() and float(other.get("began", 0)) > began:
            return
        with contextlib.suppress(OSError):
            _write(
                state,
                {
                    "at": utc_stamp(),
                    "began": began,
                    "boot": boot,
                    "gone": gone,
                    "silent_seconds": silent,
                    "witness": os.getpid(),
                },
            )
        time.sleep(look_seconds)


class Witness:
    """The service's handle on its witness."""

    def __init__(self, state: Path, heartbeat: Path, *, look_seconds: float = LOOK_SECONDS) -> None:
        self._state = state
        self._heartbeat = heartbeat
        self._look_seconds = look_seconds
        self._process: subprocess.Popen[bytes] | None = None

    def read(self) -> Seen | None:
        return read_witness(self._state)

    def start(self) -> None:
        """Start looking at this process."""
        self._process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                __name__,
                str(self._state.resolve()),
                str(self._heartbeat.resolve()),
                str(os.getpid()),
                str(self._look_seconds),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            cwd="/",
            env={name: os.environ[name] for name in KEPT_ENVIRONMENT if name in os.environ},
        )

    def stop(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        process.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=STOP_SECONDS)


if __name__ == "__main__":
    _, _state, _heartbeat, _service, _look = sys.argv
    watch(Path(_state), Path(_heartbeat), service=int(_service), look_seconds=float(_look))
