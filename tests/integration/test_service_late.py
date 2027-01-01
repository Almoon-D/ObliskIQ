"""The service on a machine that is off part of the day: what it missed is read late, once, between
the due jobs and clear of the decision cycles; and a job that falls due while the start catches up
is not lost.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from service_rig import ServiceRig

from obliskiq.config import ObliskConfig
from obliskiq.config.schema_collectors import COLLECT_STEPS
from obliskiq.orchestration.runlog import OK, RunRecord, StepOutcome
from obliskiq.orchestration.service import LATE_COLLECT_STEPS
from obliskiq.store import runs as run_repo

MONDAY, TUESDAY = date(2026, 10, 26), date(2026, 10, 27)
#: Tuesday 09:00 in Madrid: an hour before the European cycle, Monday's night jobs all missed.
MORNING = datetime(2026, 10, 27, 8, 0, tzinfo=UTC)
EUROPE_CYCLE = datetime(2026, 10, 27, 9, 0, tzinfo=UTC)
#: Monday's analyst, 6 h 30 min after New York's close, 16:00 of New York (20:00 UTC).
ANALYST_RUN = datetime(2026, 10, 27, 2, 30, tzinfo=UTC)


@dataclass
class Night:
    """A service whose jobs only write down that they ran: when, what and with what."""

    s: ServiceRig
    ran: list[tuple[datetime, str, Any]] = field(default_factory=list)
    #: How long each command takes (instantly unless said).
    takes: dict[str, timedelta] = field(default_factory=dict)

    async def note(self, command: str, day: date, what: Any) -> None:
        self.ran.append((self.s.clock.now(), command, what))
        self.s.clock.wall.now += self.takes.get(command, timedelta(0))
        record = RunRecord(
            self.s.path.worker,
            command=command,
            session_date=day,
            steps=(command,),
            now=self.s.clock.now,
        )
        await record.begin()
        record.outcomes.append(StepOutcome(command, OK, ""))
        await record.finish()

    def commands(self) -> list[str]:
        return [command for _, command, _ in self.ran]

    def what(self, command: str) -> Any:
        (found,) = [what for _, ran, what in self.ran if ran == command]
        return found

    async def until(self, start: datetime, end: datetime) -> None:
        self.s.clock.wall.now = start
        await self.s.service.run(asyncio.Event(), until=end)

    async def missed(self, command: str, day: date) -> str:
        (run,) = await self.s.rig.store(run_repo.runs_for, command=command, session_date=day)
        assert run.status == "skipped"
        return str(run.detail)


@pytest.fixture
async def night(
    make: Any, shipped_settings: ObliskConfig, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Night]:
    down = httpx.MockTransport(lambda _request: httpx.Response(503, text="down"))
    async with httpx.AsyncClient(transport=down) as http:
        s = await make(collect=True, http=http, settings=shipped_settings)
        built = Night(s)
        service = s.service

        async def collect(command: str, day: date, *, venues: Any, steps: Any) -> None:
            await built.note(command, day, steps)

        async def source(command: str, day: date, name: str) -> None:
            await built.note(command, day, name)

        async def compute(_names: Any, *, as_of: date, dry_run: bool, command: str) -> None:
            await built.note(command, as_of, as_of)

        async def analyst(as_of: date) -> Any:
            built.ran.append((s.clock.now(), "analyst", as_of))
            return SimpleNamespace(segments=(), lines=0, accepted=(), cost_usd=0.0)

        async def cycle(name: str, day: date) -> Any:
            await built.note(f"cycle:{name}", day, None)
            return SimpleNamespace(status=OK)

        async def nothing(*_args: Any) -> None:
            return None

        assert service._compute is not None
        assert service._analyst is not None
        monkeypatch.setattr(service._collector, "run", collect)
        monkeypatch.setattr(service._sources, "run_job", source)
        monkeypatch.setattr(service._compute, "run", compute)
        monkeypatch.setattr(service._analyst, "run", analyst)
        monkeypatch.setattr(service._analyst, "panel", None)
        monkeypatch.setattr(service, "_extractor", None)
        monkeypatch.setattr(service, "_halts", None)
        monkeypatch.setattr(service.jobs, "cycle", cycle)
        monkeypatch.setattr(service.jobs, "digest", nothing)
        monkeypatch.setattr(service.jobs, "heartbeat", nothing)
        yield built


async def test_what_the_night_missed_is_read_in_the_morning_once_and_in_order(
    night: Night,
) -> None:
    await night.until(MORNING, MORNING + timedelta(minutes=10))
    commands = night.commands()
    # Tokyo closed an hour and a half ago: still its own collection, whole.
    assert night.what("collect:XTKS") == COLLECT_STEPS
    # New York's of last night: the bars IBKR serves by date, never a quote of this morning.
    assert night.what("collect:XNYS") == LATE_COLLECT_STEPS
    assert set(LATE_COLLECT_STEPS) == {"universe", "backfill"}
    # What is read comes before what is built on it.
    order = [commands.index(c) for c in ("source:fred.1", "collect:XNYS", "compute", "analyst")]
    assert order == sorted(order)
    assert night.what("compute") == MONDAY  # the session it measures
    assert night.what("analyst") == TUESDAY  # the day it reads and writes
    # Of a source's moments the newest is read; those it covers are said to be missed.
    assert [c for c in commands if c.startswith("source:polymarket")] == ["source:polymarket.2"]
    assert "not running" in await night.missed("source:polymarket.1", MONDAY)
    # A second start finds them done.
    before = [c for c in commands if c != "analyst"]
    night.ran.clear()
    await night.until(MORNING + timedelta(minutes=10), MORNING + timedelta(minutes=12))
    assert not set(before) & set(night.commands())


async def test_the_analyst_reads_what_the_night_brought_after_midnight(night: Night) -> None:
    """On time as late, its facts are those of the day it runs: a read bounded by the session's
    day would leave out the prices and filings collected after midnight UTC (DECISIONS D243)."""
    await night.until(ANALYST_RUN - timedelta(minutes=20), ANALYST_RUN + timedelta(minutes=5))
    commands = night.commands()
    assert commands.index("compute") < commands.index("analyst")
    assert night.what("compute") == MONDAY
    assert night.what("analyst") == TUESDAY


async def test_a_late_run_waits_for_the_cycle_that_is_near(night: Night) -> None:
    await night.until(EUROPE_CYCLE - timedelta(minutes=30), EUROPE_CYCLE + timedelta(minutes=5))
    commands = night.commands()
    assert commands.index("cycle:europe") < commands.index("collect:XNYS")
    assert all(at >= EUROPE_CYCLE for at, c, _ in night.ran if c in {"collect:XNYS", "compute"})


async def test_a_run_that_falls_due_covers_the_late_one_waiting(night: Night) -> None:
    """Polymarket is read at Frankfurt's close and at New York's: with the second minutes away,
    the first is not read late."""
    start = datetime(2026, 10, 27, 20, 5, tzinfo=UTC)
    await night.until(start, start + timedelta(minutes=15))
    assert [c for c in night.commands() if c.startswith("source:polymarket")] == [
        "source:polymarket.2"
    ]
    assert "covers it" in await night.missed("source:polymarket.1", TUESDAY)


async def test_a_job_due_while_the_start_catches_up_is_run(night: Night) -> None:
    night.takes["collect:XTKS"] = timedelta(minutes=65)
    await night.until(MORNING, EUROPE_CYCLE + timedelta(minutes=10))
    assert "cycle:europe" in night.commands()  # due five minutes before the catch-up ended


def test_a_late_collection_ends_within_the_time_kept_clear_of_a_cycle(
    shipped_settings: ObliskConfig,
) -> None:
    budgets = shipped_settings.collectors.step_deadline_seconds
    needed = timedelta(seconds=sum(budgets[step] for step in LATE_COLLECT_STEPS))
    assert needed <= timedelta(minutes=shipped_settings.runtime.late_run_clear_minutes)
