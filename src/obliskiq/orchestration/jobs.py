"""The service's jobs: a decision cycle, the heartbeat and the daily digest (MASTER_PLAN §5.14).

**A decision cycle** is one run record of six guarded steps: ``nav`` (today's NAV row and the
day's exchange rates, ``orchestration/nav.py``; the broker is then reconciled, so the book is
valued on every fill so far), ``breakers`` (the managed book's reading, the
day's close at ``portfolio_circuit_breaker.close_cycle``, and the book's breakers,
``decision/breakers.py``: a tripped rolling-month breaker freezes new buys and alerts; a tripped
hard breaker stands the mode down to shadow, latches and alerts, and the rest of the cycle runs
in shadow), ``reserve`` (the owner questions whose deadline
passed take their default, then the reservation planner's survey, questions and today's sales,
``capital/planner.py``), ``thesis`` (the thesis book's entries, exits and funding sales, as
intents, ``decision/rebalance_thesis.py``), ``rebalance`` (the core engine's target portfolio
against the book, as intents, ``decision/rebalance_core.py``: after the thesis book, so what it
approved has left the reserve's budget, D195) and ``execute`` (the executor's cycle: sync, settle
exits, expire, follow fills, reprice, place with funding, protect, repatriate, reconcile). A dry
run reads and plans, and writes nothing: no NAV row, no run record, no question, no intent, no
order. The owner hears a run summary when a cycle did something or something failed, and every
question the planner asks.

**The split guard** (``orchestration/share_guard.py``) looks first in both the heartbeat and the
cycle, where it runs before the reconciliation: what is compared, decided and sent is on the
shares of today.

**The off-hours alarm** (``orchestration/market_alarm.py``), when the owner has turned it on, looks
next in both: what it stops is stopped before anything is decided or sent.

**The heartbeat** (every ``runtime.heartbeat_seconds``): the executor's cycle over the intents
already made, so reprices keep their pace, a staged intent goes out as its venue opens, a fill
(one a restart's cOID lookup found included) is followed and its holding registered, the stops are
checked and the broker is reconciled; then the tax book takes the new fills (``tax/book.py``);
then stuck intents, venues blocked when they should trade, the broker session, the health file
(with each source's health, ``data/runner.py``) and the ping. Every condition it finds is
alerted once while it holds (``reporting/alerts.py``).

**The digest** gathers and sends the day's report (``reporting/digest.py``).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import functools
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import SecretStr

from .. import __version__
from ..capital.planner import PlannerActions, ReservationPlan
from ..config.changes import settings_fingerprint
from ..config.schema import ObliskConfig
from ..data.health import source_health
from ..decision.breakers import BREAKER_ACTOR, UNREADABLE, BreakerReport
from ..decision.ended_contracts import EndedContracts
from ..decision.rebalance_core import CoreRebalancer, RebalancePlan
from ..decision.rebalance_thesis import ThesisPlan, ThesisRebalancer
from ..domain.capital import OwnerQuestion, WithdrawalReservation
from ..domain.orders import (
    TERMINAL_STATES,
    ExecutionMode,
    IntentRole,
    IntentState,
    OrderIntent,
    ReconcileStatus,
)
from ..env import repository_root
from ..execution.executor import CycleReport
from ..execution.runtime import OrderPath
from ..logging_setup import get_logger
from ..reporting import brief
from ..reporting.alerts import Alert, Severity, condition_key
from ..reporting.board import build_board, read_patterns, write_board, write_text_atomically
from ..reporting.dashboard import render_dashboard
from ..reporting.digest import Digest, gather_digest, render_digest, venue_line
from ..reporting.names import Names
from ..reporting.reporter import Reporter
from ..reporting.spanish import money
from ..reporting.summary import CycleSummary, format_cycle
from ..research.patterns import REGISTRY_PATH
from ..scoreboard.run import PerformanceView
from ..scoreboard.run import performance as scoreboard_performance
from ..store import capital as capital_repo
from ..store import orders as repo
from ..store import scoreboard as scoreboard_repo
from ..store import sources as source_repo
from .health import ping, write_heartbeat
from .market_alarm import AlarmRound
from .nav import NavCollector, NavOutcome
from .parts import CapitalParts
from .runlog import DEGRADED, ERROR, OK, PARTIAL, SKIPPED, RunRecord, StepOutcome
from .scoreboard_jobs import ScoreboardJobs
from .share_guard import ShareRound

log = get_logger("orchestration.jobs")

#: The run log's names for the steps of a cycle and of the digest.
CYCLE_STEPS = ("nav", "breakers", "reserve", "thesis", "rebalance", "execute")
DIGEST_STEPS = ("digest", "dashboard")
#: Alert sources: the job whose rounds raise and clear a condition.
HEARTBEAT = "heartbeat"
CYCLE = "cycle"
#: The broker session's own alerts (a lost session, a failed re-login): raised by the session as
#: they happen, cleared by a heartbeat that finds the session authenticated, unless they were
#: raised since the last one that did.
SESSION_ALERTS = "session"
#: The session state that clears them.
AUTHENTICATED = "authenticated"


@dataclass
class CycleResult:
    """What one cycle did."""

    status: str
    plan: RebalancePlan | None = None
    made: list[OrderIntent] = field(default_factory=list)
    report: CycleReport | None = None
    nav: NavOutcome | None = None
    breakers: BreakerReport | None = None
    reservations: ReservationPlan | None = None
    planner: PlannerActions | None = None
    theses: ThesisPlan | None = None


class Jobs:
    """Runs a cycle, a heartbeat or a digest over an assembled order path; after the digest, the
    scoreboard's runs."""

    def __init__(
        self,
        settings: ObliskConfig,
        *,
        path: OrderPath,
        rebalancer: CoreRebalancer,
        thesis: ThesisRebalancer,
        capital: CapitalParts,
        nav: NavCollector,
        reporter: Reporter,
        data_dir: Path,
        venues: Sequence[str],
        session_state: Callable[[], str],
        now: Callable[[], datetime],
        ping_url: SecretStr | None = None,
        scoreboard: ScoreboardJobs | None = None,
        alarm: AlarmRound | None = None,
        shares: ShareRound,
        ended: EndedContracts,
    ) -> None:
        self._settings = settings
        self._scoreboard = scoreboard
        self._alarm = alarm
        self._shares = shares
        self._ended = ended
        self._path = path
        self._rebalancer = rebalancer
        self._thesis = thesis
        self._capital = capital
        self._nav = nav
        self._reporter = reporter
        self._data_dir = data_dir
        self._venues = tuple(venues)
        self._session_state = session_state
        self._now = now
        self._ping_url = ping_url
        self._heartbeat_file = data_dir / settings.paths.heartbeat_file
        self._fingerprint = settings_fingerprint(settings)
        self._digest: Digest | None = None
        self._zone = ZoneInfo(settings.reporting.timezone)
        self._names = Names.of(path.directory, settings)
        self._stuck = timedelta(minutes=settings.runtime.stuck_after_minutes)
        self._reset_done = False
        self.last_heartbeat: datetime | None = None
        self.last_cycle: str = "none yet"

    @property
    def venues(self) -> tuple[str, ...]:
        return self._venues

    # ── the cycle ──

    async def _reset_suppressed(self, mode: ExecutionMode) -> None:
        """Once per process, before the first placement in a writing mode: IBKR re-enables every
        warning a user suppressed, so none is accepted without the reply policy (D49)."""
        if self._reset_done or mode is ExecutionMode.SHADOW:
            return
        await self._path.orders.reset_suppressed()
        self._reset_done = True

    async def cycle(self, name: str, session_date: date, *, dry_run: bool = False) -> CycleResult:
        """One decision cycle; ``dry_run`` plans and writes nothing."""
        path = self._path
        result = CycleResult(status=ERROR)
        record = RunRecord(
            path.worker,
            command=f"cycle:{name}",
            session_date=session_date,
            steps=CYCLE_STEPS,
            now=self._now,
            dry_run=dry_run,
        )
        await record.begin()
        try:
            mode = await path.modes.current()
            result.nav = await record.step("nav", lambda: self._read_nav(dry_run), _judge_nav)
            if not dry_run:
                await self._shares.run()
                await self._reconcile()
                await self._let_go(mode)
                if self._alarm is not None:
                    await self._alarm.run()
            watched = await record.step(
                "breakers", lambda: self._watch(mode, name, dry_run=dry_run), _judge_breakers
            )
            if watched is not None:
                result.breakers, mode = watched

            async def reserve() -> tuple[ReservationPlan, PlannerActions]:
                if not dry_run:
                    for answered in await self._capital.questions.expire_due():
                        reservation = await path.worker.run(
                            capital_repo.get_reservation, answered.question.reservation_id
                        )
                        self._question_expired(answered.question, answered.effect, reservation)
                plan = await self._capital.planner.survey(mode)
                if dry_run:
                    return plan, PlannerActions()
                return plan, await self._capital.planner.apply(plan)

            reserved = await record.step(
                "reserve", reserve, lambda done: _judge_reserve(done, dry_run=dry_run)
            )
            if reserved is not None:
                result.reservations, result.planner = reserved
                self._reservation_alerts(*reserved)

            # The thesis book decides before the reserve: an idea takes free cash first, and
            # what it approves leaves the reserve's budget before the reserve deploys (D195).
            async def theses() -> tuple[ThesisPlan, list[OrderIntent]]:
                plan = await self._thesis.survey(mode, rehearsal=dry_run)
                return plan, [] if dry_run else await self._thesis.apply(plan)

            booked = await record.step(
                "thesis", theses, lambda done: _judge_theses(done, dry_run=dry_run)
            )
            if booked is not None:
                result.theses = booked[0]
                result.made = list(booked[1])

            async def rebalance() -> tuple[RebalancePlan, list[OrderIntent]]:
                plan = await self._rebalancer.survey(mode, rehearsal=dry_run)
                return plan, [] if dry_run else await self._rebalancer.apply(plan)

            planned = await record.step(
                "rebalance", rebalance, lambda done: _judge_plan(done, dry_run=dry_run)
            )
            if planned is not None:
                result.plan = planned[0]
                result.made = [*result.made, *planned[1]]
            if dry_run:
                record.outcomes.append(StepOutcome("execute", SKIPPED, "dry run"))
            else:
                await self._reset_suppressed(mode)
                result.report = await record.step("execute", path.executor.cycle, _judge_cycle)
        except Exception as exc:  # the mode unreadable, the store failing: the run itself broke
            log.exception("a cycle failed", extra={"cycle": name})
            result.status = await record.finish(exc)
            await self._notify_cycle(name, mode=None, result=result, errors=(repr(exc),))
            return result
        result.status = await record.finish()
        self.last_cycle = f"{name} {result.status} at {self._now().isoformat()}"
        if not dry_run:
            errors = tuple(
                f"{o.name}: {o.reason}" for o in record.outcomes if o.status in (ERROR, DEGRADED)
            )
            await self._notify_cycle(name, mode=mode, result=result, errors=errors)
        return result

    async def _reconcile(self) -> None:
        """The broker's fills and positions taken into the store before the book is valued: an
        order that filled while the service was stopped, or since the last heartbeat, moves the
        book's cash and its holdings together (DECISIONS D219). It is also the fresh run a plan
        that adds risk needs. A failure is logged; the freeze and the reading then say why."""
        try:
            await self._path.reconciler.run()
        except Exception:
            log.exception("the reconciliation before the cycle failed")

    async def _let_go(self, mode: ExecutionMode) -> None:
        """The simulated book's holdings whose contract no longer exists, sold before the book is
        valued (``decision/ended_contracts.py``). A failure is logged: they stay as they are."""
        try:
            found = await self._ended.settle(mode)
        except Exception:
            log.exception("the ended contracts could not be looked at")
            return
        for ended in found:
            self._reporter.push(
                Alert(
                    "shares.ended",
                    f"shares.ended:{ended.conid}",
                    f"the simulated book let go of {ended.units} {ended.symbol} at "
                    f"{ended.price}: {ended.why}",
                    Severity.INFO,
                    self._now(),
                    condition=False,
                    conid=ended.conid,
                ),
                CYCLE,
            )

    async def _read_nav(self, dry_run: bool) -> NavOutcome:
        """Today's NAV row and, from the same ledger read, the day's exchange rates (the rates a
        fill of the day is valued at for tax)."""
        outcome = await self._nav.collect(dry_run=dry_run)
        if not dry_run and outcome.cash is not None:
            await self._capital.tax.note_rates(outcome.cash)
        return outcome

    async def _watch(
        self, mode: ExecutionMode, cycle: str, *, dry_run: bool
    ) -> tuple[BreakerReport, ExecutionMode]:
        """The book's reading and its breakers, and the mode the rest of the cycle runs in: a
        hard breaker that trips stands the mode down to shadow, latches and alerts; a frozen or
        unreadable book alerts while it holds. A dry run reads and judges only."""
        breakers = self._capital.breakers
        report = await breakers.observe(mode, close=breakers.closes(cycle), dry_run=dry_run)
        if dry_run:
            return report, mode
        at = self._now()
        if report.newly_tripped:
            reason = f"the hard breaker tripped: {report.hard.reason}"
            # The stand-down first: it must hold even if the latch cannot be written.
            stood = await self._path.modes.stand_down(actor=BREAKER_ACTOR, reason=reason)
            self._reporter.push(
                Alert(
                    "breaker.hard_tripped",
                    f"breaker.hard_tripped:{report.book}",
                    (
                        "the shadow book is stood down"
                        if mode is ExecutionMode.SHADOW
                        else f"mode {mode.value} -> shadow"
                    )
                    + (
                        " (held by the FORCED_SHADOW file: the store could not record it)"
                        if stood.by_file
                        else ""
                    )
                    + f": {reason}. Nothing is sold. Look at the book, then reset the breaker "
                    "(obliskiq breakers reset) before upgrading again (obliskiq mode set).",
                    Severity.CRITICAL,
                    at,
                    condition=False,
                ),
                CYCLE,
            )
            await self._reporter.flush()
            await breakers.latch(report)
            return report, await self._path.modes.current()
        refused = report.breaker_refusal  # the alarm tells its own
        if refused is not None:
            unreadable = UNREADABLE in (report.rolling.status, report.hard.status)
            kind = "breaker.unreadable" if unreadable else "breaker.frozen"
            self._reporter.push(
                Alert(
                    kind,
                    f"{kind}:{report.book}",
                    f"new buys are refused: {refused}. Sales stay allowed and nothing is sold.",
                    Severity.WARNING if unreadable else Severity.CRITICAL,
                    at,
                ),
                CYCLE,
            )
        return report, mode

    def _question_expired(
        self, question: OwnerQuestion, effect: str, reservation: WithdrawalReservation | None
    ) -> None:
        self._reporter.push(
            Alert(
                "capital.question_expired",
                f"capital.question_expired:{question.question_id}",
                f"Q{question.question_id} had no answer by its deadline; its default "
                f"{question.default!r} applies: {effect}",
                Severity.WARNING,
                self._now(),
                condition=False,
                facts={
                    "number": str(question.question_id),
                    "default": brief.default_option(question, reservation),
                },
            ),
            CYCLE,
        )

    def _reservation_alerts(self, plan: ReservationPlan, actions: PlannerActions) -> None:
        at = self._now()
        lines = {line.reservation.reservation_id: line for line in plan.lines}
        for question in actions.asked:
            line = lines.get(question.reservation_id)
            reservation = None if line is None else line.reservation
            options = "; ".join(
                f"{o.key}: {o.label}" + ("" if o.key != question.default else " (the default)")
                for o in question.options
            )
            self._reporter.push(
                Alert(
                    "capital.question",
                    f"capital.question:{question.question_id}",
                    f"Q{question.question_id}: {question.context}. Options — {options}. Answer "
                    f"with `obliskiq questions answer {question.question_id} <option> --confirm` "
                    f"by {question.deadline.isoformat()}, or the default applies",
                    Severity.CRITICAL,
                    at,
                    condition=False,
                    facts={
                        "number": str(question.question_id),
                        "deadline": question.deadline,
                        "question": brief.question(
                            question,
                            reservation,
                            currency=self._settings.account.base_currency,
                            names=() if line is None else line.asked_about.get(question.kind, ()),
                        ),
                        "default": brief.default_option(question, reservation),
                    },
                ),
                CYCLE,
            )
        for short in plan.short:
            asked = short.reservation
            self._reporter.push(
                Alert(
                    "capital.reservation_short",
                    condition_key("capital.reservation_short", short.label),
                    f"{short.label}: {short.status}",
                    Severity.CRITICAL,
                    at,
                    facts={
                        "amount": money(asked.amount, asked.currency),
                        "due": asked.due_date,
                        "missing": money(short.shortfall, self._settings.account.base_currency),
                    },
                ),
                CYCLE,
            )

    async def _notify_cycle(
        self,
        name: str,
        *,
        mode: ExecutionMode | None,
        result: CycleResult,
        errors: tuple[str, ...],
    ) -> None:
        if result.status in (ERROR, PARTIAL):
            self._reporter.push(
                Alert(
                    "service.cycle_failed",
                    condition_key("service.cycle_failed", name),
                    f"cycle {name} ended {result.status}: {'; '.join(errors) or 'see the run log'}",
                    Severity.CRITICAL,
                    self._now(),
                    facts={
                        "cycle": brief.cycle_name(name),
                        "limit": str(self._settings.runtime.downgrade_after_failed_cycles),
                    },
                ),
                CYCLE,
            )
        if mode is not None:
            summary = CycleSummary(
                name=name,
                mode=mode,
                status=result.status,
                plan=result.plan,
                made=tuple(result.made),
                report=result.report,
                errors=errors,
            )
            if summary.eventful:
                await self._reporter.report(
                    *format_cycle(summary),
                    spanish=lambda: brief.cycle(
                        summary,
                        names=self._names,
                        currency=self._settings.account.base_currency,
                    ),
                )
        await self._reporter.end_round(CYCLE)

    # ── the heartbeat ──

    async def heartbeat(self) -> None:
        """One heartbeat: the open work, the stops, the conditions, the health file and ping."""
        path = self._path
        at = self._now()
        problems: list[str] = []
        await self._shares.run(tell=HEARTBEAT)
        if self._alarm is not None:
            await self._alarm.run(blind_to=HEARTBEAT)
        try:
            await path.executor.cycle()
        except Exception as exc:  # the heartbeat must outlive any one failure
            log.exception("the heartbeat's work failed")
            problems.append(f"{type(exc).__name__}: {exc}")
            self._reporter.push(
                Alert(
                    "service.heartbeat_failed",
                    "service.heartbeat_failed",
                    f"the heartbeat's work failed: {type(exc).__name__}: {exc}",
                    Severity.WARNING,
                    at,
                ),
                HEARTBEAT,
            )
        await self._take_fills(at, problems)
        try:
            await self._stuck_intents(at)
        except Exception as exc:  # the store failing: the health file still says so
            log.exception("the open intents could not be read")
            problems.append(f"the open intents cannot be read: {type(exc).__name__}: {exc}")
        self._blocked_venues(at)
        session = self._session_state()
        if session.startswith("lost"):
            self._reporter.push(
                Alert(
                    "session.session_lost",
                    "session.session_lost",
                    f"the broker session is {session}",
                    Severity.CRITICAL,
                    at,
                ),
                HEARTBEAT,
            )
        await self._reporter.end_round(HEARTBEAT)
        if session == AUTHENTICATED:
            await self._reporter.end_round(SESSION_ALERTS)
        await self._health(at, session, problems)
        self.last_heartbeat = at

    async def _take_fills(self, at: datetime, problems: list[str]) -> None:
        """The tax book takes the fills it has not taken yet, at the day's recorded rates."""
        tax = self._capital.tax
        try:
            await tax.note_rates(await self._capital.capital.cash())
            outcome = await tax.catch_up()
        except Exception as exc:  # the lots are not the heartbeat's to lose
            log.exception("the tax book could not take the fills")
            problems.append(f"the tax book failed: {type(exc).__name__}: {exc}")
            return
        if outcome.outside:
            log.info("fills outside the tax record", extra={"count": len(outcome.outside)})
        if outcome.incomplete:  # one message a pass, however many trades it took (D222)
            count = len(outcome.incomplete)
            several = count > 1
            self._reporter.push(
                Alert(
                    "tax.incomplete",
                    "tax.incomplete",
                    ("fills" if several else "a fill")
                    + " the tax lots cannot account for"
                    + (f" ({count})" if several else "")
                    + f": {'; '.join(outcome.incomplete)}. The tax of "
                    + ("those securities" if several else "that security")
                    + " is not estimated until its lots are complete",
                    Severity.WARNING,
                    at,
                    condition=False,
                    case="several" if several else "",
                    facts={"count": str(count)},
                ),
                HEARTBEAT,
            )
        for year in outcome.changed_years:
            self._reporter.push(
                Alert(
                    "tax.year_changed",
                    f"tax.year_changed:{year.tax_year}",
                    f"the tax of {year.tax_year}, already settled, was worked out again with what "
                    f"was learned since: {year.before:.2f} before, {year.after:.2f} now "
                    f"(`obliskiq tax report --year {year.tax_year}`)",
                    Severity.WARNING,
                    at,
                    condition=False,
                    facts={"year": str(year.tax_year)},
                ),
                HEARTBEAT,
            )
        if outcome.waiting is not None:
            self._reporter.push(
                Alert(
                    "tax.waiting",
                    condition_key("tax.waiting", outcome.waiting),
                    f"the tax lots wait: {outcome.waiting}",
                    Severity.INFO,
                    at,
                ),
                HEARTBEAT,
            )

    async def _stuck_intents(self, at: datetime) -> None:
        """An intent submitted with no answer, or open past its expiry, for ``stuck_after``."""
        open_states = [state for state in IntentState if state not in TERMINAL_STATES]
        for stored in await self._path.worker.run(repo.intents_in_states, open_states):
            intent = stored.intent
            if intent.role is IntentRole.PROTECTIVE:
                continue  # a resting stop's intent governs its modifies; it is never stuck
            history = await self._path.book.history(intent.intent_id)
            since = history[-1].at if history else intent.created_at
            unanswered = intent.state is IntentState.SUBMITTED and at - since > self._stuck
            overdue = at - intent.expires_at > self._stuck
            if unanswered or overdue:
                why = "submitted with no answer" if unanswered else "open past its expiry"
                self._reporter.push(
                    Alert(
                        "service.stuck_intent",
                        f"service.stuck_intent:{intent.intent_id}",
                        f"intent {intent.intent_id} ({intent.side.value} conid {intent.conid}) "
                        f"is {why} since {since.isoformat()}",
                        Severity.WARNING,
                        at,
                        case="unanswered" if unanswered else "",
                        intent_id=intent.intent_id,
                    ),
                    HEARTBEAT,
                )

    def _blocked_venues(self, at: datetime) -> None:
        for mic in self._venues:
            line = venue_line(self._path.calendars, mic, at)
            if line.blocked:
                self._reporter.push(
                    Alert(
                        "service.venue_blocked",
                        condition_key("service.venue_blocked", mic),
                        f"{line.badge} {mic} {line.text}",
                        Severity.WARNING,
                        at,
                        case="" if line.reason is None else line.reason.value,
                        facts={"venue": self._settings.venues[mic].name},
                    ),
                    HEARTBEAT,
                )

    async def _health(self, at: datetime, session: str, problems: list[str]) -> None:
        facts: dict[str, Any] = {
            "version": __version__,
            "status": "degraded" if problems else "ok",
            "session": session,
            "last_cycle": self.last_cycle,
            "problems": problems,
            "settings": self._fingerprint,
        }
        try:
            facts["mode"] = (await self._path.modes.current()).value
        except Exception as exc:
            facts["mode"] = f"unreadable ({type(exc).__name__})"
        facts["kill_switch"] = "on" if await self._path.kill.is_on() else "off"
        try:
            latest = await self._path.worker.run(repo.latest_reconciliation)
        except Exception as exc:
            facts["reconciliation"] = f"unreadable ({type(exc).__name__})"
        else:
            facts["reconciliation"] = "none yet" if latest is None else latest.status.value
        try:
            runs = await self._path.worker.run(source_repo.source_runs)
        except Exception as exc:
            facts["sources"] = f"unreadable ({type(exc).__name__})"
        else:
            facts["sources"] = {
                h.source: h.state.value for h in source_health(self._settings, runs, now=at)
            }
        try:
            write_heartbeat(self._heartbeat_file, at, facts)
        except OSError:
            log.exception("the heartbeat file could not be written")
        if self._ping_url is not None:
            await ping(self._ping_url, timeout=self._settings.runtime.health.ping_timeout_seconds)

    def health_lines(self) -> list[str]:
        beat = "none yet" if self.last_heartbeat is None else self.last_heartbeat.isoformat()
        return [
            f"last heartbeat {beat}",
            f"broker session {self._session_state()}",
            f"last cycle {self.last_cycle}",
        ]

    # ── the digest ──

    async def _dashboard(self, digest: Digest) -> bool:
        """The board and the dashboard from the day's digest, written beside the store; the
        dashboard is sent to the owner."""
        settings = self._settings
        day = digest.day
        window = timedelta(days=settings.runtime.status_report_days)
        try:
            performance: PerformanceView | str = await self._path.worker.run(
                scoreboard_performance, settings, since=day - window, as_of=day
            )
        except Exception as exc:  # shown as not measured, never left out
            performance = f"the performance cannot be measured: {type(exc).__name__}"
        shares = await self._path.worker.run(scoreboard_repo.current_shares)
        root = repository_root()
        patterns = (
            "no research registry beside this installation"
            if root is None
            else read_patterns(root / REGISTRY_PATH)
        )
        board = build_board(
            digest, settings, performance=performance, shares=shares, patterns=patterns
        )
        paths = settings.paths
        write_board(self._data_dir / paths.board, board)
        dashboard = self._data_dir / paths.dashboard
        write_text_atomically(dashboard, render_dashboard(board))
        return await self._reporter.report_file(
            f"ObliskIQ dashboard {day.isoformat()}", dashboard, spanish=lambda: brief.dashboard(day)
        )

    async def digest(self, session_date: date) -> str:
        """Gather and send the daily digest, as a run record of one step."""
        path = self._path
        record = RunRecord(
            path.worker,
            command="digest",
            session_date=session_date,
            steps=DIGEST_STEPS,
            now=self._now,
        )
        await record.begin()

        async def send() -> bool:
            digest = await gather_digest(
                self._settings,
                worker=path.worker,
                modes=path.modes,
                kill=path.kill,
                rebalancer=self._rebalancer,
                thesis=self._thesis,
                planner=self._capital.planner,
                calendars=path.calendars,
                venues=self._venues,
                health=self.health_lines(),
                alerts=self._reporter.book.active,
                now=self._now,
                policy=self._capital.tax.policy,
            )
            settings = self._settings
            rows, currency = settings.reporting.digest_rows, settings.account.base_currency
            subject, body = render_digest(digest, rows=rows, base_currency=currency)
            self._digest = digest
            return await self._reporter.report(
                subject,
                body,
                spanish=lambda: brief.digest(
                    digest,
                    rows=rows,
                    currency=currency,
                    zone=self._zone,
                    names=self._names,
                    venues={mic: venue.name for mic, venue in settings.venues.items()},
                ),
            )

        await record.step("digest", send, _judge_sent)
        if self._digest is not None:
            await record.step(
                "dashboard", functools.partial(self._dashboard, self._digest), _judge_dashboard
            )
            self._digest = None
        status = await record.finish()
        if self._scoreboard is not None:
            await self._scoreboard.after_digest(session_date)
        return status


def _judge_dashboard(sent: bool) -> StepOutcome:
    return StepOutcome(
        "dashboard",
        OK if sent else DEGRADED,
        "the board and the dashboard are written and the dashboard sent"
        if sent
        else "the board and the dashboard are written; the dashboard could not be sent",
    )


def _judge_nav(outcome: NavOutcome) -> StepOutcome:
    if outcome.reading is None:
        return StepOutcome("nav", ERROR, outcome.reason)
    return StepOutcome("nav", OK, outcome.reason)


def _judge_breakers(watched: tuple[BreakerReport, ExecutionMode]) -> StepOutcome:
    """Measured and clear is ok; a trip, a freeze or a breaker that cannot be read is degraded,
    so the owner hears of it and the cycle does not count as failed. What the off-hours alarm
    holds is among the lines: it works as meant and has told the owner itself."""
    report, mode = watched
    detail = {
        "book": report.book,
        "rolling": report.rolling.status,
        "hard": report.hard.status,
        "mode": mode.value,
    }
    if report.newly_tripped:
        return StepOutcome(
            "breakers",
            DEGRADED,
            f"forced shadow: the hard breaker tripped ({report.hard.reason})",
            detail,
        )
    refused = report.breaker_refusal
    if refused is not None:
        return StepOutcome("breakers", DEGRADED, f"new buys frozen: {refused}", detail)
    return StepOutcome("breakers", OK, "; ".join(report.lines()), detail)


def _judge_reserve(done: tuple[ReservationPlan, PlannerActions], *, dry_run: bool) -> StepOutcome:
    plan, actions = done
    detail = {
        "reservations": len(plan.lines),
        "sales_today": len(plan.sales_today),
        "intents": len(actions.intents),
        "questions": len(plan.to_ask),
    }
    if plan.blocked is not None:
        failed = plan.blocked.startswith(("the account cannot be read", "the account's net"))
        return StepOutcome("reserve", ERROR if failed else SKIPPED, plan.blocked, detail)
    if plan.problems:
        return StepOutcome("reserve", DEGRADED, "; ".join(plan.problems), detail)
    if not plan.lines:
        return StepOutcome("reserve", OK, "no open reservation", detail)
    made = "planned" if dry_run else f"{len(actions.intents)} sale(s) made"
    return StepOutcome("reserve", OK, f"{len(plan.lines)} reservation(s); {made}", detail)


def _judge_plan(planned: tuple[RebalancePlan, list[OrderIntent]], *, dry_run: bool) -> StepOutcome:
    plan, made = planned
    detail = {"trades": len(plan.trades), "intents": len(made)}
    if plan.blocked is None:
        if not dry_run and len(made) < len(plan.trades):
            unpriced = len(plan.trades) - len(made)
            return StepOutcome(
                "rebalance", DEGRADED, f"{unpriced} planned trade(s) could not be priced", detail
            )
        return StepOutcome("rebalance", OK, f"{len(plan.trades)} trade(s) planned", detail)
    # A deliberate stop (the kill switch, a freeze) skips the step; a read that failed is an error.
    failed = plan.blocked.startswith(("the account cannot be read", "the account's net"))
    return StepOutcome("rebalance", ERROR if failed else SKIPPED, plan.blocked, detail)


def _judge_theses(booked: tuple[ThesisPlan, list[OrderIntent]], *, dry_run: bool) -> StepOutcome:
    plan, made = booked
    detail = {"theses": len(plan.decisions), "trades": len(plan.trades), "intents": len(made)}
    if plan.blocked is not None:
        failed = plan.blocked.startswith(("the account cannot be read", "the account's net"))
        return StepOutcome("thesis", ERROR if failed else SKIPPED, plan.blocked, detail)
    if not dry_run and len(made) < len(plan.trades):
        unpriced = len(plan.trades) - len(made)
        return StepOutcome(
            "thesis", DEGRADED, f"{unpriced} planned trade(s) could not be priced", detail
        )
    return StepOutcome("thesis", OK, f"{len(plan.trades)} trade(s) planned", detail)


def _judge_cycle(report: CycleReport) -> StepOutcome:
    detail = {"steps": len(report.steps)}
    run = report.reconcile
    if run is not None and run.status is not ReconcileStatus.GREEN:
        findings = "; ".join(f"{f.kind}: {f.detail}" for f in run.findings if f.freezes)
        return StepOutcome(
            "execute", DEGRADED, f"reconciliation {run.status.value}: {findings}", detail
        )
    return StepOutcome("execute", OK, f"{len(report.steps)} action(s)", detail)


def _judge_sent(sent: bool) -> StepOutcome:
    if sent:
        return StepOutcome("digest", OK, "sent")
    return StepOutcome("digest", DEGRADED, "the digest could not be delivered")
