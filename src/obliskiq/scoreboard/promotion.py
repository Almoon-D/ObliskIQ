"""The operational promotion ladder L0 → L3 (MASTER_PLAN §5.19; ``config/defaults/scoreboard.yaml``
``promotion``).

* **L0 shadow**: the default.
* **L1 paper**: consecutive trading days of shadow with no unhandled error, clean reconciliation,
  no stuck intent and every daily reset re-logged unattended.
* **L2 live-small**: weeks of paper with no rail violation, order success and slippage inside
  their bounds, the breaker, kill and cash-flow drills passed, on a capped book whose stated
  size opens one normal idea within the thesis book's cost ceiling (DECISIONS D216).
* **L3 live**: months of live-small, a monthly scoreboard report, the owner's command.

**The live account has a store of its own** (``store/live_store.py``, DECISIONS D245), which the
paper account's record reaches as the gate read it there (:func:`paper_record`). On it there is no
paper level:

* **live-small** needs that record passed and read lately, some clean trading days of shadow on
  the live account itself, and the capital, read with the live account's own settings;
* **after a stand-down to shadow** the way back is to the level the account fell from, after a
  clean whole trading day (``promotion.return_days``) with the breaker reset.

The criteria are operational, not alpha: a pass says the machine ran cleanly, never that it
earns anything. Every criterion is passed, failed or **unmeasured**; an unmeasured one fails the
level, so **promotion never passes on missing data**. What must be clean (no error, every
reconciliation green, a run and a re-login every trading day) is read over the latest stretch of
the level's own length: its days, weeks or months in a row, not everything since the level was
entered. Every upgrade is still an owner command (``obliskiq mode set``); this module only says
whether the level's criteria are met.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from calendar import monthrange
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

from ..capital.entry import DAYS_PER_WEEK, Criterion
from ..capital.viability import FirstIdea
from ..config.schema_scoreboard import PromotionConfig
from ..domain.orders import ExecutionMode, ModeChange, fallen_from
from ..store.live_store import LiveStart, PaperEvidence
from ..store.scoreboard import DRILL_KINDS, Drill
from ..store.session_events import SessionEvent
from .tca import TcaReport

MONTHS_PER_YEAR = 12
#: The run statuses that are an unhandled error.
ERROR_STATUSES = frozenset({"error", "interrupted"})
#: The command of the monthly scoreboard run (``orchestration/jobs.py``).
MONTHLY_REPORT_COMMAND = "scoreboard:monthly"


@dataclass(frozen=True, slots=True)
class Verdict:
    """Whether ``target``'s criteria are met; an unmeasured criterion fails it."""

    target: ExecutionMode
    criteria: tuple[Criterion, ...]

    @property
    def passed(self) -> bool:
        return bool(self.criteria) and all(c.passed is True for c in self.criteria)

    def summary(self) -> str:
        if self.passed:
            return f"{self.target.value}: every criterion is met"
        failing = [c.name for c in self.criteria if c.passed is not True]
        return f"{self.target.value}: not met ({', '.join(failing)})"


@dataclass(frozen=True, slots=True)
class RunOutcome:
    session_date: date
    command: str
    status: str
    started_at: datetime


@dataclass(frozen=True, slots=True)
class Evidence:
    """What the store says about the current mode's period, read at ``now``. ``live_start`` and
    ``paper`` are the live account's store's: when it was started and what the paper account's
    said of its record (both ``None`` on any other)."""

    now: datetime
    mode: ExecutionMode
    changes: tuple[ModeChange, ...]
    sessions: tuple[date, ...]
    runs: tuple[RunOutcome, ...]
    reconciliations: tuple[tuple[datetime, str], ...]
    stuck_intents: int
    session_events: tuple[SessionEvent, ...]
    placed: int
    filled: int
    fills_without_clearance: int
    tca: TcaReport | None
    drills: tuple[Drill, ...]
    capped_book: bool
    first_idea: FirstIdea
    hard_breaker_tripped: bool
    live_start: LiveStart | None = None
    paper: PaperEvidence | None = None


def next_level(evidence: Evidence) -> ExecutionMode | None:
    """The level the account would go up to; ``None`` at the top of the ladder. On the live
    account's store, from shadow, the one a stand-down left or the first."""
    if evidence.live_start is not None and evidence.mode is ExecutionMode.SHADOW:
        return fallen_from(evidence.changes) or ExecutionMode.LIVE_SMALL
    return {
        ExecutionMode.SHADOW: ExecutionMode.PAPER,
        ExecutionMode.PAPER: ExecutionMode.LIVE_SMALL,
        ExecutionMode.LIVE_SMALL: ExecutionMode.LIVE,
    }.get(evidence.mode)


def mode_since(changes: Sequence[ModeChange], mode: ExecutionMode) -> datetime | None:
    """When the account last entered ``mode`` and has stayed in it since; ``None`` when the audit
    does not show it entering (the initial mode has no change to date it from)."""
    if not changes or changes[-1].to_mode is not mode:
        return None
    return changes[-1].at


def _months_between(first: datetime, last: datetime) -> int:
    months = (last.year - first.year) * MONTHS_PER_YEAR + last.month - first.month
    return months - (1 if last.day < first.day else 0)


def _months_before(at: datetime, months: int) -> datetime:
    year, month = divmod(at.year * MONTHS_PER_YEAR + at.month - 1 - months, MONTHS_PER_YEAR)
    day = min(at.day, monthrange(year, month + 1)[1])
    return at.replace(year=year, month=month + 1, day=day)


def _start_of(day: date) -> datetime:
    return datetime.combine(day, time.min, UTC)


def _clean_period(evidence: Evidence, since: datetime) -> list[Criterion]:
    """What must hold from ``since`` on. A run counts as an error by when it began, so the one
    that stood the account down is not held against the days after it."""
    days = [d for d in evidence.sessions if d >= since.date()]
    in_period = [r for r in evidence.runs if r.session_date >= since.date()]
    begun = [r for r in evidence.runs if r.started_at >= since]
    errors = [r for r in begun if r.status in ERROR_STATUSES]
    reconciled = [(at, status) for at, status in evidence.reconciliations if at >= since]
    dirty = [status for _, status in reconciled if status != "green"]
    return [
        Criterion(
            "no unhandled error",
            None if not begun else not errors,
            "no run recorded in the period"
            if not begun
            else f"{len(errors)} of {len(begun)} runs ended in error or were interrupted",
        ),
        Criterion(
            "clean reconciliation",
            None if not reconciled else not dirty,
            "no reconciliation in the period"
            if not reconciled
            else f"{len(dirty)} of {len(reconciled)} reconciliations were not green",
        ),
        Criterion(
            "no stuck intent",
            evidence.stuck_intents == 0,
            f"{evidence.stuck_intents} intents still working after their expiry",
        ),
        Criterion(
            "a run every trading day",
            None if not days else {r.session_date for r in in_period} >= set(days),
            f"{len({r.session_date for r in in_period} & set(days))} of {len(days)} sessions "
            "had a run",
        ),
    ]


RELOGIN = "every daily reset re-logged unattended"


def relogins(evidence: Evidence, since: datetime | None) -> Criterion:
    """L1's last criterion from the recorded session events (DECISIONS D172). IBKR's daily reset
    is detected, not scheduled (docs/knowledge/ibkr.md), and falls at midnight of the connecting
    region, the day before or of a trading day in UTC; so every whole trading day of the period
    needs a successful re-login on it or the day before, and no failed re-login may be left
    without a successful one after it. Every re-login recorded is the bot's own. Nothing recorded
    is unmeasured, never passed."""
    if since is None:
        return Criterion(RELOGIN, None, "the audit does not date the entry into shadow")
    events = [e for e in evidence.session_events if since <= e.at <= evidence.now]
    days = [d for d in evidence.sessions if since.date() < d <= evidence.now.date()]
    if not events:
        return Criterion(
            RELOGIN, None, "no broker session event is recorded in the period: nothing measured"
        )
    if not days:
        return Criterion(RELOGIN, None, "no whole trading day in the period yet")
    relogged = {e.at.date() for e in events if e.kind == "reauthenticated"}
    missed = [d for d in days if not {d, d - timedelta(days=1)} & relogged]
    last_failure = max((e.at for e in events if e.kind == "reauthentication_failed"), default=None)
    last_success = max((e.at for e in events if e.kind == "reauthenticated"), default=None)
    unrecovered = last_failure is not None and (last_success is None or last_success < last_failure)
    problems: list[str] = []
    if missed:
        problems.append(
            f"{len(missed)} of {len(days)} trading days without a re-login on the day or the day "
            f"before (first {missed[0].isoformat()})"
        )
    if unrecovered and last_failure is not None:
        problems.append(f"the re-login that failed at {last_failure.isoformat()} was not repaired")
    if problems:
        return Criterion(RELOGIN, False, "; ".join(problems))
    return Criterion(
        RELOGIN,
        True,
        f"re-logged unattended for each of {len(days)} trading days ({len(relogged)} "
        "days with a re-login)",
    )


def _shadow_days(
    evidence: Evidence, since: datetime | None, needed: int, *, entry_counts: bool, what: str
) -> list[Criterion]:
    """``needed`` trading days of shadow since ``since``, the latest of them clean and each with
    its re-login. ``entry_counts``: the day the account entered shadow is the first of them."""
    name = f"{needed} {'trading day' if needed == 1 else 'trading days'} of shadow{what}"
    if since is None:
        undated = "the audit does not date the entry into shadow"
        return [Criterion(name, None, undated), relogins(evidence, None)]
    first = since.date() if entry_counts else since.date() + timedelta(days=1)
    days = [d for d in evidence.sessions if d >= first]
    latest = _start_of(days[-needed]) if len(days) >= needed else since
    return [
        Criterion(
            name,
            len(days) >= needed,
            f"{len(days)} trading days since {since.date().isoformat()}",
        ),
        *_clean_period(evidence, max(since, latest)),
        # A day's reset may fall on the evening before it.
        relogins(evidence, max(since, latest - timedelta(days=1))),
    ]


def _capital(evidence: Evidence) -> list[Criterion]:
    return [
        Criterion(
            "a capped book",
            evidence.capped_book,
            "capital.mode is cap: live-small trades a book of a stated size"
            if evidence.capped_book
            else "capital.mode is not cap: live-small would manage the whole account",
        ),
        Criterion(
            "the capital opens one normal idea",
            evidence.first_idea.opens,
            evidence.first_idea.detail,
        ),
    ]


def _breaker(evidence: Evidence) -> list[Criterion]:
    if not evidence.hard_breaker_tripped:
        return []
    return [Criterion("the hard breaker is not latched", False, "it is latched")]


def _not_in(mode: ExecutionMode, evidence: Evidence) -> tuple[Criterion, ...]:
    return (
        Criterion(
            f"the account is in {mode.value}",
            False,
            f"it is in {evidence.mode.value}: the ladder is climbed one level at a time",
        ),
    )


def paper_record(evidence: Evidence, promotion: PromotionConfig) -> tuple[Criterion, ...]:
    """What the paper account's record must show before real money, whatever the capital."""
    if evidence.mode is not ExecutionMode.PAPER:
        return _not_in(ExecutionMode.PAPER, evidence)
    criteria = _breaker(evidence)
    since = mode_since(evidence.changes, ExecutionMode.PAPER)
    weeks = None if since is None else (evidence.now - since).days // DAYS_PER_WEEK
    criteria.append(
        Criterion(
            f"{promotion.paper_weeks} weeks of paper",
            None if weeks is None else weeks >= promotion.paper_weeks,
            "the audit does not date the entry into paper"
            if weeks is None
            else f"{weeks} weeks since {since.date().isoformat() if since else ''}",
        )
    )
    if since is not None:
        latest = evidence.now - timedelta(days=promotion.paper_weeks * DAYS_PER_WEEK)
        criteria += _clean_period(evidence, max(since, latest))
    criteria.append(
        Criterion(
            "no rail violation",
            evidence.fills_without_clearance == 0,
            f"{evidence.fills_without_clearance} broker fills of an intent with no spent clearance",
        )
    )
    enough = evidence.placed >= promotion.min_orders
    rate = Decimal(evidence.filled) / evidence.placed if enough else None
    criteria.append(
        Criterion(
            f"order success at least {promotion.order_success_min}",
            None if rate is None else rate >= promotion.order_success_min,
            f"{evidence.filled} of {evidence.placed} orders placed filled"
            + ("" if enough else f" (at least {promotion.min_orders} needed)"),
        )
    )
    tca = evidence.tca
    criteria.append(
        Criterion(
            "slippage within the cost model's band",
            None
            if tca is None or tca.excess is None or tca.fills < promotion.min_fills
            else Decimal(str(tca.excess)) <= promotion.slippage_excess_max,
            "no fill measured"
            if tca is None or tca.excess is None
            else f"realised less modelled {tca.excess:+.4%} a leg over {tca.fills} fills "
            f"(at most {promotion.slippage_excess_max}, at least {promotion.min_fills} fills)",
        )
    )
    for kind in DRILL_KINDS:
        mine = [
            d
            for d in evidence.drills
            if d.kind == kind and d.mode is ExecutionMode.PAPER and (since is None or d.at >= since)
        ]
        latest_drill = mine[-1] if mine else None
        criteria.append(
            Criterion(
                f"the {kind.replace('_', '-')} drill",
                None if latest_drill is None else latest_drill.passed,
                "never run in paper"
                if latest_drill is None
                else f"{'passed' if latest_drill.passed else 'failed'} on "
                f"{latest_drill.at.date().isoformat()}: {latest_drill.detail}",
            )
        )
    return tuple(criteria)


def _carried(evidence: Evidence, promotion: PromotionConfig) -> list[Criterion]:
    """The paper account's record as the live account's store holds it."""
    allowed = promotion.paper_evidence_days
    name = f"the paper account's record, read in the last {allowed} days"
    paper = evidence.paper
    if paper is None:
        return [Criterion(name, None, "no reading of it is recorded (obliskiq live evidence)")]
    age = (evidence.now - paper.read_at).days
    return [
        Criterion(
            name,
            age <= allowed,
            f"read on {paper.read_at.date().isoformat()}, {age} days ago"
            + ("" if age <= allowed else " (obliskiq live evidence reads it again)"),
        ),
        *(Criterion(f"paper: {item.name}", item.passed, item.detail) for item in paper.criteria),
    ]


def _first_real_money(
    evidence: Evidence, since: datetime | None, promotion: PromotionConfig
) -> Verdict:
    return Verdict(
        ExecutionMode.LIVE_SMALL,
        (
            *_breaker(evidence),
            *_carried(evidence, promotion),
            *_shadow_days(
                evidence,
                since,
                promotion.live_shadow_days,
                entry_counts=False,
                what=" on the live account",
            ),
            *_capital(evidence),
        ),
    )


def _way_back(
    target: ExecutionMode, evidence: Evidence, since: datetime | None, promotion: PromotionConfig
) -> Verdict:
    """Back to a level the live account already held, after a stand-down to shadow."""
    return Verdict(
        target,
        (
            *_breaker(evidence),
            *_shadow_days(
                evidence,
                since,
                promotion.return_days,
                entry_counts=False,
                what=" since the stand-down",
            ),
            *(_capital(evidence) if target is ExecutionMode.LIVE_SMALL else ()),
        ),
    )


def _full_live(evidence: Evidence, promotion: PromotionConfig) -> Verdict:
    criteria = _breaker(evidence)
    since = mode_since(evidence.changes, ExecutionMode.LIVE_SMALL)
    months = None if since is None else _months_between(since, evidence.now)
    criteria.append(
        Criterion(
            f"{promotion.live_small_months} months of live-small",
            None if months is None else months >= promotion.live_small_months,
            "the audit does not date the entry into live-small"
            if months is None
            else f"{months} months since {since.date().isoformat() if since else ''}",
        )
    )
    reports = [
        r
        for r in evidence.runs
        if r.command == MONTHLY_REPORT_COMMAND
        and r.status == "ok"
        and since is not None
        and r.session_date >= since.date()
    ]
    criteria.append(
        Criterion(
            "a monthly scoreboard report",
            bool(reports),
            f"{len(reports)} monthly reports in live-small",
        )
    )
    if since is not None:
        latest = _months_before(evidence.now, promotion.live_small_months)
        criteria += _clean_period(evidence, max(since, latest))
    return Verdict(ExecutionMode.LIVE, tuple(criteria))


def _on_the_live_store(
    target: ExecutionMode, evidence: Evidence, started: LiveStart, promotion: PromotionConfig
) -> Verdict:
    if not target.real_money:
        why = "this is the live account's store: the paper account keeps its own"
        return Verdict(target, (Criterion("a level of the live account", False, why),))
    if evidence.mode is not ExecutionMode.SHADOW:
        if target is ExecutionMode.LIVE and evidence.mode is ExecutionMode.LIVE_SMALL:
            return _full_live(evidence, promotion)
        return Verdict(target, _not_in(ExecutionMode.SHADOW, evidence))
    since = mode_since(evidence.changes, ExecutionMode.SHADOW)
    if since is None and not evidence.changes:
        since = started.started_at
    fell = fallen_from(evidence.changes)
    if fell is not None and target.rank <= fell.rank:
        return _way_back(target, evidence, since, promotion)
    if target is ExecutionMode.LIVE_SMALL:
        return _first_real_money(evidence, since, promotion)
    return Verdict(target, _not_in(ExecutionMode.LIVE_SMALL, evidence))


def evaluate(target: ExecutionMode, evidence: Evidence, promotion: PromotionConfig) -> Verdict:
    """The verdict on an upgrade to ``target`` from the evidence of the current mode."""
    if target is ExecutionMode.SHADOW:
        return Verdict(target, (Criterion("a level above shadow", False, "shadow is L0"),))
    if evidence.live_start is not None:
        return _on_the_live_store(target, evidence, evidence.live_start, promotion)
    if target is ExecutionMode.PAPER:
        if evidence.mode is not ExecutionMode.SHADOW:
            return Verdict(target, _not_in(ExecutionMode.SHADOW, evidence))
        since = mode_since(evidence.changes, ExecutionMode.SHADOW)
        days = _shadow_days(evidence, since, promotion.shadow_days, entry_counts=True, what="")
        return Verdict(target, (*_breaker(evidence), *days))
    if target is ExecutionMode.LIVE_SMALL:
        if evidence.mode is not ExecutionMode.PAPER:
            return Verdict(target, _not_in(ExecutionMode.PAPER, evidence))
        return Verdict(target, (*paper_record(evidence, promotion), *_capital(evidence)))
    if evidence.mode is not ExecutionMode.LIVE_SMALL:
        return Verdict(target, _not_in(ExecutionMode.LIVE_SMALL, evidence))
    return _full_live(evidence, promotion)
