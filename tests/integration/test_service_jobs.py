"""The service's jobs beyond the cycle: the digest, what the heartbeat finds and alerts, the start's
confirmations, the schedule's cross-check and the hooks the order path reports through.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import asyncio
import dataclasses
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from service_rig import EMIM, ServiceRig

from obliskiq.calendars.status import BlockReason, Disagreement, DisagreementKind
from obliskiq.config.schema_collectors import COLLECT_STEPS
from obliskiq.domain.orders import IntentState
from obliskiq.execution.killswitch import SweepReport
from obliskiq.ibkr.errors import GatewayError
from obliskiq.ibkr.schedule_source import IbkrTradingSchedule
from obliskiq.ibkr.session import SessionAlert, SessionAlertKind
from obliskiq.orchestration import jobs as jobs_module
from obliskiq.orchestration.health import read_heartbeat
from obliskiq.orchestration.jobs import AUTHENTICATED
from obliskiq.orchestration.schedule import Job
from obliskiq.orchestration.service import LATE_COLLECT_STEPS, AlertHooks
from obliskiq.orchestration.witness import boot_id
from obliskiq.reporting.digest import VenueLine
from obliskiq.store import orders as repo
from obliskiq.store import runs as run_repo
from obliskiq.store import stretches as stretch_repo
from obliskiq.store.stretches import Ending

MONDAY = date(2026, 10, 26)
BEFORE_EUROPE = datetime(2026, 10, 26, 8, 55, tzinfo=UTC)
DIGEST = datetime(2026, 10, 26, 20, 30, tzinfo=UTC)


async def run_until(s: ServiceRig, start: datetime, until: datetime) -> None:
    s.clock.wall.now = start
    await s.service.run(asyncio.Event(), until=until)


async def test_the_daily_digest_is_sent_after_the_last_cycle(make: Any) -> None:
    s = await make()
    await run_until(s, BEFORE_EUROPE, BEFORE_EUROPE + timedelta(minutes=20))
    await run_until(s, DIGEST - timedelta(minutes=1), DIGEST + timedelta(minutes=1))
    (digest,) = [body for subject, body in s.notifier.sent if "daily digest" in subject]
    assert "Mode shadow" in digest
    assert "NAV: 100,000.00 EUR" in digest
    assert "euro_govt_intermediate IBGM: held 3" in digest
    assert "Fills today (3)" in digest
    assert "XAMS" in digest
    assert "last heartbeat" in digest
    (record,) = await s.rig.store(run_repo.runs_for, command="digest", session_date=MONDAY)
    assert record.status == "ok"


async def test_a_digest_that_cannot_be_delivered_is_degraded(make: Any) -> None:
    s = await make()
    s.notifier.fail = True
    await run_until(s, DIGEST - timedelta(minutes=1), DIGEST + timedelta(minutes=1))
    (record,) = await s.rig.store(run_repo.runs_for, command="digest", session_date=MONDAY)
    assert record.status == "degraded"


async def test_a_heartbeat_whose_work_fails_alerts_and_says_so(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = await make()

    async def broken() -> Any:
        raise RuntimeError("the executor broke")

    monkeypatch.setattr(s.path.executor, "cycle", broken)
    await run_until(s, BEFORE_EUROPE, BEFORE_EUROPE + timedelta(minutes=1))
    (alert,) = s.notifier.alerts("service.heartbeat_failed")
    assert "RuntimeError: the executor broke" in alert
    _, facts = read_heartbeat(s.rig.data_dir / "heartbeat.json")
    assert facts["status"] == "stopped"  # the run ended; the beat before it said degraded


async def test_the_heartbeat_alerts_stuck_intents_blocked_venues_and_a_lost_session(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = await make()
    await run_until(s, BEFORE_EUROPE, datetime(2026, 10, 26, 9, 1, tzinfo=UTC))
    working = await s.rig.store(
        repo.intents_in_states,
        [IntentState.SUBMITTED],
    )
    assert working  # simulated orders still resting at their patient limits

    def blocked(calendars: Any, mic: str, at: datetime) -> VenueLine:
        down = mic == "XAMS"
        reason = BlockReason.INCIDENT_OVERLAP if down else None
        return VenueLine(mic, "🚨", "blocked: incident_overlap", down, reason)

    monkeypatch.setattr(jobs_module, "venue_line", blocked)
    monkeypatch.setattr(s.service.jobs, "_session_state", lambda: "lost (not authenticated)")
    monkeypatch.setattr(s.path.executor, "cycle", lambda: asyncio.sleep(0))  # nothing fills
    await run_until(
        s, datetime(2026, 10, 26, 10, 0, tzinfo=UTC), datetime(2026, 10, 26, 10, 1, tzinfo=UTC)
    )
    assert len(s.notifier.alerts("service.stuck_intent")) == len(working)
    (venue,) = s.notifier.alerts("service.venue_blocked")
    assert "XAMS" in venue
    assert s.notifier.alerts("session.session_lost") == [
        "🚨 session.session_lost: the broker session is lost (not authenticated)"
    ]
    # The next heartbeat finds the same conditions: nothing is said twice.
    sent = len(s.notifier.sent)
    await run_until(
        s, datetime(2026, 10, 26, 10, 10, tzinfo=UTC), datetime(2026, 10, 26, 10, 11, tzinfo=UTC)
    )
    assert len(s.notifier.sent) == sent


async def test_a_vehicle_ibkr_does_not_confirm_is_alerted_and_not_traded(make: Any) -> None:
    s = await make()
    del s.broker.contracts[EMIM]
    await run_until(s, BEFORE_EUROPE, BEFORE_EUROPE + timedelta(minutes=10))
    (alert,) = s.notifier.alerts("service.target_unconfirmed")
    assert f"core vehicle conid {EMIM} is not traded" in alert
    conids = {i.intent.conid for i in await s.rig.store(repo.intents_in_states, list(IntentState))}
    assert EMIM not in conids
    assert len(conids) == 2


async def test_a_confirmation_that_breaks_leaves_every_vehicle_waiting(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from obliskiq.orchestration import service as service_module

    s = await make()

    async def broken(*args: Any) -> dict[int, str]:
        raise RuntimeError("search broke")

    monkeypatch.setattr(service_module, "confirm_vehicles", broken)
    await run_until(s, BEFORE_EUROPE, BEFORE_EUROPE + timedelta(minutes=10))
    assert len(s.notifier.alerts("service.target_unconfirmed")) == 3
    assert await s.rig.store(repo.intents_in_states, list(IntentState)) == []


async def test_the_trading_schedule_is_refreshed_from_one_contract_per_venue(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = await make()
    schedule = IbkrTradingSchedule(
        s.rig.settings.ibkr, is_trading_weekday=lambda _venue, day: day.weekday() < 5
    )
    asked: list[dict[str, Any]] = []

    async def refresh(contracts: Any, references: dict[str, Any]) -> list[str]:
        asked.append(references)
        return ["XLON"]

    monkeypatch.setattr(schedule, "refresh", refresh)
    monkeypatch.setattr(s.service, "_path", dataclasses.replace(s.path, schedule=schedule))
    await s.service._refresh_schedule()
    (references,) = asked
    assert references["XAMS"] == (43614383, "AEB")  # the first instrument listed there
    assert references["XLON"] == (78999785, "LSEETF")
    assert references["XNYS"] == (4347, "NYSE")  # ALB, the lowest conid listed there

    async def broken(contracts: Any, references: dict[str, Any]) -> list[str]:
        raise RuntimeError("the schedule endpoint broke")

    monkeypatch.setattr(schedule, "refresh", broken)
    await s.service._refresh_schedule()  # logged: the calendars still decide


async def test_the_hooks_report_calendar_disagreements_sweeps_and_sessions(
    make: Any,
) -> None:
    s = await make()
    hooks: AlertHooks = s.hooks
    hooks.calendar(
        Disagreement(
            venue="XAMS",
            day=MONDAY,
            kind=DisagreementKind.CLOSE,
            source="ibkr_trading_schedule",
            calendar="16:30",
            observed="17:30",
        )
    )
    hooks.sweep(SweepReport(listed=1, kept=("1",)))  # a quiet pass says nothing
    hooks.sweep(SweepReport(listed=1, cancelled=("1",)))
    await hooks.drain()
    assert s.notifier.alerts("calendar.disagreement")
    assert s.notifier.alerts("kill_switch.sweep")


def test_a_hook_outside_the_event_loop_queues_for_the_next_flush(make: Any) -> None:
    from service_rig import RecordingNotifier

    from obliskiq.reporting.alerts import AlertBook
    from obliskiq.reporting.reporter import Reporter

    reporter = Reporter(RecordingNotifier(), AlertBook(None))
    hooks = AlertHooks(reporter, now=lambda: BEFORE_EUROPE)
    hooks.session(SessionAlert(SessionAlertKind.COMPETING, "another login", BEFORE_EUROPE))
    assert asyncio.run(reporter.flush()) == 1


EUROPE_CYCLE = datetime(2026, 10, 26, 9, 0, tzinfo=UTC)


async def test_a_cycle_with_no_recent_reconciliation_reconciles_before_it_decides(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """docs/AUDIT.md, 1: a cycle caught up at the start, before any heartbeat. The store's last
    green run is days old, so the cycle reconciles first and then plans; when that run cannot be
    made or is not green, it plans no new risk and says why."""
    s = await make()
    s.clock.wall.now = EUROPE_CYCLE
    result = await s.service.jobs.cycle("europe", MONDAY)
    assert result.plan is not None
    assert result.plan.blocked is None
    assert len(result.made) == 3

    max_age = s.path.settings.execution.reconcile.max_age_seconds
    s.clock.wall.now += timedelta(seconds=max_age + 1)

    async def broken() -> Any:
        raise RuntimeError("the reconciler broke")

    with monkeypatch.context() as patched:
        patched.setattr(s.path.reconciler, "run", broken)
        aged = await s.service.jobs.cycle("europe", MONDAY)
    assert aged.plan is not None
    assert "old, beyond" in str(aged.plan.blocked)

    s.broker.snapshot = False  # the live orders are not a complete snapshot: an incomplete run
    incomplete = await s.service.jobs.cycle("europe", MONDAY)
    assert incomplete.plan is not None
    assert ") is incomplete: new risk waits" in str(incomplete.plan.blocked)


async def test_a_cycle_whose_mode_cannot_be_read_is_an_error(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = await make()

    async def unreadable() -> Any:
        raise RuntimeError("the store is locked")

    monkeypatch.setattr(s.path.modes, "current", unreadable)
    result = await s.service.jobs.cycle("europe", MONDAY)
    assert result.status == "error"
    (alert,) = s.notifier.alerts("service.cycle_failed")
    assert "the store is locked" in alert
    assert s.service.jobs.venues


async def test_the_health_file_and_the_digest_say_what_they_cannot_read(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pydantic import SecretStr

    from obliskiq.errors import ObliskError
    from obliskiq.orchestration import jobs as jobs_module

    s = await make()
    jobs = s.service.jobs

    async def unreadable() -> Any:
        raise RuntimeError("the store is locked")

    pinged: list[str] = []

    async def ping(url: SecretStr, *, timeout: float) -> bool:
        pinged.append(url.get_secret_value())
        return True

    def unwritable(*args: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(jobs, "_ping_url", SecretStr("https://hc.test/ping"))
    monkeypatch.setattr(jobs_module, "ping", ping)
    monkeypatch.setattr(jobs_module, "write_heartbeat", unwritable)
    monkeypatch.setattr(s.path.modes, "current", unreadable)
    s.clock.wall.now = BEFORE_EUROPE
    await jobs.heartbeat()  # the file cannot be written; the mode cannot be read; it pings
    assert pinged == ["https://hc.test/ping"]
    await jobs.digest(MONDAY)
    (subject, body) = next(x for x in s.notifier.sent if "daily digest" in x[0])
    assert "(unreadable)" in subject
    assert "cannot read: the mode cannot be read: the store is locked" in body

    async def no_survey(mode: Any) -> Any:
        raise ObliskError("the ledger is gone")

    monkeypatch.undo()
    monkeypatch.setattr(s.service._rebalancer, "survey", no_survey)
    monkeypatch.setattr(jobs._capital.planner, "survey", no_survey)
    await jobs.digest(MONDAY)
    (_, body) = [x for x in s.notifier.sent if "daily digest" in x[0]][-1]
    assert "cannot read: the book cannot be surveyed: the ledger is gone" in body
    assert "the reservations cannot be planned: the ledger is gone" in body


def test_a_venue_line_names_what_the_calendars_cannot_answer(
    service_calendars: Any,
) -> None:
    from obliskiq.reporting.digest import venue_line

    unknown = venue_line(service_calendars, "XXXX", BEFORE_EUROPE)
    assert unknown.blocked
    assert unknown.badge == "❔"
    assert unknown.reason is BlockReason.CALENDAR_NOT_COVERED
    late = venue_line(service_calendars, "XAMS", datetime(2040, 1, 2, 12, 0, tzinfo=UTC))
    assert late.blocked
    assert "calendar_not_covered" in late.text or late.badge == "❔"
    weekend = venue_line(service_calendars, "XAMS", datetime(2026, 10, 24, 12, 0, tzinfo=UTC))
    assert not weekend.blocked
    assert weekend.badge == "⚪️"
    trading = venue_line(service_calendars, "XAMS", datetime(2026, 10, 26, 12, 0, tzinfo=UTC))
    assert (trading.badge, trading.text) == ("🟢", "regular")


async def test_a_heartbeat_whose_store_reads_fail_still_writes_the_health_file(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = await make()

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the store is locked")

    monkeypatch.setattr(repo, "intents_in_states", broken)
    monkeypatch.setattr(repo, "latest_reconciliation", broken)
    s.clock.wall.now = BEFORE_EUROPE
    await s.service.jobs.heartbeat()
    _, facts = read_heartbeat(s.rig.data_dir / "heartbeat.json")
    assert facts["status"] == "degraded"
    assert facts["reconciliation"] == "unreadable (RuntimeError)"
    assert any("the open intents cannot be read" in p for p in facts["problems"])


async def test_a_heartbeat_that_breaks_never_stops_the_service(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = await make()
    beats: list[datetime] = []

    async def broken() -> None:
        beats.append(s.clock.now())
        raise RuntimeError("the alert file is gone")

    monkeypatch.setattr(s.service.jobs, "heartbeat", broken)
    await run_until(s, BEFORE_EUROPE, BEFORE_EUROPE + timedelta(minutes=11))
    assert len(beats) == 3  # 08:55, 09:00 and 09:05: each failed and the next one ran


async def test_the_service_collects_each_venue_after_its_close_and_survives_a_failing_job(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = await make(collect=True)
    seen: list[tuple[str, tuple[str, ...]]] = []
    collector = s.service._collector
    assert collector is not None

    async def recorded(command: str, session_date: date, *, venues: Any, **kw: Any) -> Any:
        if session_date == MONDAY:  # Friday's, missed, are made late beside them
            seen.append((command, tuple(venues)))
        if command == "collect:XAMS":
            raise RuntimeError("the collector broke")
        return None

    monkeypatch.setattr(collector, "run", recorded)
    await run_until(
        s, datetime(2026, 10, 26, 16, 59, tzinfo=UTC), datetime(2026, 10, 26, 21, 1, tzinfo=UTC)
    )
    commands = [command for command, _ in seen]
    assert commands.index("collect:XAMS") < commands.index("collect:XNYS")
    venues = dict(seen)
    assert venues["collect:XAMS"] == ("XAMS",)
    # A venue of the plan that the service's calendars do not cover is collected in New York's job.
    assert {"XNYS", "XTAI", "XKRX"} <= set(venues["collect:XNYS"])
    assert any(job.command == "digest" for job in s.service.ran)  # the broken job stopped nothing


async def test_after_a_long_sleep_the_heartbeat_comes_first_and_a_stale_cycle_is_missed(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The machine sleeps from 16:59 to 22:00: the heartbeat beats before any job, a cycle more
    than ``catch_up_minutes`` late is recorded missed and never run, a fresher job runs, and a
    stale collection runs after it as a late one."""
    s = await make(collect=True)
    collector = s.service._collector
    assert collector is not None
    seen: list[str] = []
    steps: dict[str, tuple[str, ...]] = {}

    async def recorded(command: str, session_date: date, **kw: Any) -> Any:
        seen.append(command)
        steps[command] = kw["steps"]
        return None

    async def beat() -> None:
        seen.append("beat")

    monkeypatch.setattr(collector, "run", recorded)
    monkeypatch.setattr(s.service.jobs, "heartbeat", beat)
    asleep = datetime(2026, 10, 26, 16, 59, tzinfo=UTC)
    woke = datetime(2026, 10, 26, 22, 0, tzinfo=UTC)
    sleep_until = s.clock.sleep_until
    slept: list[bool] = []

    async def sleeps_once(moment: datetime, stop: asyncio.Event) -> None:
        if not slept:  # the first sleep lasts five hours
            slept.append(True)
            seen.append("woke")
            s.clock.wall.now = woke
            s.clock.asleep = (woke - asleep).total_seconds()
            return
        await sleep_until(moment, stop)

    monkeypatch.setattr(s.clock, "sleep_until", sleeps_once)
    await run_until(s, asleep, woke + timedelta(minutes=1))
    # Due about 17:00, five hours late: after New York's, due within the window, and without the
    # quotes of a moment that is gone.
    assert seen.index("collect:XNYS") < seen.index("collect:XAMS")
    assert steps["collect:XNYS"] == COLLECT_STEPS
    assert steps["collect:XAMS"] == LATE_COLLECT_STEPS
    (missed,) = await s.rig.store(run_repo.runs_for, command="cycle:us_late", session_date=MONDAY)
    assert missed.status == "skipped"
    assert "asleep or busy" in str(missed.detail)
    assert seen[seen.index("woke") + 1] == "beat"  # the wake's heartbeat before any job
    assert await endings(s) == [Ending.ASLEEP, Ending.STOPPED]
    assert not s.notifier.alerts("service.fell")


# ── the attendance (DECISIONS D257) ──


async def endings(s: ServiceRig) -> list[Ending | None]:
    found = await s.rig.store(
        stretch_repo.stretches,
        since=datetime(2026, 10, 1, tzinfo=UTC),
        as_of=datetime(2026, 12, 31, tzinfo=UTC),
    )
    return [stretch.cause for stretch in found]


@pytest.mark.parametrize(
    ("error", "ending"),
    [(RuntimeError("the start broke"), Ending.DIED), (GatewayError("no login"), Ending.STOPPED)],
)
async def test_a_service_that_ends_on_an_error_says_whose_it_was(
    make: Any, monkeypatch: pytest.MonkeyPatch, error: Exception, ending: Ending
) -> None:
    s = await make()

    async def broken() -> Any:
        raise error

    with monkeypatch.context() as breaking:
        breaking.setattr(s.path.executor, "resume", broken)
        with pytest.raises(type(error), match=str(error)):
            await run_until(s, BEFORE_EUROPE, BEFORE_EUROPE)
    assert await endings(s) == [ending]
    await run_until(s, BEFORE_EUROPE, BEFORE_EUROPE)
    assert await endings(s) == [ending, Ending.STOPPED]
    assert len(s.notifier.alerts("service.fell")) == (ending is Ending.DIED)


async def test_a_stretch_a_dead_process_left_open_is_told_to_the_owner(make: Any) -> None:
    s = await make()
    left = BEFORE_EUROPE - timedelta(hours=5)
    await s.rig.store(stretch_repo.begin_stretch, at=left, version="1", boot=boot_id())
    await run_until(s, BEFORE_EUROPE, BEFORE_EUROPE + timedelta(minutes=1))
    assert await endings(s) == [Ending.DIED, Ending.STOPPED]
    (told,) = s.notifier.alerts("service.fell")
    assert "its process ended unasked" in told
    assert "clean days that real money asks for start again" in told


async def test_a_machine_on_and_no_heartbeat_reads_as_hung(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = await make()
    beats: list[datetime] = []

    async def mute() -> None:
        beats.append(s.clock.now())
        if len(beats) == 2:  # this one takes forty minutes
            s.clock.wall.now += timedelta(minutes=40)

    monkeypatch.setattr(s.service.jobs, "heartbeat", mute)
    await run_until(s, BEFORE_EUROPE, BEFORE_EUROPE + timedelta(minutes=50))
    assert await endings(s) == [Ending.HUNG, Ending.STOPPED]
    (told,) = s.notifier.alerts("service.fell")
    assert "no heartbeat for 0:45:00 of a machine that was on" in told


async def test_an_attendance_that_cannot_be_written_does_not_stop_the_heartbeat(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = await make()

    def refused(*_: Any, **__: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(stretch_repo, "see_stretch", refused)
    await run_until(s, BEFORE_EUROPE, BEFORE_EUROPE + timedelta(minutes=6))
    _, facts = read_heartbeat(s.rig.data_dir / "heartbeat.json")
    assert facts["status"] == "stopped"


@pytest.mark.parametrize("paper", [False, True])
async def test_a_cycle_with_ibkr_down_is_not_broken_by_the_bot(make: Any, paper: bool) -> None:
    s = await make(paper=paper)
    s.rig.broker.unavailable = {"positions", "ledger", "snapshot", "orders", "trades", "rules"}
    await run_until(s, BEFORE_EUROPE, BEFORE_EUROPE + timedelta(minutes=20))
    (run,) = await s.rig.store(run_repo.runs_for, command="cycle:europe", session_date=MONDAY)
    assert run.status in ("error", "partial")
    raised = [step["raised"] for step in run.detail["steps"] if "raised" in step]
    assert set(raised) <= {run_repo.UPSTREAM}
    assert run.detail.get("raised") in (None, run_repo.UPSTREAM)


async def test_the_heartbeat_keeps_its_cadence_beside_a_long_job(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A collection that runs long does not starve the heartbeat; a cycle runs alone."""
    s = await make(collect=True)
    collector = s.service._collector
    assert collector is not None
    beats: list[str | None] = []
    release = asyncio.Event()

    async def long(command: str, session_date: date, **kw: Any) -> Any:
        await release.wait()
        return None

    async def beat() -> None:
        beats.append(s.service._hooks.source)
        if len(beats) == 3:
            release.set()

    monkeypatch.setattr(collector, "run", long)
    monkeypatch.setattr(s.service.jobs, "heartbeat", beat)
    s.service._heartbeat = timedelta(milliseconds=5)
    s.clock.wall.now = datetime(2026, 10, 26, 21, 0, tzinfo=UTC)
    job = Job(s.clock.now(), "collect", "XNYS", "XNYS", MONDAY)
    await asyncio.wait_for(s.service._run_beating(job, s.clock.now()), timeout=5)
    assert len(beats) == 3  # each beat tagged as the heartbeat's, not the collection's
    assert beats == ["heartbeat"] * 3
    assert [ran.command for ran in s.service.ran] == ["collect:XNYS"]

    cycled: list[str] = []

    async def cycle(name: str, session_date: date) -> Any:
        await asyncio.sleep(0.05)  # ten heartbeats long
        cycled.append(name)
        return SimpleNamespace(status="ok")

    beats.clear()
    monkeypatch.setattr(s.service.jobs, "cycle", cycle)
    cycle_job = Job(s.clock.now(), "cycle", "us_late", "XNYS", MONDAY)
    await s.service._run_beating(cycle_job, s.clock.now())
    assert cycled == ["us_late"]
    assert beats == []  # a cycle runs alone


async def test_an_order_alert_raised_outside_a_job_clears_at_the_next_start(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A command run from the shell raised drift no job owns: no round of it ever ends, so the
    condition stayed open after reconciliation went green. A start ends that round, and a cycle
    run from the shell owns its alerts, so the next cycle clears them."""
    from obliskiq.execution.boundary import OrderAlert, OrderAlertKind

    s = await make()
    drift = OrderAlert(
        OrderAlertKind.RECONCILIATION_DRIFT, None, "foreign_fill: by hand", EUROPE_CYCLE
    )
    s.hooks.order(drift)
    await s.reporter.flush()
    assert list(s.reporter.book.active.values()) == ["order.reconciliation_drift"]
    s.reporter._raised.clear()  # the shell command that raised it has exited
    await s.service.prepare(dry_run=True)
    assert s.reporter.book.active == {}

    sources: list[str | None] = []

    async def cycle(name: str, session_date: date, *, dry_run: bool = False) -> Any:
        sources.append(s.hooks.source)
        s.hooks.order(drift)
        await s.reporter.end_round("cycle")
        return "ran"

    monkeypatch.setattr(s.service.jobs, "cycle", cycle)
    assert await s.service.cycle("manual", MONDAY) == "ran"
    assert sources == ["cycle"]
    assert s.hooks.source is None
    assert list(s.reporter.book.active.values()) == ["order.reconciliation_drift"]
    s.hooks.source = "cycle"
    await s.reporter.end_round("cycle")  # the next cycle, green, raises nothing
    assert s.reporter.book.active == {}


async def test_session_alerts_clear_once_a_heartbeat_finds_the_session_authenticated(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lost session and a failed re-login stayed open after the session came back: the
    session's alerts had no round that ended. A heartbeat that finds it authenticated ends it."""
    s = await make()
    at = s.clock.now()
    s.hooks.session(SessionAlert(SessionAlertKind.SESSION_LOST, "lost", at))
    s.hooks.session(SessionAlert(SessionAlertKind.REAUTHENTICATION_FAILED, "failed", at))
    await s.hooks.drain()
    assert len(s.reporter.book.active) == 2
    monkeypatch.setattr(s.service.jobs, "_session_state", lambda: "lost (not authenticated)")
    await s.service.jobs.heartbeat()
    assert set(s.reporter.book.active) >= {
        "session.session_lost",
        "session.reauthentication_failed",
    }
    monkeypatch.setattr(s.service.jobs, "_session_state", lambda: AUTHENTICATED)
    # The round in which they were raised ends first, so a session that flaps is not said twice.
    await s.service.jobs.heartbeat()
    assert "session.reauthentication_failed" in s.reporter.book.active
    await s.service.jobs.heartbeat()
    assert not [k for k in s.reporter.book.active if k.startswith("session.")]


async def test_a_restarts_catch_up_beats_from_its_first_job(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The catch-up collections ran ahead of the first heartbeat for five minutes; the heartbeat
    now beats beside them from the start."""
    from obliskiq.orchestration import service as service_module

    s = await make(collect=True)
    collector = s.service._collector
    assert collector is not None
    order: list[str] = []
    release = asyncio.Event()

    async def long(command: str, session_date: date, **kw: Any) -> Any:
        order.append("job started")
        await release.wait()
        order.append("job done")

    async def beat() -> None:
        order.append("beat")
        release.set()

    now = s.clock.now()
    due = Job(now - timedelta(minutes=1), "collect", "XAMS", "XAMS", MONDAY)
    monkeypatch.setattr(service_module, "jobs_between", lambda *_a, **_k: [due])
    monkeypatch.setattr(collector, "run", long)
    monkeypatch.setattr(s.service.jobs, "heartbeat", beat)
    await asyncio.wait_for(s.service._catch_up(now), timeout=5)
    assert order.index("beat") < order.index("job done")
    assert s.service._first_beat is not None
