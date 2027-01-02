"""Trading days a healthy bot attended, for the promotion gate's tests: its decisions, checks of
the account, daily work and re-logins, and the one stretch it ran through.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime, time, timedelta

from obliskiq.domain.orders import ExecutionMode, ReconcileFinding, ReconcileStatus
from obliskiq.scoreboard.clean_days import Record, RunOutcome, TradingDay
from obliskiq.store.orders import AccountCheck
from obliskiq.store.session_events import SessionEvent
from obliskiq.store.stretches import Ending, Stretch

DUE = {"europe": time(9), "us": time(15, 30), "us_late": time(20)}
ENDS = time(21, 30)
COMMANDS = {
    **{f"cycle:{name}": due for name, due in DUE.items()},
    "compute": time(3),
    "digest": ENDS,
}
CHECK_EVERY = timedelta(minutes=10)


def on(day: date, at: time) -> datetime:
    return datetime.combine(day, at, UTC)


def weekdays(first: date, last: date) -> list[date]:
    days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
    return [day for day in days if day.weekday() < 5]


def trading(day: date) -> TradingDay:
    return TradingDay(day, {name: on(day, due) for name, due in DUE.items()}, on(day, ENDS))


def ran(day: date, command: str, status: str = "ok", *, broke: str | None = None) -> RunOutcome:
    return RunOutcome(day, command, status, on(day, COMMANDS.get(command, ENDS)), broke)


def runs_of(days: Iterable[date]) -> tuple[RunOutcome, ...]:
    return tuple(ran(day, command) for day in days for command in COMMANDS)


def checks(first: datetime, last: datetime) -> tuple[AccountCheck, ...]:
    count = (last - first) // CHECK_EVERY + 1
    return tuple(AccountCheck(first + CHECK_EVERY * n, ReconcileStatus.GREEN) for n in range(count))


def drifted(at: datetime) -> AccountCheck:
    found = ReconcileFinding(kind="position_mismatch", detail="d", freezes=True, conid=7)
    return AccountCheck(at, ReconcileStatus.DRIFT, (found,))


def stretch(
    began: datetime, seen: datetime, cause: Ending | None = None, *, number: int = 1
) -> Stretch:
    detail = None if cause is None else f"it was {cause.value}"
    return Stretch(number, began, seen, "1", "boot", cause, detail)


def re_logged(days: Iterable[date]) -> tuple[SessionEvent, ...]:
    return tuple(SessionEvent(on(day, time(4)), "reauthenticated", "the reset") for day in days)


def attended(
    days: Sequence[date], now: datetime, *, mode: ExecutionMode = ExecutionMode.PAPER
) -> Record:
    """Every one of ``days`` clean, in one stretch that still runs at ``now``."""
    began = on(days[0], time(0))
    return Record(
        now=now,
        mode=mode,
        changes=(),
        sessions=tuple(trading(day) for day in days),
        cycles=("asia", *DUE),
        runs=runs_of(days),
        checks=tuple(
            check for day in days for check in checks(on(day, time(8)), min(on(day, time(22)), now))
        ),
        stretches=(stretch(began, now),),
        session_events=re_logged(days),
        uncleared=(),
        silent_after=timedelta(minutes=30),
    )
