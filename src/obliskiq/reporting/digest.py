"""The daily digest: mode, the book's breakers, NAV and its time-weighted return, capital,
positions, targets, the thesis book (open theses, withheld ideas with their reasons, the graded
record, the analyst's second opinions and their Brier scores), the reservation plan and its
reasons, open owner questions, unexplained cash, intents, fills, errors, venue status and health.

The service gathers it after the day's last cycle (``runtime.digest``) and sends it through the
notifier; ``obliskiq status`` prints the same gathering on demand. Everything it shows is read
from the store, the calendars and one survey of the book; it places nothing. A part that cannot be
read says so instead of being left out: an empty digest must never read as a healthy one.

Venue badges follow market-pulse-bot's language (its text_formatter.py ``PHASE_EMOJI``):
🟢 regular, 🔵 auction, 🟣 extended hours, 🔘 lunch, ⚫️ closed, ⚪️ no session today, and for a
venue blocked when it should trade 🚨 an incident, ♦️ an inconsistent schedule, 🔶 a disagreement
with IBKR's schedule, ❔ a date the calendar does not cover.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

from ..calendars.service import Calendars
from ..calendars.status import BlockReason
from ..capital.planner import ReservationPlan, ReservationPlanner
from ..capital.twr import TwrResult, account_twr
from ..config.schema import ObliskConfig
from ..data.events.filings import SOURCE as EVENTS_SOURCE
from ..data.health import source_health
from ..decision.breakers import BreakerReport, book_of, stored_report
from ..decision.rebalance_core import CoreRebalancer, RebalancePlan
from ..decision.rebalance_thesis import ThesisPlan, ThesisRebalancer
from ..domain.analyst import AnalystCall, OpinionScore, SecondOpinion
from ..domain.calendar import PhaseKind
from ..domain.capital import CashEvent, OwnerQuestion, QuestionState
from ..domain.core import RoleStatus
from ..domain.orders import (
    ExecutionMode,
    Fill,
    IntentState,
    ReconcileRun,
)
from ..domain.thesis import ENDED_STATES, OPEN_STATES, Thesis, ThesisLogEntry
from ..engines.options_sleeve.penalty import PenaltyLedger
from ..engines.thesis.grading import GroupRecord, PairRecord, opinion_record, pair_record, record
from ..errors import CalendarError, ObliskError
from ..execution.killswitch import KillSwitch
from ..execution.modes import Modes
from ..grid.events import events_summary
from ..grid.stock_screen import screen_summary
from ..jurisdiction.tax import TaxPolicy
from ..llm.extractor import month_start
from ..store import analyst as analyst_repo
from ..store import capital as capital_repo
from ..store import nav as nav_repo
from ..store import options as options_repo
from ..store import orders as repo
from ..store import runs as run_repo
from ..store import sources as source_repo
from ..store import theses as thesis_repo
from ..store import thesis_options as link_repo
from ..store.db import Store
from ..store.nav import NavReading
from ..store.orders import StoredIntent
from ..store.runs import RunRow
from ..store.worker import StoreWorker
from .bar import HuntReading, hunt_reading

#: A phase's badge (market-pulse-bot's PHASE_EMOJI).
PHASE_BADGE = {
    PhaseKind.REGULAR: "🟢",
    PhaseKind.OPENING_AUCTION: "🔵",
    PhaseKind.CLOSING_AUCTION: "🔵",
    PhaseKind.PRE_MARKET: "🟣",
    PhaseKind.POST_MARKET: "🟣",
    PhaseKind.LUNCH_BREAK: "🔘",
    PhaseKind.CLOSED: "⚫️",
}
NO_SESSION_BADGE = "⚪️"
#: Why a venue that should trade cannot, as a badge.
BLOCK_BADGE = {
    BlockReason.INCIDENT_OVERLAP: "🚨",
    BlockReason.INCIDENT_FILE_INVALID: "🚨",
    BlockReason.SCHEDULE_INCONSISTENT: "♦️",
    BlockReason.SOURCE_DISAGREEMENT: "🔶",
    BlockReason.CALENDAR_NOT_COVERED: "❔",
    BlockReason.UNKNOWN_VENUE: "❔",
    BlockReason.NO_TRADABLE_WINDOW: "♦️",
}
#: Run statuses the digest lists as errors.
FAILED_RUNS = frozenset({"error", "partial", "interrupted"})


@dataclass(frozen=True, slots=True)
class VenueLine:
    """A venue now: its badge, what it is doing, and whether it is blocked when it should trade."""

    venue: str
    badge: str
    text: str
    blocked: bool
    #: Why it is blocked.
    reason: BlockReason | None = None


def venue_line(calendars: Calendars, mic: str, at: datetime) -> VenueLine:
    try:
        day = calendars.session_day(mic, at)
        status = calendars.venue_status(mic, day)
    except CalendarError as exc:
        reason = BlockReason.CALENDAR_NOT_COVERED
        return VenueLine(mic, BLOCK_BADGE[reason], str(exc), True, reason)
    if status.reason is BlockReason.NOT_A_SESSION:
        return VenueLine(mic, NO_SESSION_BADGE, f"no session on {day.isoformat()}", False)
    if status.reason is not None:
        badge = BLOCK_BADGE.get(status.reason, "❔")
        text = f"blocked: {status.reason.value} {status.detail}"
        return VenueLine(mic, badge, text, True, status.reason)
    phase = calendars.phase_at(mic, at).phase
    return VenueLine(mic, PHASE_BADGE.get(phase, "❔"), phase.value, False)


@dataclass
class Digest:
    """What the digest shows; a part that could not be read holds why."""

    day: date
    at: datetime
    mode: ExecutionMode | None = None
    kill_on: bool = True
    reconcile: ReconcileRun | None = None
    nav: NavReading | None = None
    twr: TwrResult | None = None
    #: The breakers of the mode's book on its last stored reading.
    breakers: BreakerReport | None = None
    plan: RebalancePlan | None = None
    reservations: ReservationPlan | None = None
    theses: ThesisPlan | None = None
    #: The theses that ended today, each with the last entry of its log (why).
    ended: list[tuple[Thesis, ThesisLogEntry | None]] = field(default_factory=list)
    record: list[GroupRecord] = field(default_factory=list)
    #: The options theses are held as: the premium open positions put at risk, the sleeve's
    #: penalty balance, and each closed option beside its twin in the underlying, per direction.
    options: OptionBook | None = None
    #: The analyst's second opinions on the owner's open theses, and their graded record.
    opinions: list[tuple[Thesis, SecondOpinion, AnalystCall]] = field(default_factory=list)
    opinion_scores: list[OpinionScore] = field(default_factory=list)
    #: Each analyst segment's spend this month against its share of the budget, and in all
    #: (the cost of one resolved idea is the weekly report's, where the ledger is graded).
    llm_segments: list[str] = field(default_factory=list)
    #: The stock screen in one line (names listed, names left, its status).
    stock_screen: str | None = None
    #: The events collector's status, then the sheet's events in one line (filed in the window,
    #: lock-ups ahead, no source).
    events: list[str] = field(default_factory=list)
    #: The hunting share, the capital in theses and in the reserve, and the bar (D185, D193).
    hunt: HuntReading | None = None
    questions: list[OwnerQuestion] = field(default_factory=list)
    cash_events: list[CashEvent] = field(default_factory=list)
    intents: list[StoredIntent] = field(default_factory=list)
    fills: list[Fill] = field(default_factory=list)
    #: Executions in the account the bot did not order: counted, never shown as its own.
    foreign_fills: int = 0
    runs: list[RunRow] = field(default_factory=list)
    venues: list[VenueLine] = field(default_factory=list)
    health: list[str] = field(default_factory=list)
    alerts: dict[str, str] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class OptionBook:
    """The option side of the thesis book on a day, in the base currency: the positions and the
    penalty of the book the bot runs, and every option's comparison with its twin."""

    positions: int
    premium_at_risk: Decimal
    penalty_balance: Decimal
    pairs: tuple[PairRecord, ...]


def _option_book(
    store: Store, settings: ObliskConfig, day: date, mode: ExecutionMode | None
) -> OptionBook:
    ledger = PenaltyLedger(store, settings, mode=mode)
    return OptionBook(
        positions=len(options_repo.open_positions(store, as_of=day, mode=mode)),
        premium_at_risk=ledger.committed_premium(as_of=day),
        penalty_balance=ledger.balance(as_of=day),
        pairs=tuple(pair_record(link_repo.pairs(store, as_of=day))),
    )


async def gather_digest(
    settings: ObliskConfig,
    *,
    worker: StoreWorker,
    modes: Modes,
    kill: KillSwitch,
    rebalancer: CoreRebalancer,
    thesis: ThesisRebalancer,
    planner: ReservationPlanner,
    calendars: Calendars,
    venues: Sequence[str],
    health: Sequence[str],
    alerts: dict[str, str],
    now: Callable[[], datetime],
    policy: TaxPolicy | None = None,
) -> Digest:
    """Read everything the digest shows, as of ``now``; ``policy`` prices the year's tax beside
    the bar."""
    at = now()
    day = at.date()
    start = datetime.combine(day, time.min, tzinfo=UTC)
    digest = Digest(day=day, at=at, health=list(health), alerts=dict(alerts))
    try:
        digest.mode = await modes.current()
    except Exception as exc:  # a mode that cannot be read is shown as such
        digest.problems.append(f"the mode cannot be read: {exc}")
    digest.kill_on = await kill.is_on()
    digest.reconcile = await worker.run(repo.latest_reconciliation)
    window = timedelta(days=settings.runtime.status_report_days)
    series = await worker.run(nav_repo.nav_series, since=day - window, as_of=day)
    digest.nav = series[-1] if series else None
    digest.twr = await account_twr(worker, settings, since=day - window, as_of=day)
    if digest.mode is not None:
        try:
            digest.breakers = await worker.run(stored_report, settings, book_of(digest.mode), at=at)
        except Exception as exc:  # shown as unreadable, never left out
            digest.problems.append(f"the breakers cannot be read: {type(exc).__name__}")
        try:
            digest.plan = await rebalancer.survey(digest.mode)
        except ObliskError as exc:
            digest.problems.append(f"the book cannot be surveyed: {exc}")
        try:
            digest.reservations = await planner.survey(digest.mode)
        except ObliskError as exc:
            digest.problems.append(f"the reservations cannot be planned: {exc}")
        try:
            digest.theses = await thesis.survey(digest.mode)
        except ObliskError as exc:
            digest.problems.append(f"the thesis book cannot be surveyed: {exc}")
    if digest.mode is not None:
        try:
            digest.hunt = await worker.run(
                hunt_reading, settings, digest.mode, as_of=day, policy=policy
            )
        except Exception as exc:  # shown as unreadable, never left out
            digest.problems.append(f"the hunt cannot be measured: {type(exc).__name__}")
    digest.ended = await worker.run(_ended_today, day, start)
    grades = await worker.run(thesis_repo.grades, as_of=day)
    digest.record = record(grades, await worker.run(analyst_repo.thesis_segments))
    digest.options = await worker.run(_option_book, settings, day, digest.mode)
    given = await worker.run(analyst_repo.opinions, as_of=day)
    digest.opinion_scores = opinion_record(given, grades)
    digest.opinions = await worker.run(_open_opinions, given, day)
    digest.llm_segments = await worker.run(segment_lines, settings, at)
    try:
        digest.stock_screen = await worker.run(screen_summary, settings, as_of=day)
    except Exception as exc:  # shown as unreadable, never left out
        digest.problems.append(f"the stock screen cannot be read: {type(exc).__name__}")
    try:
        runs = await worker.run(source_repo.source_runs)
        sources = source_health(settings, runs, now=at)
        digest.events = [
            f"source {h.source}: {h.state.value}" + (f" ({h.reason})" if h.reason else "")
            for h in sources
            if h.source == EVENTS_SOURCE
        ]
        digest.events.append(await worker.run(events_summary, settings, as_of=day))
    except Exception as exc:  # shown as unreadable, never left out
        digest.problems.append(f"the events cannot be read: {type(exc).__name__}")
    digest.questions = await worker.run(
        lambda store: capital_repo.questions(store, states=[QuestionState.OPEN])
    )
    digest.cash_events = await worker.run(
        lambda store: capital_repo.cash_events(store, pending_only=True)
    )
    every = await worker.run(repo.intents_in_states, list(IntentState))
    digest.intents = sorted(
        (s for s in every if s.intent.created_at >= start), key=lambda s: s.intent.created_at
    )
    executions = await worker.run(repo.fills_between, since=start, as_of=at)
    ordered = {stored.coid for stored in every}
    digest.fills = [fill for fill in executions if fill.coid in ordered]
    digest.foreign_fills = len(executions) - len(digest.fills)
    digest.runs = [
        r for r in await worker.run(run_repo.runs_since, since=day) if r.started_at >= start
    ]
    digest.venues = [venue_line(calendars, mic, at) for mic in venues]
    return digest


def segment_lines(store: Store, settings: ObliskConfig, at: datetime) -> list[str]:
    """One line per analyst segment: its spend this month against its share, and in all."""
    llm = settings.llm
    spent_all: dict[str, float] = {}
    for label, spent in analyst_repo.label_spend(store, as_of=at.date()).items():
        name = label.split(" ", 1)[0]
        spent_all[name] = spent_all.get(name, 0.0) + spent
    lines = []
    for name in llm.segment_order():
        share = float(llm.analyst.segments[name].budget_share) * llm.budget.monthly_usd
        month = analyst_repo.segment_spend(store, name, month_start(at))
        role = "trading" if name == llm.analyst.trading_segment else "shadow"
        lines.append(
            f"  analyst segment {name} ({role}): {month:.2f} of its {share:.2f} USD this month, "
            f"{spent_all.get(name, 0.0):.2f} USD in all"
        )
    return lines


def _open_opinions(
    store: Store, given: Sequence[tuple[SecondOpinion, AnalystCall]], day: date
) -> list[tuple[Thesis, SecondOpinion, AnalystCall]]:
    """The second opinions whose thesis the book still works on."""
    open_ = {t.thesis_id: t for t in thesis_repo.theses(store, as_of=day, states=OPEN_STATES)}
    return [
        (open_[opinion.thesis_id], opinion, call)
        for opinion, call in given
        if opinion.thesis_id in open_
    ]


def _ended_today(
    store: Store, day: date, start: datetime
) -> list[tuple[Thesis, ThesisLogEntry | None]]:
    ended = thesis_repo.theses(store, as_of=day, states=ENDED_STATES)
    return [
        (thesis, thesis_repo.latest_log(store, thesis.thesis_id))
        for thesis in ended
        if thesis.closed_at is not None and thesis.closed_at >= start
    ]


def _more(lines: list[str], items: Sequence[str], rows: int) -> None:
    lines.extend(items[:rows])
    if len(items) > rows:
        lines.append(f"  … and {len(items) - rows} more")


def render_digest(digest: Digest, *, rows: int, base_currency: str) -> tuple[str, str]:
    """``(subject, body)`` of the digest."""
    mode = "unreadable" if digest.mode is None else digest.mode.value
    failed = [run for run in digest.runs if run.status in FAILED_RUNS]
    blocked = [line for line in digest.venues if line.blocked]
    attention = (
        len(failed)
        + len(blocked)
        + len(digest.alerts)
        + len(digest.problems)
        + len(digest.questions)
        + len(digest.cash_events)
    )
    flag = f"{attention} need attention" if attention else "nothing needs attention"
    subject = f"ObliskIQ daily digest {digest.day.isoformat()} ({mode}): {flag}"
    lines = [f"Mode {mode} · kill switch {'ON' if digest.kill_on else 'off'}"]
    run = digest.reconcile
    lines.append(
        "Reconciliation: none yet"
        if run is None
        else f"Reconciliation: {run.status.value} at {run.at.isoformat()}"
    )
    nav = digest.nav
    lines.append(
        "NAV: no reading recorded"
        if nav is None
        else f"NAV: {nav.nav_base:,.2f} {nav.currency} (read {nav.as_of.isoformat()})"
    )
    twr = digest.twr
    if twr is not None:
        lines.append(
            f"Time-weighted return: {twr.value:.2%} from {twr.since} to {twr.until}"
            if twr.value is not None
            else f"Time-weighted return: not measured ({twr.reason})"
        )
    lines += breaker_lines(digest.breakers)
    plan = digest.plan
    lines.append("")
    lines.append("Book (targets, positions):")
    if plan is None:
        lines.append("  not surveyed")
    else:
        if plan.capital is not None:
            c = plan.capital
            lines.append(
                f"  managed {c.managed:,.2f} {base_currency} ({c.detail}); reserved "
                f"{c.reserved:,.2f}, unmanaged {c.unmanaged:,.2f}, investable {c.investable:,.2f}"
            )
        if plan.idle is not None:
            lines.append(f"  {plan.idle.line()}")
        if plan.portfolio is not None:
            portfolio = plan.portfolio
            lines.append(f"  core variant {portfolio.variant}: {portfolio.trigger.value}")
            lines += [
                f"  {role.role}: {role.status.value}, target {role.target_weight:.1%}"
                for role in portfolio.roles
                if role.status is not RoleStatus.FILLED
            ]
        if plan.blocked is not None:
            lines.append(f"  no rebalance now: {plan.blocked}")
        for decision in plan.decisions:
            value = "unvalued" if decision.value is None else f"{decision.value:,.2f}"
            weight = (
                ""
                if decision.value is None or plan.capital is None or plan.capital.managed == 0
                else f" ({decision.value / plan.capital.managed:.1%})"
            )
            lines.append(
                f"  {decision.role} {decision.symbol}: held {decision.held} = {value}{weight}; "
                f"target {decision.weight:.0%} = {decision.target:,.2f}; {decision.action}"
            )
    lines += thesis_lines(digest, rows)
    lines += capital_lines(digest, rows)
    lines.append("")
    lines.append(f"Intents today ({len(digest.intents)}):")
    _more(
        lines,
        [
            f"  {s.intent.created_at.strftime('%H:%M')} {s.intent.side.value} "
            f"{s.intent.terms.quantity or s.intent.terms.cash_quantity} conid {s.intent.conid} "
            f"{s.intent.role.value}: {s.intent.state.value}"
            for s in digest.intents
        ],
        rows,
    )
    lines.append(f"Fills today ({len(digest.fills)}):")
    _more(
        lines,
        [
            f"  {f.executed_at.strftime('%H:%M')} {f.side.value} {f.quantity} conid {f.conid} at "
            f"{f.price}{' (simulated)' if f.simulated else ''}"
            for f in digest.fills
        ],
        rows,
    )
    if digest.foreign_fills:
        lines.append(f"Fills today the bot did not order: {digest.foreign_fills}")
    lines.append(f"Runs today ({len(digest.runs)}), errors ({len(failed)}):")
    _more(lines, [_run_line(r) for r in failed], rows)
    lines.append("")
    lines.append("Venues:")
    lines += [f"  {v.badge} {v.venue} {v.text}" for v in digest.venues]
    lines.append("")
    lines.append("Health:")
    lines += [f"  {item}" for item in digest.health]
    lines += [f"  cannot read: {problem}" for problem in digest.problems]
    if digest.alerts:
        lines.append(f"Open alerts ({len(digest.alerts)}):")
        _more(lines, [f"  {kind}: {key}" for key, kind in digest.alerts.items()], rows)
    return subject, "\n".join(lines)


def breaker_lines(report: BreakerReport | None) -> list[str]:
    """Each breaker's state (``n/a`` below the minimum observations), as the digest and
    ``obliskiq status`` show it; an unread report says so."""
    if report is None:
        return ["Breakers: not read"]
    return [f"Breakers ({report.book} book):", *(f"  {line}" for line in report.lines())]


def _run_line(run: RunRow) -> str:
    error = run.detail.get("error") or run.detail.get("interrupted") or ""
    failing = [
        f"{step.get('step')}: {step.get('status')} {step.get('reason', '')}".strip()
        for step in run.detail.get("steps", [])
        if isinstance(step, dict) and step.get("status") in FAILED_RUNS
    ]
    tail = "; ".join([*failing, str(error)] if error else failing)
    return f"  {run.started_at.strftime('%H:%M')} {run.command} {run.status}: {tail}"


def _option_lines(book: OptionBook | None) -> list[str]:
    """Premium at risk, the penalty balance and the record of each option beside its twin."""
    if book is None:
        return ["  options: not read"]
    lines = [
        f"  options: premium at risk {book.premium_at_risk:.2f} in {book.positions} "
        f"position(s), penalty balance {book.penalty_balance:.2f}"
    ]
    if not book.pairs:
        lines.append("  option record: no option has closed")
    for pair in book.pairs:
        waiting = f", {pair.twins_open} twin(s) still running" if pair.twins_open else ""
        lines.append(
            f"  option record, {pair.direction}: {pair.closed} closed on {pair.premium:.2f} of "
            f"premium made {pair.option_pnl:+.2f}; {pair.twins_closed} twin(s) in the underlying "
            f"at the base size made {pair.twin_pnl:+.2f}{waiting}"
        )
    return lines


def thesis_lines(digest: Digest, rows: int) -> list[str]:
    """The thesis book: its open theses (a withheld idea with its reason), the ideas that ended
    today and why, and the graded record per source and conviction."""
    lines = ["", "Thesis book:"]
    plan = digest.theses
    if plan is None:
        lines.append("  not surveyed")
    else:
        lines += [f"  {line.strip()}" for line in plan.render().splitlines()[1:]]
    if digest.hunt is not None:
        lines += [f"  {line}" for line in digest.hunt.lines()]
    _more(
        lines,
        [
            f"  {thesis.ref} {thesis.instrument.symbol} {thesis.state.value} today: "
            f"{'no reason logged' if last is None else last.detail}"
            for thesis, last in digest.ended
        ],
        rows,
    )
    if not digest.record:
        lines.append("  record: no thesis has closed")
    lines += [
        f"  record, {group.group}: {group.closed} closed, {group.reached} reached their target, "
        f"mean payoff {group.mean_payoff:.2%} against {group.mean_stated_payoff:.2%} stated"
        f"{group.basis}"
        for group in digest.record
    ]
    lines += _option_lines(digest.options)
    _more(
        lines,
        [
            f"  second opinion on {thesis.ref} {thesis.instrument.symbol} ({call.label}): "
            f"{opinion.probability:.0%} that it reaches its target. {opinion.critique}"
            for thesis, opinion, call in digest.opinions
        ],
        rows,
    )
    lines += [
        f"  second opinions graded, {score.segment}: {score.graded}, mean Brier score "
        f"{score.brier:.3f} (0 is a certain, right call; 0.25 a coin's)"
        for score in digest.opinion_scores
    ]
    lines += digest.llm_segments
    if digest.stock_screen is not None:
        lines.append(f"  {digest.stock_screen}")
    lines += [f"  {line}" for line in digest.events]
    return lines


def capital_lines(digest: Digest, rows: int) -> list[str]:
    """The reservation plan and its reasons, the open questions and the unexplained cash."""
    lines: list[str] = []
    plan = digest.reservations
    if plan is not None and (plan.lines or plan.blocked is not None):
        lines.append("")
        lines.append("Withdrawals (reservation plan):")
        lines += [f"  {line}" for line in plan.render().splitlines()[1:]]
    if digest.questions:
        lines.append("")
        lines.append(f"Questions waiting for you ({len(digest.questions)}):")
        _more(
            lines,
            [
                f"  Q{q.question_id} by {q.deadline.isoformat()} (default {q.default}): "
                f"{q.context}; options {', '.join(o.key for o in q.options)}"
                for q in digest.questions
            ],
            rows,
        )
    if digest.cash_events:
        lines.append("")
        lines.append(f"Unexplained cash, new buys frozen ({len(digest.cash_events)}):")
        lines += [
            f"  E{e.event_id}: {e.amount} {e.currency} since {e.detected_at.isoformat()}; "
            f"classify with `obliskiq cash classify E{e.event_id} <kind> "
            "--in-book|--outside-book --confirm`"
            for e in digest.cash_events
        ]
    return lines
