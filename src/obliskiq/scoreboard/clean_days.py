"""The clean trading days a level of the promotion ladder asks for (MASTER_PLAN §5.19, DECISIONS
D257).

Every trading day that is over falls in one of three:

* **it counts**: the account was in the level's mode, the bot was at its post and reading the
  broker from the day's first decision (``promotion.day_cycles``) to its digest but for
  ``promotion.away_max_minutes``, each of those decisions ran whole, the account squared and the
  bot's own daily work did not fail;
* **it does not count, and costs nothing earned**: the machine was off or asleep for more of it
  than that, the bot was stopped, IBKR could not be read, a decision could not be taken for
  reasons outside the bot, or the account did not square for a reason that is not the bot's;
* **a serious fault starts the count again** the day after it (:func:`serious_faults`): the bot
  died or hung with the machine on; a decision cycle broke on an error of its own; the account
  did not square by the bot's doing and had to be accepted as it was; an order reached the broker
  around the last check before it. A stand-down by the hard breaker ends the record itself
  (``promotion.record_since``).

What nothing records is never taken for an excuse: a day before the attendance was written down
does not count, and how a stretch ended is the bot's fault unless it is shown not to be
(``orchestration/attendance.py``).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from ..domain.orders import (
    ACCEPTED,
    NOT_THE_BOTS,
    ExecutionMode,
    ModeChange,
    ReconcileFinding,
    ReconcileStatus,
)
from ..execution.reconcile import (
    CASH_UNEXPLAINED,
    CASH_UNPRICED,
    FOREIGN_FILL,
    FOREIGN_ORDER,
    NEGATIVE_CASH,
    POSITION_MISMATCH,
)
from ..store.orders import AccountCheck
from ..store.session_events import SessionEvent
from ..store.stretches import FELL, Ending, Stretch

#: The run log's prefix of a decision cycle.
CYCLE_PREFIX = "cycle:"
#: The bot's own daily work, which asks nobody outside for anything.
OWN_WORK = ("compute", "digest")
#: The run statuses of work that was done, and of work that failed in whole or in part.
DONE = frozenset({"ok", "degraded"})
FAILED = frozenset({"error", "partial"})
#: What a trade by hand moves beside its own position.
CASH_MOVED = frozenset({CASH_UNEXPLAINED, CASH_UNPRICED, NEGATIVE_CASH})
#: Why the bot was not there, by how its stretch ended.
ABSENT = {
    Ending.STOPPED: "the bot was stopped",
    Ending.OFF: "the machine was off",
    Ending.ASLEEP: "the machine slept",
    Ending.DIED: "the bot had fallen",
    Ending.HUNG: "the bot had hung",
}
#: Dates a reason names, the latest ones.
DATES_SHOWN = 5


@dataclass(frozen=True, slots=True)
class TradingDay:
    """A trading day of the digest's venue: when each decision it needs is due, and when it is
    over (the digest's moment)."""

    day: date
    cycles: Mapping[str, datetime]
    ends: datetime

    @property
    def starts(self) -> datetime:
        return min(self.cycles.values(), default=self.ends)


@dataclass(frozen=True, slots=True)
class RunOutcome:
    """A run of the log; ``broke``: the error of the bot's own that broke it or a step of it."""

    session_date: date
    command: str
    status: str
    started_at: datetime
    broke: str | None = None


@dataclass(frozen=True, slots=True)
class Record:
    """What the store says of the days of the mode the account is in, read at ``now``.
    ``cycles``: every decision cycle of a day; ``uncleared``: when an order that never passed the
    pre-trade gate filled."""

    now: datetime
    mode: ExecutionMode
    changes: tuple[ModeChange, ...]
    sessions: tuple[TradingDay, ...]
    cycles: tuple[str, ...]
    runs: tuple[RunOutcome, ...]
    checks: tuple[AccountCheck, ...]
    stretches: tuple[Stretch, ...]
    session_events: tuple[SessionEvent, ...]
    uncleared: tuple[datetime, ...]
    silent_after: timedelta


@dataclass(frozen=True, slots=True)
class Fault:
    at: datetime
    what: str


@dataclass(frozen=True, slots=True)
class CleanDays:
    """The days since the last serious fault: those that count and those that do not, with why."""

    counted: tuple[date, ...]
    skipped: tuple[tuple[date, str], ...]
    fault: Fault | None

    @property
    def in_a_row(self) -> int:
        """The days that count after the last one that does not."""
        last = max((day for day, _ in self.skipped), default=None)
        return sum(1 for day in self.counted if last is None or day > last)

    def why(self) -> str:
        """Why the count is no higher: the fault that started it again and the days left out."""
        parts = []
        if self.fault is not None:
            parts.append(
                f"the count started again after {self.fault.at.date().isoformat()}: "
                f"{self.fault.what}"
            )
        reasons: dict[str, list[date]] = {}
        for day, reason in self.skipped:
            reasons.setdefault(reason, []).append(day)
        for reason, days in reasons.items():
            shown = ", ".join(day.isoformat() for day in days[-DATES_SHOWN:])
            more = "" if len(days) <= DATES_SHOWN else f" and {len(days) - DATES_SHOWN} before"
            parts.append(f"not counted, {reason}: {shown}{more}")
        return "; ".join(parts)


# ── serious faults ──


def _the_bots(found: Sequence[ReconcileFinding]) -> list[str]:
    """What of a difference is the bot's: everything but a trade or an order by hand, the
    position that trade moved and the cash it left."""
    by_hand = {f.conid for f in found if f.kind == FOREIGN_FILL and f.conid is not None}
    hands = any(f.kind in (FOREIGN_FILL, FOREIGN_ORDER) for f in found)

    def theirs(finding: ReconcileFinding) -> bool:
        if finding.kind == POSITION_MISMATCH:
            return finding.conid in by_hand
        return hands and finding.kind in {FOREIGN_FILL, FOREIGN_ORDER, *CASH_MOVED}

    return sorted({f.kind for f in found if f.freezes and not theirs(f)})


def _accepted_faults(checks: Sequence[AccountCheck]) -> list[Fault]:
    """The differences that had to be accepted as they were and were the bot's. One that squared
    by itself, or once the owner said what a cash movement was, is none. Accepting again with
    the word that the bot did not cause it takes back the last one."""
    faults: list[Fault] = []
    drift: list[ReconcileFinding] = []
    for check in checks:
        if check.status is ReconcileStatus.INCOMPLETE:
            continue
        if check.status is ReconcileStatus.DRIFT:
            drift += check.findings
            continue
        kinds = {finding.kind for finding in check.findings}
        if NOT_THE_BOTS in kinds:
            del faults[len(faults) if drift else -1 :]
        elif drift and ACCEPTED in kinds and (own := _the_bots(drift)):
            faults.append(
                Fault(
                    check.at, f"the account did not square and was accepted so ({', '.join(own)})"
                )
            )
        drift = []
    return faults


def serious_faults(record: Record) -> list[Fault]:
    """Every fault of the bot's own that starts the count again, in time order."""
    faults = [
        Fault(run.started_at, f"{run.command} broke: {run.broke}")
        for run in record.runs
        if run.broke is not None and run.command.startswith(CYCLE_PREFIX)
    ]
    faults += [
        Fault(stretch.seen_at, f"the bot fell ({stretch.detail})")
        for stretch in record.stretches
        if stretch.cause in FELL
    ]
    faults += [Fault(at, "an order filled around the pre-trade gate") for at in record.uncleared]
    faults += _accepted_faults(record.checks)
    return sorted(faults, key=lambda fault: fault.at)


# ── the days ──


def _mode_at(record: Record, at: datetime) -> ExecutionMode:
    """The mode in force at ``at``; before the first change, the one it left."""
    mode = record.changes[0].from_mode if record.changes else record.mode
    for change in record.changes:
        if change.at <= at:
            mode = change.to_mode
    return mode


def _present(record: Record) -> list[tuple[datetime, datetime]]:
    """When the bot was at its post and reading the broker: from one check it made to the next,
    while no more than ``silent_after`` passed between them."""
    spans: list[tuple[datetime, datetime]] = []
    stretches = iter(record.stretches)
    stretch = next(stretches, None)
    for check in sorted(record.checks, key=lambda c: c.at):
        if check.status is ReconcileStatus.INCOMPLETE:
            continue
        while stretch is not None and stretch.seen_at + record.silent_after < check.at:
            stretch = next(stretches, None)
        if stretch is None:
            break
        if check.at < stretch.began_at:  # made by a command while the service was not running
            continue
        if spans and check.at - spans[-1][1] <= record.silent_after:
            spans[-1] = (spans[-1][0], check.at)
        else:
            spans.append((check.at, check.at))
    return spans


def _away(spans: Sequence[tuple[datetime, datetime]], first: datetime, last: datetime) -> timedelta:
    """How much of ``first`` to ``last`` no span covers."""
    covered = sum(
        (min(end, last) - max(start, first) for start, end in spans if end > first < last > start),
        timedelta(0),
    )
    return last - first - covered


def _absence(record: Record, first: datetime, last: datetime) -> str:
    """Why the bot was missing between ``first`` and ``last``."""
    following = [stretch.began_at for stretch in record.stretches[1:]] + [record.now]
    reasons = [
        ABSENT[stretch.cause]
        for stretch, back in zip(record.stretches, following, strict=False)
        if stretch.cause is not None and stretch.seen_at < last and back > first
    ]
    if reasons:
        return " and ".join(dict.fromkeys(reasons))
    if not any(s.began_at < last and s.seen_at > first for s in record.stretches):
        return "nothing records that the bot was running"
    return "IBKR could not be read"


class _Days:
    """Judges each trading day of a record."""

    def __init__(self, record: Record, *, away_max: timedelta, relogin: bool) -> None:
        self._record = record
        self._away_max = away_max
        self._spans = _present(record)
        self._runs: dict[tuple[str, date], list[RunOutcome]] = {}
        for run in record.runs:
            self._runs.setdefault((run.command, run.session_date), []).append(run)
        self._drifts = [c.at for c in record.checks if c.status is ReconcileStatus.DRIFT]
        self._relogged = (
            {e.at.date() for e in record.session_events if e.kind == "reauthenticated"}
            if relogin
            else None
        )

    def ran(self, cycle: str, day: date) -> list[RunOutcome]:
        return self._runs.get((CYCLE_PREFIX + cycle, day), [])

    def why_not(self, trading: TradingDay) -> str | None:
        """Why the day does not count; ``None`` when it does."""
        record, day = self._record, trading.day
        first = trading.starts
        modes = {_mode_at(record, at) for at in (*trading.cycles.values(), trading.ends)}
        if modes != {record.mode}:
            return f"the account was not in {record.mode.value} all day"
        if _away(self._spans, first, trading.ends) > self._away_max:
            return _absence(record, first, trading.ends)
        for cycle in trading.cycles:
            found = self.ran(cycle, day)
            if any(run.status in FAILED for run in found):
                return f"the {cycle} decision failed"
            if not any(run.status in DONE for run in found):
                return f"the {cycle} decision did not run"
        if any(first <= at <= trading.ends for at in self._drifts):
            return "the account did not square"
        for command in OWN_WORK:
            work = max(
                self._runs.get((command, day), []), key=lambda run: run.started_at, default=None
            )
            if work is not None and work.status in FAILED:
                return f"the {command} run failed"
        if self._relogged is not None and not {day, day - timedelta(days=1)} & self._relogged:
            return "no unattended re-login was seen"
        return None


def clean_days(
    record: Record, *, since: datetime, away_max: timedelta, relogin: bool = False
) -> CleanDays:
    """The whole trading days since ``since``, judged. ``relogin``: a day also needs the broker
    session's reset re-logged unattended, on it or the evening before."""
    faults = [fault for fault in serious_faults(record) if fault.at >= since]
    fault = faults[-1] if faults else None
    days = _Days(record, away_max=away_max, relogin=relogin)
    counted: list[date] = []
    skipped: list[tuple[date, str]] = []
    for trading in record.sessions:
        if trading.starts < since or trading.ends > record.now:
            continue
        if fault is not None and trading.day <= fault.at.date():
            continue
        why = days.why_not(trading)
        if why is None:
            counted.append(trading.day)
        else:
            skipped.append((trading.day, why))
    return CleanDays(tuple(counted), tuple(skipped), fault)


def other_cycles(record: Record, counted: Sequence[date]) -> str:
    """On how many of the days that count each decision cycle they do not ask for ran: a market
    whose hours the machine was never on for has not been tried."""
    asked = {name for trading in record.sessions for name in trading.cycles}
    done = {(run.command, run.session_date) for run in record.runs if run.status in DONE}
    return "".join(
        f"; {name} ran on {sum((CYCLE_PREFIX + name, day) in done for day in counted)} of them"
        for name in record.cycles
        if name not in asked and counted
    )
