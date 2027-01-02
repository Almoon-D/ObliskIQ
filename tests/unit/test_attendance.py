"""The service's attendance: its stretches in the store, how one that nobody closed is judged, and
the witness that looks at the service (DECISIONS D257).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import asyncio
import contextlib
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from obliskiq.config import ObliskConfig
from obliskiq.errors import StoreError
from obliskiq.orchestration import witness as watching
from obliskiq.orchestration.attendance import Attendance, close_left, how_it_ended
from obliskiq.orchestration.clock import SystemClock
from obliskiq.orchestration.witness import Seen, Witness, boot_id, read_witness, watch
from obliskiq.store import Store, open_database
from obliskiq.store import stretches as repo
from obliskiq.store.stretches import Ending, Stretch
from obliskiq.store.worker import StoreWorker

NOW = datetime(2027, 1, 12, 9, tzinfo=UTC)
SILENT = timedelta(minutes=30)
MINUTE = timedelta(minutes=1)


# ── the stretches ──


def test_a_stretch_is_extended_ended_once_and_kept(store: Store) -> None:
    assert repo.latest_stretch(store) is None
    opened = repo.begin_stretch(store, at=NOW, version="1", boot="b")
    assert repo.latest_stretch(store) == opened
    repo.see_stretch(store, opened.stretch_id, at=NOW + 5 * MINUTE)
    repo.see_stretch(store, opened.stretch_id, at=NOW + MINUTE)  # never shortened
    with pytest.raises(StoreError):
        repo.begin_stretch(store, at=NOW, version="1", boot="b")
    with pytest.raises(sqlite3.IntegrityError, match="keeps its start"):
        store.execute("UPDATE service_stretches SET began_at = seen_at")
    repo.end_stretch(store, opened.stretch_id, cause=Ending.OFF, detail="it went off")
    (ended,) = repo.stretches(store, since=NOW, as_of=NOW)
    assert repo.latest_stretch(store) == ended
    assert (ended.seen_at, ended.cause, ended.detail) == (
        NOW + 5 * MINUTE,
        Ending.OFF,
        "it went off",
    )
    repo.see_stretch(store, opened.stretch_id, at=NOW + 9 * MINUTE)  # a beat that lost the race
    assert repo.stretches(store, since=NOW, as_of=NOW) == [ended]
    with pytest.raises(StoreError, match="ended does not change"):
        repo.end_stretch(store, opened.stretch_id, cause=Ending.STOPPED, detail="x")
    with pytest.raises(sqlite3.IntegrityError, match="keeps every stretch"):
        store.execute("DELETE FROM service_stretches")


def test_the_stretches_of_a_period_are_those_that_reach_it(store: Store) -> None:
    for n, cause in enumerate((Ending.STOPPED, Ending.DIED)):
        at = NOW + n * timedelta(days=1)
        opened = repo.begin_stretch(store, at=at, version="1", boot="b")
        repo.end_stretch(store, opened.stretch_id, cause=cause, detail="d", at=at + 60 * MINUTE)
    causes = [s.cause for s in repo.stretches(store, since=NOW, as_of=NOW + timedelta(days=2))]
    assert causes == [Ending.STOPPED, Ending.DIED]
    late = repo.stretches(store, since=NOW + 61 * MINUTE, as_of=NOW + timedelta(days=2))
    assert [s.cause for s in late] == [Ending.DIED]
    assert len(repo.stretches(store, since=NOW, as_of=NOW + MINUTE)) == 1


# ── a stretch nobody closed ──

LEFT = Stretch(1, NOW - 60 * MINUTE, NOW, "1", "then", None, None)
ALIVE = Seen(NOW + MINUTE, "then", 0, 20.0)


@pytest.mark.parametrize(
    ("boot", "seen", "ending"),
    [
        ("now", ALIVE, Ending.OFF),  # the machine went off under a live service
        ("now", Seen(NOW + MINUTE, "then", 1, 20.0), Ending.OFF),  # one look may be the shutdown
        ("now", Seen(NOW - MINUTE, "then", 0, 20.0), Ending.OFF),  # the last look, a little before
        ("now", Seen(NOW + MINUTE, "then", 2, 20.0), Ending.DIED),  # dead and the machine still on
        ("now", Seen(NOW + 60 * MINUTE, "then", 0, 3000.0), Ending.HUNG),  # alive and mute
        ("now", None, Ending.DIED),  # nobody looked: not shown to be the machine
        ("now", Seen(NOW - 10 * MINUTE, "then", 0, 20.0), Ending.DIED),  # the witness had gone
        ("now", Seen(NOW + MINUTE, "before", 0, 20.0), Ending.DIED),  # a witness of another boot
        ("then", ALIVE, Ending.DIED),  # the machine never went off
        ("then", None, Ending.DIED),
        ("then", Seen(NOW + 60 * MINUTE, "then", 0, 3000.0), Ending.HUNG),  # killed once it hung
    ],
)
def test_what_nobody_can_show_is_the_bot_s_fault(
    boot: str, seen: Seen | None, ending: Ending
) -> None:
    found, detail = how_it_ended(LEFT, boot=boot, seen=seen, silent_after=SILENT)
    assert found is ending
    assert detail


# ── the attendance of a running service ──


class Hands:
    """A clock moved by hand, with the machine running or not."""

    def __init__(self) -> None:
        self.at = NOW
        self.awake = 0.0

    def now(self) -> datetime:
        return self.at

    def awake_seconds(self) -> float:
        return self.awake

    async def sleep_until(self, moment: datetime, stop: asyncio.Event) -> None:
        raise NotImplementedError

    def on(self, minutes: int) -> None:
        self.at += minutes * MINUTE
        self.awake += minutes * 60

    def off(self, minutes: int) -> None:
        self.at += minutes * MINUTE


class Watched(Witness):
    """A witness that looks at nothing and says what it is given."""

    def __init__(self, seen: Seen | None = None, *, refuses: bool = False) -> None:
        super().__init__(Path("s"), Path("h"))
        self.seen = seen
        self.refuses = refuses
        self.calls: list[str] = []

    def read(self) -> Seen | None:
        return self.seen

    def start(self) -> None:
        self.calls.append("start")
        if self.refuses:
            raise OSError("no more processes")

    def stop(self) -> None:
        self.calls.append("stop")


@pytest.fixture
async def worker(tmp_path: Path) -> AsyncIterator[StoreWorker]:
    path = tmp_path / "o.db"
    opened = StoreWorker(lambda: open_database(path, busy_timeout_ms=1000, synchronous="NORMAL"))
    yield opened
    await opened.aclose()


async def kept(worker: StoreWorker) -> list[tuple[Ending | None, datetime]]:
    found = await worker.run(
        repo.stretches, since=NOW - timedelta(days=9), as_of=NOW + timedelta(days=9)
    )
    return [(s.cause, s.seen_at) for s in found]


def attending(worker: StoreWorker, clock: Hands, witness: Witness | None) -> Attendance:
    return Attendance(worker, clock=clock, silent_after=SILENT, witness=witness)


async def test_heartbeats_extend_the_stretch_and_a_stop_ends_it_at_once(
    worker: StoreWorker,
) -> None:
    clock, witness = Hands(), Watched()
    mine = attending(worker, clock, witness)
    assert await mine.begin() is None
    clock.on(5)
    assert await mine.beat() is None
    assert await kept(worker) == [(None, NOW + 5 * MINUTE)]
    clock.on(1)
    stop = asyncio.Event()
    asked = asyncio.create_task(mine.until_asked(stop))
    stop.set()
    await asked
    assert await kept(worker) == [(Ending.STOPPED, NOW + 6 * MINUTE)]
    clock.on(50)  # the job in hand finishes: its heartbeat and the service's end change nothing
    assert await mine.beat() is None
    await mine.end(Ending.STOPPED, "asked to stop")
    await mine.leave()
    assert await kept(worker) == [(Ending.STOPPED, NOW + 6 * MINUTE)]
    assert witness.calls == ["start", "stop"]


@pytest.mark.parametrize(
    ("awake", "cause"), [(0, Ending.ASLEEP), (20, Ending.ASLEEP), (31, Ending.HUNG)]
)
async def test_a_long_silence_is_sleep_only_if_the_machine_stood_still(
    worker: StoreWorker, awake: int, cause: Ending
) -> None:
    clock = Hands()
    mine = attending(worker, clock, None)
    await mine.begin()
    clock.on(5)
    await mine.beat()
    clock.on(awake)
    clock.off(120 - awake)
    fell = await mine.beat()
    assert (fell is not None) is (cause is Ending.HUNG)
    assert await kept(worker) == [(cause, NOW + 5 * MINUTE), (None, NOW + 125 * MINUTE)]


async def test_the_next_start_judges_what_a_dead_process_left(worker: StoreWorker) -> None:
    clock = Hands()
    await attending(worker, clock, None).begin()
    clock.on(60)
    gone = Seen(clock.at, boot_id(), 5, 3000.0)
    fell = await attending(worker, clock, Watched(gone)).begin()
    assert fell is not None
    assert (fell.cause, fell.seen_at) == (Ending.DIED, NOW)
    assert await kept(worker) == [(Ending.DIED, NOW), (None, NOW + 60 * MINUTE)]


async def test_a_machine_that_went_off_is_no_fall(
    worker: StoreWorker, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Hands()
    monkeypatch.setattr("obliskiq.orchestration.attendance.boot_id", lambda: "before")
    await attending(worker, clock, None).begin()
    clock.off(600)
    monkeypatch.setattr("obliskiq.orchestration.attendance.boot_id", lambda: "after")
    seen = Seen(NOW + MINUTE, "before", 0, 60.0)
    assert await attending(worker, clock, Watched(seen)).begin() is None
    assert await kept(worker) == [(Ending.OFF, NOW), (None, NOW + 600 * MINUTE)]


async def test_a_fall_is_told_once_by_the_first_start_that_gets_as_far(
    worker: StoreWorker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bot falls, its next start writes it down and fails at the broker's login, and the
    owner restarts the machine: it still reads as a fall."""
    clock = Hands()
    await attending(worker, clock, None).begin()
    seen = Seen(NOW, boot_id(), 0, 20.0)  # a container's witness ends with the service
    written = await worker.run(close_left, seen=seen, silent_after=SILENT)
    assert written is not None
    assert written.cause is Ending.DIED
    monkeypatch.setattr("obliskiq.orchestration.attendance.boot_id", lambda: "after")
    fell = await attending(worker, clock, Watched(seen)).begin()
    assert fell == written
    found = await worker.run(repo.latest_stretch)
    assert found is not None
    await worker.run(repo.end_stretch, found.stretch_id, cause=Ending.STOPPED, detail="asked")
    assert await attending(worker, clock, Watched(seen)).begin() is None


async def test_the_service_runs_without_a_witness_that_cannot_start(worker: StoreWorker) -> None:
    assert await attending(worker, Hands(), Watched(refuses=True)).begin() is None
    assert await kept(worker) == [(None, NOW)]


async def test_the_system_clock_counts_a_running_machine() -> None:
    clock = SystemClock()
    first = clock.awake_seconds()
    await asyncio.sleep(0.01)
    assert clock.awake_seconds() > first


def test_a_bot_that_beats_in_time_is_never_taken_for_a_missing_one(
    shipped_settings: ObliskConfig,
) -> None:
    raw = shipped_settings.model_dump(mode="python")
    raw["runtime"]["silent_after_minutes"] = raw["runtime"]["heartbeat_seconds"] // 60
    with pytest.raises(ValidationError, match=r"silent_after_minutes \(5\) must exceed"):
        ObliskConfig.model_validate(raw)


# ── the witness, as a real process ──

LOOK = 0.05


def until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 20
    while not condition():
        assert time.monotonic() < deadline, "the witness never saw it"
        time.sleep(0.02)


def looks(state: Path, *, gone: int = 0, silent: float = 0.0) -> Callable[[], bool]:
    def found() -> bool:
        seen = read_witness(state)
        return seen is not None and seen.gone >= gone and seen.silent_seconds >= silent

    return found


@pytest.fixture
def state(tmp_path: Path) -> Iterator[Path]:
    """The witness's file; any witness left behind is ended."""
    path = tmp_path / "witness.json"
    yield path
    left = json.loads(path.read_text()).get("witness") if path.exists() else None
    if left:
        with contextlib.suppress(ProcessLookupError):
            os.kill(left, signal.SIGKILL)


SERVICE = """
import sys, time
from pathlib import Path
from obliskiq.orchestration.witness import Witness
Witness(Path(sys.argv[1]), Path(sys.argv[2]), look_seconds=float(sys.argv[3])).start()
time.sleep(60)
"""


def service(state: Path, heartbeat: Path) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [sys.executable, "-c", SERVICE, str(state), str(heartbeat), str(LOOK)],
        stdout=subprocess.DEVNULL,
        env={**os.environ, "OBLISK_SECRET": "never"},
    )


def test_the_witness_outlives_a_killed_service_and_says_it_is_gone(
    state: Path, tmp_path: Path
) -> None:
    running = service(state, tmp_path / "heartbeat.json")
    until(looks(state))
    seen = read_witness(state)
    assert seen is not None
    assert (seen.gone, seen.boot) == (0, boot_id())
    process = json.loads(state.read_text())["witness"]
    environment = Path(f"/proc/{process}/environ")
    if environment.exists():
        assert b"OBLISK_SECRET" not in environment.read_bytes()
    running.kill()
    running.wait(timeout=10)
    until(looks(state, gone=2))


def test_the_witness_measures_a_mute_service(state: Path, tmp_path: Path) -> None:
    heartbeat = tmp_path / "heartbeat.json"
    heartbeat.write_text("{}")
    mine = Witness(state, heartbeat, look_seconds=LOOK)
    mine.start()
    try:
        until(looks(state, silent=0.3))
        os.utime(heartbeat, ns=(1, 1))

        def beat_seen() -> bool:
            seen = mine.read()
            return seen is not None and seen.silent_seconds < 0.3

        until(beat_seen)
    finally:
        mine.stop()
    last = state.read_text()
    time.sleep(3 * LOOK)
    assert state.read_text() == last
    mine.stop()  # twice is once


class Looks:
    """Stands in for the witness's clock: each look is a minute, and something happens at each."""

    def __init__(self, *events: Callable[[], None]) -> None:
        self.events = list(events)
        self.seconds = 0.0

    def time(self) -> float:
        return 1000.0

    def monotonic(self) -> float:
        return self.seconds

    def sleep(self, seconds: float) -> None:
        self.seconds += seconds
        if not self.events:
            raise KeyboardInterrupt
        self.events.pop(0)()


def test_what_the_witness_writes_look_by_look(
    state: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same loop in this process, its looks told apart: mute, heard again, gone, and a newer
    witness's file left alone."""
    heartbeat = tmp_path / "heartbeat.json"
    seen: list[Seen | None] = []
    parent = [7]

    def note(then: Callable[[], object] = lambda: None) -> Callable[[], None]:
        def event() -> None:
            seen.append(read_witness(state))
            then()

        return event

    def newer() -> None:
        state.write_text(json.dumps({"began": 2000.0, "witness": 1}))

    looks = Looks(
        note(),
        note(lambda: heartbeat.write_text("{}")),
        note(lambda: parent.__setitem__(0, 1)),
        note(),
        note(newer),
    )
    monkeypatch.setattr(watching, "time", looks)
    monkeypatch.setattr(watching.os, "getppid", lambda: parent[0])
    watch(state, heartbeat, service=7, look_seconds=60)
    assert [(s.gone, s.silent_seconds) for s in seen if s is not None] == [
        (0, 0.0),
        (0, 60.0),
        (0, 0.0),
        (1, 60.0),
        (2, 120.0),
    ]
    assert json.loads(state.read_text()) == {"began": 2000.0, "witness": 1}
    state.unlink()


def test_a_look_that_cannot_be_written_is_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "later"
    path = folder / "witness.json"
    monkeypatch.setattr(watching, "time", Looks(folder.mkdir))
    with pytest.raises(KeyboardInterrupt):
        watch(path, tmp_path / "none", service=os.getppid(), look_seconds=60)
    found = read_witness(path)
    assert found is not None
    assert found.silent_seconds == 60.0


def test_a_newer_witness_takes_over(state: Path, tmp_path: Path) -> None:
    heartbeat = tmp_path / "heartbeat.json"
    first, second = (Witness(state, heartbeat, look_seconds=LOOK) for _ in range(2))
    first.start()
    until(looks(state))
    second.start()
    assert first._process is not None
    assert first._process.wait(timeout=20) == 0
    until(looks(state))
    second.stop()


@pytest.mark.parametrize(
    "text", [None, "", "[1]", "{}", '{"at": "x"}', '{"at": "2027-01-12T09:00:00Z", "gone": 1}']
)
def test_a_witness_s_file_that_cannot_be_read_says_nothing(
    tmp_path: Path, text: str | None
) -> None:
    path = tmp_path / "witness.json"
    if text is not None:
        path.write_text(text)
    assert read_witness(path) is None


def test_a_machine_without_a_boot_id_has_always_the_same(tmp_path: Path) -> None:
    assert boot_id(tmp_path / "none") == watching.UNKNOWN_BOOT
    (tmp_path / "id").write_text("abc\n")
    assert boot_id(tmp_path / "id") == "abc"
