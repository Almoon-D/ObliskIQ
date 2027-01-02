"""Which trading days count towards real money, which cost nothing and which faults start the
count again (MASTER_PLAN §5.19, DECISIONS D257).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from dataclasses import replace
from datetime import date, datetime, time, timedelta

import pytest
from attended import attended, checks, on, ran, stretch, weekdays
from pydantic import ValidationError

from obliskiq.config import ObliskConfig
from obliskiq.domain.orders import ExecutionMode, ModeChange, ReconcileFinding, ReconcileStatus
from obliskiq.scoreboard.clean_days import (
    CleanDays,
    Record,
    clean_days,
    other_cycles,
    serious_faults,
)
from obliskiq.store.orders import AccountCheck
from obliskiq.store.stretches import Ending

PAPER, SHADOW = ExecutionMode.PAPER, ExecutionMode.SHADOW
MON, TUE, WED, THU, FRI = DAYS = weekdays(date(2027, 1, 11), date(2027, 1, 15))
SINCE = on(MON, time(0))
NOW = on(FRI, time(23))
HOUR = timedelta(hours=1)
WEEK = attended(DAYS, NOW)


def judged(record: Record, *, since: datetime = SINCE, relogin: bool = False) -> CleanDays:
    return clean_days(record, since=since, away_max=HOUR, relogin=relogin)


def away(
    record: Record, gone: datetime, back: datetime, cause: Ending | None, *, other: bool = False
) -> Record:
    """The bot missing from ``gone`` to ``back``, its stretch ended by ``cause``."""
    assert len(record.stretches) == 1
    first = stretch(SINCE, gone, cause)
    return replace(
        record,
        stretches=(first, stretch(back, record.now, number=2)),
        checks=tuple(c for c in record.checks if not gone < c.at < back),
        runs=tuple(r for r in record.runs if other or not gone <= r.started_at < back),
    )


def finding(kind: str, conid: int | None = None, *, freezes: bool = True) -> ReconcileFinding:
    return ReconcileFinding(kind=kind, detail="d", freezes=freezes, conid=conid)


def with_checks(record: Record, *found: AccountCheck) -> Record:
    at = {check.at for check in found}
    kept = [check for check in record.checks if check.at not in at]
    return replace(record, checks=tuple(sorted([*kept, *found], key=lambda c: c.at)))


def drift(at: datetime, *findings: ReconcileFinding) -> AccountCheck:
    return AccountCheck(at, ReconcileStatus.DRIFT, findings)


def accepted(at: datetime, *more: ReconcileFinding) -> AccountCheck:
    return AccountCheck(at, ReconcileStatus.GREEN, (finding("accepted", freezes=False), *more))


def test_every_day_of_a_healthy_week_counts() -> None:
    found = judged(WEEK)
    assert found == CleanDays(tuple(DAYS), (), None)
    assert found.in_a_row == 5
    assert found.why() == ""


def test_a_day_counts_once_it_is_over_and_only_if_the_level_held_it_whole() -> None:
    before_digest = replace(WEEK, now=on(FRI, time(21)))
    assert judged(before_digest).counted == (MON, TUE, WED, THU)
    assert judged(WEEK, since=on(MON, time(12))).counted == (TUE, WED, THU, FRI)


@pytest.mark.parametrize(
    ("cause", "why"),
    [
        (Ending.OFF, "the machine was off"),
        (Ending.ASLEEP, "the machine slept"),
        (Ending.STOPPED, "the bot was stopped"),
    ],
)
def test_a_day_without_the_machine_adds_nothing_and_takes_nothing(cause: Ending, why: str) -> None:
    found = judged(away(WEEK, on(TUE, time(23)), on(THU, time(8)), cause))
    assert found.counted == (MON, TUE, THU, FRI)
    assert found.skipped == ((WED, why),)
    assert found.fault is None
    assert found.in_a_row == 2
    assert found.why() == f"not counted, {why}: 2027-01-13"


@pytest.mark.parametrize("cause", [Ending.DIED, Ending.HUNG])
def test_a_bot_that_fell_starts_the_count_again(cause: Ending) -> None:
    found = judged(away(WEEK, on(WED, time(11)), on(THU, time(8)), cause))
    assert found.counted == (THU, FRI)
    assert found.fault is not None
    assert found.fault.at == on(WED, time(11))
    assert found.why().startswith("the count started again after 2027-01-13: the bot fell")


def test_a_fall_is_dated_when_it_happened_however_late_it_is_found() -> None:
    """Dead on Tuesday night with the machine on, found on Thursday: Thursday counts."""
    found = judged(away(WEEK, on(TUE, time(23)), on(THU, time(8)), Ending.DIED))
    assert found.counted == (THU, FRI)
    assert found.skipped == ((WED, "the bot had fallen"),)


@pytest.mark.parametrize(
    ("gone", "back", "counts"),
    [
        (time(11), time(11, 50), True),  # a restart
        (time(11), time(13), False),  # two hours off between two decisions
        (time(8), time(9, 50), True),  # on a little late: Europe's decision is made at the start
        (time(8), time(10, 10), False),  # on later than that
        (time(20, 10), time(22), False),  # off after the last decision, before the day's report
        (time(21, 35), time(22), True),  # off once the day is over
    ],
)
def test_a_machine_on_for_part_of_the_day(gone: time, back: time, counts: bool) -> None:
    """``other``: the decisions are all there, so only the time away is judged."""
    found = judged(away(WEEK, on(WED, gone), on(WED, back), Ending.OFF, other=True))
    assert (WED in found.counted) is counts
    assert found.fault is None
    if not counts:
        assert found.skipped == ((WED, "the machine was off"),)


def test_short_absences_of_one_day_add_up() -> None:
    cuts = [(time(10), time(10, 50)), (time(12), time(12, 50))]
    record = WEEK
    for gone, back in cuts:
        record = replace(
            record,
            checks=tuple(c for c in record.checks if not on(WED, gone) < c.at < on(WED, back)),
        )
    assert judged(record).skipped == ((WED, "IBKR could not be read"),)


def test_a_broker_that_cannot_be_read_is_no_fault_of_the_bot() -> None:
    blind = [
        replace(c, status=ReconcileStatus.INCOMPLETE)
        for c in WEEK.checks
        if on(WED, time(10)) <= c.at <= on(WED, time(14))
    ]
    found = judged(with_checks(WEEK, *blind))
    assert found.skipped == ((WED, "IBKR could not be read"),)
    assert found.fault is None


def test_a_check_made_by_a_command_does_not_stand_for_the_service() -> None:
    cut = away(WEEK, on(TUE, time(23)), on(THU, time(8)), Ending.STOPPED, other=True)
    by_hand = checks(on(WED, time(8)), on(WED, time(22)))
    assert judged(with_checks(cut, *by_hand)).skipped == ((WED, "the bot was stopped"),)


def test_days_before_the_attendance_was_written_down_do_not_count() -> None:
    upgraded = replace(WEEK, stretches=(stretch(on(WED, time(7)), NOW),))
    found = judged(upgraded)
    assert found.counted == (WED, THU, FRI)
    assert found.skipped == tuple(
        (day, "nothing records that the bot was running") for day in (MON, TUE)
    )
    assert judged(replace(WEEK, stretches=())).counted == ()


@pytest.mark.parametrize(
    ("status", "why"),
    [
        ("error", "the us decision failed"),
        ("partial", "the us decision failed"),
        ("missed", "the us decision did not run"),
        ("skipped", "the us decision did not run"),
        ("interrupted", "the us decision did not run"),
        (None, "the us decision did not run"),
    ],
)
def test_a_decision_not_taken_whole_leaves_the_day_out(status: str | None, why: str) -> None:
    runs = [r for r in WEEK.runs if (r.command, r.session_date) != ("cycle:us", WED)]
    if status is not None:
        runs.append(ran(WED, "cycle:us", status))
    found = judged(replace(WEEK, runs=tuple(runs)))
    assert found.skipped == ((WED, why),)
    assert found.fault is None


def test_a_decision_that_broke_on_the_bot_s_own_error_starts_the_count_again() -> None:
    broken = ran(WED, "cycle:us", "partial", broke="targets: KeyError: 7")
    found = judged(replace(WEEK, runs=(*WEEK.runs, broken)))
    assert found.counted == (THU, FRI)
    assert "cycle:us broke: targets: KeyError: 7" in found.why()
    # A source or a report that broke is not a decision: the day's own work is judged apart.
    report = ran(WED, "source:fred", "error", broke="parse: KeyError")
    assert judged(replace(WEEK, runs=(*WEEK.runs, report))).counted == tuple(DAYS)


def test_the_bot_s_daily_work_is_read_at_its_last_try() -> None:
    failed = replace(ran(WED, "digest", "error"), started_at=on(WED, time(21)))
    assert judged(replace(WEEK, runs=(failed, *WEEK.runs))).counted == tuple(DAYS)
    last = replace(failed, started_at=on(WED, time(22)))
    found = judged(replace(WEEK, runs=(*WEEK.runs, last)))
    assert found.skipped == ((WED, "the digest run failed"),)


def test_a_clean_day_asks_only_for_decisions_the_service_takes(
    shipped_settings: ObliskConfig,
) -> None:
    raw = shipped_settings.model_dump(mode="python")
    raw["promotion"]["day_cycles"] = ["europe", "midnight"]
    with pytest.raises(ValidationError, match=r"day_cycles: midnight not in runtime\.cycles"):
        ObliskConfig.model_validate(raw)


# ── the account that did not square ──


def test_a_difference_that_squares_by_itself_costs_the_day_alone() -> None:
    record = with_checks(WEEK, drift(on(WED, time(12)), finding("position_mismatch", 7)))
    found = judged(record)
    assert found.skipped == ((WED, "the account did not square"),)
    assert found.fault is None


@pytest.mark.parametrize(
    ("findings", "note", "fault"),
    [
        ((finding("position_mismatch", 7),), (), True),
        ((finding("position_mismatch", 7),), (finding("not_the_bots", freezes=False),), False),
        ((finding("foreign_fill", 7), finding("position_mismatch", 7)), (), False),
        ((finding("foreign_fill", 8), finding("position_mismatch", 7)), (), True),
        ((finding("foreign_order"), finding("position_mismatch", 7)), (), True),
        ((finding("foreign_fill", 7), finding("cash_unexplained")), (), False),
        ((finding("cash_unexplained"),), (), True),
        ((finding("foreign_fill", 7), finding("order_missing")), (), True),
        ((finding("cash_settling", freezes=False),), (), False),
    ],
)
def test_an_accepted_difference_is_the_bot_s_unless_shown_not_to_be(
    findings: tuple[ReconcileFinding, ...], note: tuple[ReconcileFinding, ...], fault: bool
) -> None:
    record = with_checks(
        WEEK,
        drift(on(TUE, time(22)), *findings),
        AccountCheck(on(WED, time(6)), ReconcileStatus.INCOMPLETE),
        accepted(on(WED, time(7)), *note),
    )
    found = judged(record)
    assert (found.fault is not None) is fault
    assert found.counted == ((THU, FRI) if fault else tuple(DAYS))
    if fault:
        assert "was accepted so" in found.why()


def test_the_owner_may_say_it_was_not_the_bot_after_accepting() -> None:
    def week(*more: AccountCheck) -> CleanDays:
        found = [drift(on(day, time(22)), finding("cash_unexplained")) for day in (MON, TUE)]
        taken = [accepted(on(day, time(23))) for day in (MON, TUE)]
        return judged(with_checks(WEEK, *found, *taken, *more))

    assert week().counted == (WED, THU, FRI)
    word = finding("not_the_bots", freezes=False)
    once = week(accepted(on(WED, time(7)), word))  # of the last one only
    assert once.counted == (TUE, WED, THU, FRI)
    later = drift(on(WED, time(5)), finding("position_mismatch", 7))
    assert week(later, accepted(on(WED, time(7)), word)).counted == (WED, THU, FRI)


def test_an_accept_with_nothing_to_accept_is_no_fault() -> None:
    assert serious_faults(with_checks(WEEK, accepted(on(WED, time(7))))) == []


def test_an_order_around_the_gate_starts_the_count_again() -> None:
    found = judged(replace(WEEK, uncleared=(on(TUE, time(16)),)))
    assert found.counted == (WED, THU, FRI)
    assert "an order filled around the pre-trade gate" in found.why()


def test_the_latest_fault_is_the_one_that_counts_and_an_older_record_s_does_not() -> None:
    record = replace(WEEK, uncleared=(on(MON, time(16)), on(WED, time(16))))
    assert judged(record).counted == (THU, FRI)
    assert judged(record, since=on(THU, time(0))).fault is None


# ── the mode and the re-logins ──


def moved(at: datetime, left: ExecutionMode, to: ExecutionMode) -> ModeChange:
    up = left is SHADOW
    return ModeChange(
        at=at,
        from_mode=left,
        to_mode=to,
        direction="upgrade" if up else "downgrade",
        actor="owner",
        reason="r",
    )


def test_a_day_partly_in_another_mode_does_not_count() -> None:
    changes = (moved(on(TUE, time(12)), PAPER, SHADOW), moved(on(WED, time(8)), SHADOW, PAPER))
    found = judged(replace(WEEK, changes=changes))
    assert found.counted == (MON, WED, THU, FRI)
    assert found.skipped == ((TUE, "the account was not in paper all day"),)


def test_a_day_of_shadow_needs_its_re_login_that_day_or_the_evening_before() -> None:
    kept = tuple(e for e in WEEK.session_events if e.at.date() not in (TUE, WED))
    found = judged(replace(WEEK, session_events=kept), relogin=True)
    assert found.skipped == ((WED, "no unattended re-login was seen"),)
    assert judged(replace(WEEK, session_events=())).counted == tuple(DAYS)


def test_what_is_not_asked_for_is_said() -> None:
    asia = (ran(MON, "cycle:asia"), ran(TUE, "cycle:asia", "missed"))
    record = replace(WEEK, runs=(*WEEK.runs, *asia))
    assert other_cycles(record, DAYS) == "; asia ran on 1 of them"
    assert other_cycles(record, []) == ""


def test_the_reasons_name_only_their_latest_days() -> None:
    days = weekdays(date(2027, 1, 4), date(2027, 1, 12))
    found = CleanDays((), tuple((day, "r") for day in days), None)
    assert found.why() == (
        "not counted, r: 2027-01-06, 2027-01-07, 2027-01-08, 2027-01-11, 2027-01-12 and 2 before"
    )
