"""``obliskiq serve``: one asyncio service that runs the bot unattended (MASTER_PLAN §5.14).

**Start.** Under the service lock (one process runs the executor, DECISIONS D47) the service:
closes the run records a killed process left ``running`` as ``interrupted`` (the next start is the
only thing that can record a death); looks every intent that may be at the broker up by its cOID
(``Executor.resume``: a crash between a placement and its fill never sends a second order);
confirms every core vehicle's conid through IBKR's contract search; refreshes IBKR's trading
schedule for the calendars' cross-check; starts the broker session's keepalive and the kill
switch's sweep; and catches up from the run log: a cycle or digest of the last day whose moment
passed with no finished run runs now if it is at most ``runtime.catch_up_minutes`` late, and is
recorded as missed otherwise.

**Then** it sleeps until the next heartbeat or job (``orchestration/schedule.py``: the cycles,
the digest, the market collections, each source's runs, and the daily compute step and analyst
run) and runs it, refreshing IBKR's schedule once a day, re-reading the owner's manual incident
file each heartbeat and the single-stock halt feed every ``halts.nasdaq_trader.refresh_minutes``
(``data/halts.py``; its last state is restored at the start). A job found more than
``runtime.catch_up_minutes`` late (the machine slept) is missed or made late, as at the start, and
the heartbeat keeps its cadence beside every job but a cycle. This runs until ``stop`` is set
(SIGTERM or SIGINT from the command line): the job in hand finishes, the keepalive and the sweep
stop, the health file says so, and the queued alerts go out.

**Alerts.** The order path, the broker session and the calendars report through synchronous
hooks; :class:`AlertHooks` tags each with the job in hand (or ``session``, ``calendar``, ``sweep``
outside one) and the reporter sends it, once while its condition holds. Session alerts are sent at
once, so a failed re-login reaches the owner within one heartbeat (DECISIONS D68).

**Settings and pause.** Before each heartbeat or job (never inside a cycle) the service asks its
:class:`~obliskiq.orchestration.settings_watch.SettingsWatch` whether the owner's panel changed:
a change that validates stops the loop so the command line starts the service again on the new
settings (the next cycle boundary); one that does not is alerted once and changes nothing. A cycle
that falls due while the owner's pause holds (``orchestration/pause.py``) is recorded as skipped.

**Attendance.** Each stretch the service is at its post is written down with how it ended
(``orchestration/attendance.py``): the promotion gate reads there whether a day without the bot was
a machine that was off or a bot that fell. A fall is alerted by the start or heartbeat that finds
it.

**Downgrade.** ``runtime.downgrade_after_failed_cycles`` cycles in a row that end ``error`` or
``partial`` move a writing mode down to shadow, audited and alerted (MASTER_PLAN §5.12: downgrades
are automatic, upgrades an owner command); where the store cannot record it, the
``FORCED_SHADOW`` file holds the mode there (``execution/modes.py``).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import asyncio
import contextlib
import functools
from collections.abc import Callable, Coroutine, Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

from ..calendars.status import Disagreement
from ..config.schema import ObliskConfig
from ..config.schema_collectors import COLLECT_STEPS, CollectStep
from ..decision.rebalance_core import CoreRebalancer, confirm_vehicles
from ..domain.orders import ExecutionMode
from ..errors import CalendarError
from ..execution.boundary import OrderAlert, OrderAlertKind
from ..execution.killswitch import SweepReport
from ..execution.runtime import OrderPath, schedule_references
from ..ibkr.session import SessionAlert, SessionAlertKind
from ..logging_setup import get_logger
from ..reporting.alerts import (
    Alert,
    Severity,
    from_disagreement,
    from_order,
    from_session,
    from_sweep,
)
from ..reporting.names import Names
from ..reporting.reporter import Reporter
from ..reporting.spanish import listed, money
from ..store import runs as run_repo
from ..store.capital import cash_events
from ..store.orders import get_intent
from ..store.session_events import SessionEvent, SessionEventKind, record_session_event
from ..store.stretches import Ending, Stretch
from ..store.worker import StoreWorker
from .analyst import PANEL, AnalystJob, judge_analyst, judge_panel
from .attendance import Attendance
from .clock import Clock
from .compute import ALL, ComputeRunner
from .health import write_heartbeat
from .jobs import SESSION_ALERTS, CycleResult, Jobs
from .pause import read_pause
from .runlog import DEGRADED, ERROR, OK, PARTIAL, SKIPPED, RunRecord, StepOutcome, raised_by
from .schedule import (
    ANALYST,
    COLLECT,
    COMPUTE,
    CYCLE,
    LATE_KINDS,
    SOURCE,
    AnalysisPlan,
    CollectPlan,
    Job,
    SourcePlan,
    jobs_between,
    late_order,
    next_job,
)
from .settings_watch import SettingsWatch

if TYPE_CHECKING:
    from ..data.halts import HaltFeed
    from ..data.market.daily import MarketCollector
    from ..data.runner import SourceRunner
    from ..llm.extractor import EventExtractor, ExtractorRun

log = get_logger("orchestration.service")

#: What a reaped run record says about itself.
INTERRUPTED_DETAIL = (
    "interrupted: the process was killed before it recorded a verdict; what it wrote before then "
    "is whatever its own tables hold, and this row makes no claim about it"
)
#: How far back the start records the jobs it missed.
LOOKBACK = timedelta(days=1)
#: The steps a late collection makes: the ones whose data IBKR still serves by its date.
LATE_COLLECT_STEPS: tuple[CollectStep, ...] = ("universe", "backfill")
#: Statuses that mean a job ran to a verdict (an interrupted one did not).
_FINISHED = frozenset({"ok", "degraded", "partial", "error", "skipped"})
#: The alert source of the halt feed's rounds.
HALTS = "halts"
#: How each session alert is recorded.
_SESSION_EVENTS: dict[SessionAlertKind, SessionEventKind] = {
    SessionAlertKind.COMPETING: "competing_session",
    SessionAlertKind.SESSION_LOST: "session_lost",
    SessionAlertKind.REAUTHENTICATED: "reauthenticated",
    SessionAlertKind.REAUTHENTICATION_FAILED: "reauthentication_failed",
}
#: The alert source of the settings watch.
SETTINGS = "settings"
#: The run log's name for an EventExtractor run.
EXTRACT = "extract"
#: Digits an extractor run's cost is recorded with (US dollars).
COST_DIGITS = 6


def _judge_extraction(result: ExtractorRun) -> StepOutcome:
    """An extractor run's verdict: skipped without a key, degraded when the budget stopped it
    or a call failed, ok otherwise."""
    detail = {
        "ok": result.ok,
        "invalid": result.invalid,
        "failed": result.failed,
        "cost_usd": round(result.cost_usd, COST_DIGITS),
    }
    if result.state == "skipped":
        return StepOutcome(EXTRACT, SKIPPED, result.reason, detail)
    status = DEGRADED if result.state == "budget_spent" or result.failed else OK
    return StepOutcome(EXTRACT, status, result.reason, detail)


#: The source of an order alert raised outside any job (a command run from the shell): no round
#: of it ever ends, so every start ends one, and a condition still true is raised again by the
#: next heartbeat.
UNOWNED_ORDER_SOURCE = "order"


def _newest(jobs: Sequence[Job]) -> dict[str, Job]:
    """The newest of ``jobs`` (in time order) of each subject worth running late."""
    return {job.subject: job for job in jobs if job.kind in LATE_KINDS}


class AlertHooks:
    """The synchronous hooks the order path, the session and the calendars report through. Once
    a store is attached, each session alert is also recorded there (``session_events``): the
    promotion gate reads the re-logins from it."""

    def __init__(
        self,
        reporter: Reporter,
        *,
        now: Callable[[], datetime],
        venue_names: Mapping[str, str] | None = None,
    ) -> None:
        self._reporter = reporter
        self._venue_names = venue_names or {}
        self._now = now
        self.source: str | None = None
        self._tasks: set[asyncio.Task[object]] = set()
        self._worker: StoreWorker | None = None

    def attach(self, worker: StoreWorker, names: Names) -> None:
        """From now on, record the session's alerts in ``worker``'s store and tell the owner the
        order, the security or the money each alert is about."""
        self._worker = worker

        async def about(alert: Alert) -> str:
            if alert.kind == f"order.{OrderAlertKind.RECONCILIATION_DRIFT}":
                if alert.case != "cash":
                    return ""
                events = await worker.run(lambda store: cash_events(store, pending_only=True))
                amounts = [money(e.amount, e.currency, signed=True) for e in events]
                return f"Cantidad: {listed(amounts)}."
            if alert.conid is not None:
                return f"Valor: {names.security(alert.conid)}."
            if alert.intent_id is None:
                return ""
            stored = await worker.run(get_intent, alert.intent_id)
            return "" if stored is None else f"Orden: {names.order(stored.intent)}."

        self._reporter.name_with(about)

    def _soon(self, work: Coroutine[object, object, object]) -> None:
        try:
            task = asyncio.get_running_loop().create_task(work)
        except RuntimeError:  # no loop (a hook fired outside the service): the next flush sends
            work.close()
            return
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _flush_soon(self) -> None:
        self._soon(self._reporter.flush())

    async def _record(self, worker: StoreWorker, alert: SessionAlert) -> None:
        event = SessionEvent(
            alert.at, _SESSION_EVENTS[alert.kind], alert.detail or alert.kind.value
        )
        try:
            await worker.run(record_session_event, event)
        except Exception:  # the record must never stop the alert or the session's repair
            log.exception("a session event could not be recorded")

    def order(self, alert: OrderAlert) -> None:
        self._reporter.push(from_order(alert), self.source or UNOWNED_ORDER_SOURCE)

    def session(self, alert: SessionAlert) -> None:
        self._reporter.push(from_session(alert), SESSION_ALERTS)
        self._flush_soon()
        if self._worker is not None:
            self._soon(self._record(self._worker, alert))

    def calendar(self, found: Disagreement) -> None:
        venue = self._venue_names.get(found.venue, found.venue)
        self._reporter.push(from_disagreement(found, self._now(), venue=venue), "calendar")
        self._flush_soon()

    def sweep(self, report: SweepReport) -> None:
        alert = from_sweep(report, self._now())
        if alert is not None:
            self._reporter.push(alert, "sweep")
            self._flush_soon()

    async def drain(self) -> None:
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)


class Service:
    """The heartbeat, the decision cycles and the digest, until stopped."""

    def __init__(
        self,
        settings: ObliskConfig,
        *,
        path: OrderPath,
        jobs: Jobs,
        rebalancer: CoreRebalancer,
        reporter: Reporter,
        hooks: AlertHooks,
        clock: Clock,
        attendance: Attendance,
        collector: MarketCollector | None = None,
        collect: CollectPlan | None = None,
        sources: SourceRunner | None = None,
        source_plan: SourcePlan | None = None,
        halts: HaltFeed | None = None,
        extractor: EventExtractor | None = None,
        compute: ComputeRunner | None = None,
        analyst: AnalystJob | None = None,
    ) -> None:
        self._settings = settings
        self._path = path
        self._jobs = jobs
        self._collector = collector
        self._collect = collect if collector is not None else None
        self._sources = sources
        self._source_plan = source_plan if sources is not None else None
        self._halts = halts
        self._extractor = extractor
        self._compute = compute
        self._analyst = analyst
        self._analysis = (
            None
            if compute is None and analyst is None
            else AnalysisPlan(compute=compute is not None, analyst=analyst is not None)
        )
        self._rebalancer = rebalancer
        self._reporter = reporter
        self._hooks = hooks
        self._clock = clock
        self._attendance = attendance
        self._runtime = settings.runtime
        self._heartbeat = timedelta(seconds=settings.runtime.heartbeat_seconds)
        self._failures = 0
        self._refreshed: date | None = None
        self._sweep_stop = asyncio.Event()
        self._sweep: asyncio.Task[None] | None = None
        #: When the first heartbeat after the start falls due: the catch-up beats beside its jobs.
        self._first_beat: datetime | None = None
        #: Up to when the start looked for due jobs: the loop goes on from there, so a job that
        #: falls due while the catch-up runs is not lost.
        self._looked_until: datetime | None = None
        #: The late runs waiting for a gap between the due jobs, at most one of each subject.
        self._late: list[Job] = []
        self.ran: list[Job] = []

    # ── start ──

    @property
    def jobs(self) -> Jobs:
        return self._jobs

    async def mode(self) -> ExecutionMode:
        return await self._path.modes.current()

    async def prepare(self, *, dry_run: bool = False) -> None:
        """What every start needs before a job: the dead process's runs closed, every intent
        that may be at the broker looked up by its cOID, the core's vehicles confirmed and the
        trading schedule refreshed. ``dry_run`` only confirms and refreshes (it writes nothing)."""
        path = self._path
        self._hooks.source = "startup"
        if not dry_run:
            now = self._clock.now()
            reaped = await path.worker.run(run_repo.reap_running, at=now, detail=INTERRUPTED_DETAIL)
            if reaped:
                log.warning("closed the runs a killed process left open", extra={"runs": reaped})
            for step in await path.executor.resume():
                log.info("resumed", extra={"intent": str(step.intent_id), "action": step.action})
        await self._confirm_targets()
        await self._refresh_schedule()
        if self._halts is not None:
            restored = await self._halts.restore()
            log.info("restored the halt feed's last state", extra={"incidents": restored})
        await self._reporter.end_round("startup")
        await self._reporter.end_round(UNOWNED_ORDER_SOURCE)
        self._hooks.source = None

    async def cycle(self, name: str, session_date: date, *, dry_run: bool = False) -> CycleResult:
        """A cycle run from the shell, its alerts owned by the cycle job, so the next cycle that
        no longer raises them clears them."""
        self._hooks.source = CYCLE
        try:
            return await self._jobs.cycle(name, session_date, dry_run=dry_run)
        finally:
            self._hooks.source = None

    async def start(self) -> None:
        path = self._path
        now = self._clock.now()
        await self.prepare()
        if path.session is not None:
            await path.session.start_keepalive()
        self._sweep = asyncio.create_task(
            path.kill.run(path.orders, self._sweep_stop, on_report=self._hooks.sweep)
        )
        await self._catch_up(now)

    async def _confirm_targets(self) -> None:
        conids = self._rebalancer.vehicle_conids(self._clock.now().date())
        try:
            refused = await confirm_vehicles(self._path.directory, self._path.client.secdef, conids)
        except Exception as exc:  # nothing confirmed: every vehicle waits
            refused = {conid: f"the confirmation failed: {type(exc).__name__}" for conid in conids}
        self._rebalancer.refuse(refused)
        for conid, why in sorted(refused.items()):
            declared = self._settings.universe.pinned(conid)
            self._reporter.push(
                Alert(
                    "service.target_unconfirmed",
                    f"service.target_unconfirmed:{conid}",
                    f"core vehicle conid {conid} is not traded: {why}",
                    Severity.CRITICAL,
                    self._clock.now(),
                    facts={"fund": f"conid {conid}" if declared is None else declared.symbol},
                ),
                "startup",
            )

    async def _refresh_schedule(self) -> None:
        """IBKR's trading schedule for one contract per venue; it covers a few days, so the
        heartbeat refreshes it once a day."""
        self._refreshed = self._clock.now().date()
        schedule = self._path.schedule
        if schedule is None:
            return
        references = schedule_references(self._path.calendars, self._path.directory)
        try:
            failed = await schedule.refresh(self._path.client.contracts, references)
        except Exception:  # the cross-check is advisory: the calendars still decide
            log.exception("the trading schedule could not be refreshed")
            return
        if failed:
            log.warning("trading schedules not refreshed", extra={"venues": failed})

    async def _finished(self, job: Job) -> bool:
        runs = await self._path.worker.run(
            run_repo.runs_for, command=job.command, session_date=job.session_date
        )
        return any(run.status in _FINISHED for run in runs)

    def _jobs_between(self, start: datetime, end: datetime) -> list[Job]:
        return jobs_between(
            self._path.calendars,
            self._runtime,
            start,
            end,
            self._collect,
            self._source_plan,
            self._analysis,
        )

    async def _catch_up(self, now: datetime) -> None:
        """Run the jobs that are still fresh, with the heartbeat beside them from the first (a
        restart's catch-up can take minutes); queue the late runs worth making and record the
        last day's others."""
        fresh = timedelta(minutes=self._runtime.catch_up_minutes)
        beat = now
        jobs = self._jobs_between(now - timedelta(days=self._runtime.late_run_days), now)
        newest = _newest(jobs)
        for job in jobs:
            if await self._finished(job):
                continue
            if now - job.at <= fresh:
                log.warning("catching up a missed job", extra={"job": job.command})
                beat = await self._run_beating(job, beat)
            elif newest.get(job.subject) == job:
                await self._postpone(job)
            elif job.at > now - LOOKBACK:
                await self._missed(job, f"the service was not running at {job.at.isoformat()}")
        self._first_beat = beat
        self._looked_until = now

    async def _postpone(self, job: Job) -> None:
        """Queue ``job`` as a late run, in place of an older one of the same subject."""
        log.warning("a missed job will run late", extra={"job": job.command})
        await self._covered_by(job)
        self._late = sorted([*self._late, job], key=late_order)

    async def _covered_by(self, job: Job) -> None:
        """Record as missed the late run waiting that ``job`` makes unnecessary."""
        waiting = [late for late in self._late if late.subject == job.subject]
        self._late = [late for late in self._late if late not in waiting]
        for late in waiting:
            await self._missed(late, f"the run of {job.at.isoformat()} covers it")

    def _late_run(self) -> Job | None:
        """The late run to make now: the queue's first whose subject has no run of its own soon,
        and none while a decision cycle is near."""
        if not self._late:
            return None
        now = self._clock.now()
        clear = timedelta(minutes=self._runtime.late_run_clear_minutes)
        ahead = self._jobs_between(now, now + clear)
        if any(job.kind == CYCLE for job in ahead):
            return None
        soon = {job.subject for job in ahead}
        return next((late for late in self._late if late.subject not in soon), None)

    async def _missed(self, job: Job, why: str) -> None:
        """Record ``job``, more than ``runtime.catch_up_minutes`` late, as one that is not run."""
        record = RunRecord(
            self._path.worker,
            command=job.command,
            session_date=job.session_date,
            steps=(),
            now=self._clock.now,
        )
        await record.begin()
        record.outcomes.append(
            StepOutcome(
                "missed",
                SKIPPED,
                f"{why} and the job is more than {self._runtime.catch_up_minutes} minutes late",
            )
        )
        await record.finish()

    # ── the loop ──

    async def run(
        self,
        stop: asyncio.Event,
        *,
        until: datetime | None = None,
        watch: SettingsWatch | None = None,
    ) -> bool:
        """Start, then run heartbeats and jobs until ``stop`` (or the clock passes ``until``).
        ``True`` when it stopped because ``watch`` found a valid change of the owner's panel."""
        await self._tell_fall(await self._attendance.begin())
        asked = asyncio.create_task(self._attendance.until_asked(stop))
        try:
            changed = await self._run(stop, until, watch)
        except Exception as exc:
            own = raised_by(exc) == run_repo.OWN
            await self._attendance.end(
                Ending.DIED if own else Ending.STOPPED,
                f"{'the service broke' if own else 'an outside service failed'}: "
                f"{type(exc).__name__}",
            )
            raise
        else:
            await self._attendance.end(
                Ending.STOPPED, "restarting on new settings" if changed else "asked to stop"
            )
            return changed
        finally:
            asked.cancel()
            await self._attendance.leave()

    async def _run(
        self, stop: asyncio.Event, until: datetime | None, watch: SettingsWatch | None
    ) -> bool:
        await self.start()
        try:
            return await self._loop(stop, until, watch)
        finally:
            await self.close()

    async def _tell_fall(self, fell: Stretch | None) -> None:
        """Tell the owner the bot fell: a serious fault, which starts the clean days again."""
        if fell is None:
            return
        self._reporter.push(
            Alert(
                "service.fell",
                f"service.fell:{fell.stretch_id}",
                f"the service was last seen at {fell.seen_at.isoformat()}: {fell.detail}. The "
                "clean days that real money asks for start again",
                Severity.CRITICAL,
                self._clock.now(),
                condition=False,
                case="hung" if fell.cause is Ending.HUNG else "",
                facts={"seen": fell.seen_at},
            ),
            "startup",
        )
        await self._reporter.flush()

    async def _settings_changed(self, watch: SettingsWatch) -> bool:
        """Whether a valid change of the owner's panel waits; an invalid one is alerted."""
        found = await asyncio.to_thread(watch.check)
        if found.problem is not None:
            self._reporter.push(
                Alert(
                    "settings.invalid",
                    "settings.invalid",
                    f"{watch.owner_file.name} changed but the configuration would be invalid, so "
                    f"the settings in force stay: {found.problem}",
                    Severity.WARNING,
                    self._clock.now(),
                    facts={"file": watch.owner_file.name},
                ),
                SETTINGS,
            )
            await self._reporter.end_round(SETTINGS)
        elif found.changed:
            log.warning("the owner's settings changed: restarting on them")
            self._reporter.push(
                Alert(
                    "settings.applied",
                    "settings.applied",
                    f"{watch.owner_file.name} changed: the service restarts on the new settings "
                    "before its next job",
                    Severity.INFO,
                    self._clock.now(),
                    condition=False,
                    clears=("settings.invalid",),
                    facts={"file": watch.owner_file.name},
                ),
                SETTINGS,
            )
            await self._reporter.flush()
        return found.changed

    async def _loop(
        self, stop: asyncio.Event, until: datetime | None, watch: SettingsWatch | None
    ) -> bool:
        last = self._clock.now() if self._looked_until is None else self._looked_until
        beat = last if self._first_beat is None else self._first_beat
        while not stop.is_set():
            job = next_job(
                self._path.calendars,
                self._runtime,
                last,
                self._collect,
                self._source_plan,
                self._analysis,
            )
            wake = beat if job is None else min(beat, job.at)
            if self._late_run() is not None:
                wake = min(wake, self._clock.now())
            if until is not None and wake > until:
                return False
            await self._clock.sleep_until(wake, stop)
            if stop.is_set():
                return False
            if watch is not None and await self._settings_changed(watch):
                return True
            now = self._clock.now()
            fresh = timedelta(minutes=self._runtime.catch_up_minutes)
            # Every job due since the last pass, two at the same moment included. A heartbeat
            # that falls due goes first; a job left too late (the machine slept, or the jobs
            # before it ran long) is missed or made late, as at the start.
            jobs = self._jobs_between(last, now)
            newest = _newest(jobs)
            for due in jobs:
                if await self._finished(due):
                    continue
                if beat <= self._clock.now():
                    await self._beat()
                    beat = self._clock.now() + self._heartbeat
                if self._clock.now() - due.at <= fresh:
                    await self._covered_by(due)
                    beat = await self._run_beating(due, beat)
                elif newest.get(due.subject) == due:
                    await self._postpone(due)
                else:
                    await self._missed(
                        due, f"the service was asleep or busy at {due.at.isoformat()}"
                    )
            last = max(last, now)
            if beat <= self._clock.now():
                await self._beat()
                beat = self._clock.now() + self._heartbeat
            if (waited := self._late_run()) is not None:
                self._late.remove(waited)
                beat = await self._run_beating(waited, beat, late=True)
        return False

    async def _run_beating(self, job: Job, beat: datetime, *, late: bool = False) -> datetime:
        """Run ``job``; while a job other than a cycle runs (a collection, a source, the compute
        step, the analyst or the digest: none places an order), the heartbeat keeps its cadence
        beside it, so a long job (an option chain walk takes half an hour) neither starves the
        protective exits nor reads as a dead service. A cycle runs alone: it and the heartbeat
        both drive the executor. Returns when the next heartbeat is due."""
        if job.kind == CYCLE:
            await self._run_job(job)
            return beat
        task = asyncio.create_task(self._run_job(job, late=late))
        while True:
            wait = max((beat - self._clock.now()).total_seconds(), 0.0)
            done, _ = await asyncio.wait({task}, timeout=wait)
            if done:
                break
            source = self._hooks.source
            await self._beat()
            self._hooks.source = source
            beat = self._clock.now() + self._heartbeat
        await task
        return beat

    async def _beat(self) -> None:
        """A heartbeat, after the day's first refresh of IBKR's schedule and a re-read of the
        owner's manual incident file (an edit takes effect within one heartbeat)."""
        if self._refreshed != self._clock.now().date():
            await self._refresh_schedule()
        try:
            self._path.calendars.reload_manual_incidents()
        except CalendarError as exc:  # built without a data directory: nothing to re-read
            log.debug("no manual incident file to re-read", extra={"error": str(exc)})
        try:
            await self._read_halts()
        except Exception:  # the halt feed never stops the heartbeat; its last state stays
            log.exception("the halt feed could not be read")
        try:
            if (late := await self._path.modes.record_forced(actor="service")) is not None:
                log.warning("recorded a stand-down late", extra={"reason": late.reason})
        except Exception:  # the store still cannot take it: the file goes on holding the mode
            log.exception("a stand-down is not recorded yet")
        self._hooks.source = "heartbeat"
        try:
            await self._jobs.heartbeat()
        except Exception:  # a heartbeat that breaks never stops the service; the next one runs
            log.exception("a heartbeat failed")
        finally:
            self._hooks.source = None
        try:
            await self._tell_fall(await self._attendance.beat())
        except Exception:  # unwritten, the stretch reads as ended here: never as attended
            log.exception("the attendance could not be recorded")

    async def _read_halts(self) -> None:
        """The halt feed, when its refresh is due; repeated failures alert until a good read."""
        halts = self._halts
        if halts is None or not halts.due(self._clock.now()):
            return
        result = await halts.refresh()
        if result.alert:
            self._reporter.push(
                Alert(
                    "halts.feed_failing",
                    "halts.feed_failing",
                    f"the single-stock halt feed failed {result.failures} times in a row "
                    f"({result.error}); its last state, {result.incidents} halts, stays in force",
                    Severity.WARNING,
                    self._clock.now(),
                ),
                HALTS,
            )
        await self._reporter.end_round(HALTS)

    async def _run_job(self, job: Job, *, late: bool = False) -> None:
        self.ran.append(job)
        self._hooks.source = job.kind
        try:
            if job.kind == CYCLE and await self._paused(job):
                return
            if job.kind == CYCLE:
                result = await self._jobs.cycle(job.name, job.session_date)
                await self._after_cycle(result.status)
            elif job.kind == COLLECT:
                await self._collect_job(job, LATE_COLLECT_STEPS if late else COLLECT_STEPS)
            elif job.kind == SOURCE:
                await self._source_job(job)
            elif job.kind == COMPUTE:
                await self._compute_job(job)
            elif job.kind == ANALYST:
                await self._analyst_job(job)
            else:
                await self._jobs.digest(job.session_date)
        except Exception:  # a job that breaks never stops the service
            log.exception("a job failed", extra={"job": job.command})
        finally:
            self._hooks.source = None

    async def _paused(self, job: Job) -> bool:
        """Record a cycle the owner's pause skips; ``False`` when no pause holds."""
        pause = read_pause(self._path.data_dir / self._settings.paths.pause_flag)
        if not pause.on:
            return False
        record = RunRecord(
            self._path.worker,
            command=job.command,
            session_date=job.session_date,
            steps=(),
            now=self._clock.now,
        )
        await record.begin()
        record.outcomes.append(StepOutcome("paused", SKIPPED, pause.describe()))
        await record.finish()
        return True

    async def _collect_job(self, job: Job, steps: tuple[CollectStep, ...]) -> None:
        """One venue's collection after its close (``data/market/daily.py``)."""
        if self._collector is None or self._collect is None:  # pragma: no cover - never scheduled
            return
        venues = self._collect.venues_of(self._path.calendars, job)
        await self._collector.run(job.command, job.session_date, venues=venues, steps=steps)

    async def _source_job(self, job: Job) -> None:
        """One scheduled run of a source (``data/runner.py``); after a news source, the
        EventExtractor reads what is queued (``llm/extractor.py``), as a run of its own."""
        if self._sources is None or self._source_plan is None:  # pragma: no cover - never planned
            return
        source = self._source_plan.source_of(job)
        await self._sources.run_job(job.command, job.session_date, source)
        if self._extractor is None or self._settings.sources.provider(source).area != "news":
            return
        record = RunRecord(
            self._path.worker,
            command=EXTRACT,
            session_date=job.session_date,
            steps=(EXTRACT,),
            now=self._clock.now,
        )
        await record.begin()
        await record.step(EXTRACT, self._extractor.run, _judge_extraction)
        await record.finish()

    async def _compute_job(self, job: Job) -> None:
        """The measurement store's compute step for the day's session (``orchestration/
        compute.py``): network-free, it refreshes the views the analyst reads."""
        if self._compute is None:  # pragma: no cover - never planned
            return
        await self._compute.run(ALL, as_of=job.session_date, dry_run=False, command=job.command)

    async def _analyst_job(self, job: Job) -> None:
        """The analyst over the fact sheet of the day it runs, then the weekly forecast panel
        (``orchestration/analyst.py``), as a run of its own. Not of the session's day: the run
        follows the night's sources past midnight UTC, and a read bounded by the session's day
        would leave out what they brought. A failure here never reaches the cycles: the job's
        exception stops at :meth:`_run_job`, and the run record says what happened."""
        if self._analyst is None:  # pragma: no cover - never planned
            return
        analyst = self._analyst
        panel = analyst.panel
        record = RunRecord(
            self._path.worker,
            command=job.command,
            session_date=job.session_date,
            steps=(ANALYST,) if panel is None else (ANALYST, PANEL),
            now=self._clock.now,
        )
        await record.begin()
        today = self._clock.now().date()
        await record.step(ANALYST, functools.partial(analyst.run, today), judge_analyst)
        if panel is not None:
            await record.step(PANEL, panel.run, judge_panel)
        await record.finish()

    async def _after_cycle(self, status: str) -> None:
        self._failures = self._failures + 1 if status in (ERROR, PARTIAL) else 0
        if self._failures < self._runtime.downgrade_after_failed_cycles:
            return
        self._failures = 0
        reason = (
            f"{self._runtime.downgrade_after_failed_cycles} decision cycles in a row ended in error"
        )
        stood = await self._path.modes.stand_down(actor="service", reason=reason)
        if stood.change is None and not stood.by_file:
            return
        was = (
            "mode -> shadow (held by the FORCED_SHADOW file: the store could not record it)"
            if stood.change is None
            else f"mode {stood.change.from_mode.value} -> shadow"
        )
        self._reporter.push(
            Alert(
                "service.downgraded",
                "service.downgraded",
                f"{was}: {reason}. Upgrading again is an owner command (obliskiq mode set).",
                Severity.CRITICAL,
                self._clock.now(),
                condition=False,
            ),
            "cycle",
        )
        await self._reporter.flush()

    # ── stop ──

    async def close(self) -> None:
        self._sweep_stop.set()
        if self._sweep is not None:
            with contextlib.suppress(Exception):
                await self._sweep
            self._sweep = None
        if self._path.session is not None:
            await self._path.session.stop_keepalive()
        try:
            write_heartbeat(
                self._path.data_dir / self._settings.paths.heartbeat_file,
                self._clock.now(),
                {"status": "stopped", "last_cycle": self._jobs.last_cycle},
            )
        except OSError:
            log.exception("the heartbeat file could not be written at the stop")
        await self._hooks.drain()
        await self._reporter.flush()
