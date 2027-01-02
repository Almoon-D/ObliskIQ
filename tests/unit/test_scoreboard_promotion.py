"""The promotion ladder L0 to L3 (MASTER_PLAN §5.19), transaction-cost analysis and the
performance arithmetic: TWR, the references, each sleeve's profit and the attribution.

Promotion never passes on missing data: an unmeasured criterion fails its level.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from dataclasses import fields, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

import pytest
from attended import attended, drifted, on, ran, stretch, weekdays

from obliskiq.capital.twr import ExternalFlow, Reading
from obliskiq.capital.viability import FirstIdea
from obliskiq.config import ObliskConfig
from obliskiq.domain.orders import (
    ExecutionMode,
    Fill,
    IntentRole,
    ModeChange,
    OrderSide,
    Sleeve,
    fallen_from,
)
from obliskiq.scoreboard.performance import (
    SleevePnl,
    attribution,
    nav_index,
    reference_index,
    sleeve_pnl,
)
from obliskiq.scoreboard.promotion import (
    MONTHLY_REPORT_COMMAND,
    Evidence,
    Verdict,
    evaluate,
    mode_since,
    next_level,
    paper_record,
    record_since,
)
from obliskiq.scoreboard.tca import Execution, analyse, measure
from obliskiq.store.live_store import EvidenceItem, LiveStart, PaperEvidence
from obliskiq.store.orders import IntentFill
from obliskiq.store.scoreboard import Drill
from obliskiq.store.stretches import Ending

D = Decimal
NOW = datetime(2027, 3, 1, 12, tzinfo=UTC)


def change(to: ExecutionMode, at: datetime) -> ModeChange:
    lower = {
        ExecutionMode.PAPER: ExecutionMode.SHADOW,
        ExecutionMode.LIVE_SMALL: ExecutionMode.PAPER,
        ExecutionMode.LIVE: ExecutionMode.LIVE_SMALL,
    }[to]
    return ModeChange(
        at=at, from_mode=lower, to_mode=to, direction="upgrade", actor="o", reason="r"
    )


def execution(price: str, arrival: str | None = "100", modelled: str | None = "0.002") -> Execution:
    return Execution(
        executed_at=NOW,
        mode=ExecutionMode.PAPER,
        venue="IBIS2",
        order_type="limit",
        quote_status="realtime",
        side=OrderSide.BUY,
        quantity=D(10),
        price=D(price),
        commission=D(1),
        arrival=None if arrival is None else D(arrival),
        modelled=None if modelled is None else D(modelled),
    )


def evidence(mode: ExecutionMode, since: datetime, **changes: object) -> Evidence:
    """A healthy bot in ``mode`` since ``since``, every trading day attended."""
    entry = (
        change(mode, since)
        if mode is not ExecutionMode.SHADOW
        else ModeChange(
            at=since,
            from_mode=ExecutionMode.PAPER,
            to_mode=ExecutionMode.SHADOW,
            direction="downgrade",
            actor="o",
            reason="r",
        )
    )
    record = attended(weekdays(since.date(), NOW.date()), NOW, mode=mode)
    kept = {field.name: getattr(record, field.name) for field in fields(record)}
    base = Evidence(
        **{**kept, "changes": (entry,)},
        stuck_intents=0,
        placed=30,
        filled=29,
        tca=analyse([execution("100.1") for _ in range(25)]),
        drills=tuple(
            Drill(since + timedelta(days=3), kind, ExecutionMode.PAPER, True, "o", "done")
            for kind in ("breaker", "kill", "cash_flow")
        ),
        capped_book=True,
        first_idea=FirstIdea(True, "opens in a large US share"),
        hard_breaker_tripped=False,
    )
    return replace(base, **changes)  # type: ignore[arg-type]


def failing(verdict: Verdict) -> set[str]:
    return {c.name for c in verdict.criteria if c.passed is not True}


def detail(verdict: Verdict, name: str) -> str:
    return next(c.detail for c in verdict.criteria if c.name == name)


# ── L1 paper ──


def test_l1_passes_with_ten_clean_trading_days_of_shadow(shipped_settings: ObliskConfig) -> None:
    found = evaluate(
        ExecutionMode.PAPER,
        evidence(ExecutionMode.SHADOW, NOW - timedelta(days=16)),
        shipped_settings.promotion,
    )
    assert found.passed, found.summary()
    assert "every criterion is met" in found.summary()


@pytest.mark.parametrize(
    ("changes", "failing"),
    [
        ({"session_events": ()}, "10 clean trading days of shadow"),
        ({"stuck_intents": 1}, "stuck"),
        ({"runs": ()}, "10 clean trading days of shadow"),
        ({"checks": ()}, "the account squares"),
        ({"stretches": ()}, "how the bot last ended is known"),
        ({"hard_breaker_tripped": True}, "hard breaker"),
    ],
)
def test_l1_cannot_pass_on_missing_data_or_a_fault(
    shipped_settings: ObliskConfig, changes: dict[str, object], failing: str
) -> None:
    found = evaluate(
        ExecutionMode.PAPER,
        evidence(ExecutionMode.SHADOW, NOW - timedelta(days=16), **changes),
        shipped_settings.promotion,
    )
    assert not found.passed
    assert failing in found.summary()


def test_l1_needs_a_dated_entry_and_ten_sessions(shipped_settings: ObliskConfig) -> None:
    short = evaluate(
        ExecutionMode.PAPER,
        evidence(ExecutionMode.SHADOW, NOW - timedelta(days=5)),
        shipped_settings.promotion,
    )
    assert not short.passed
    assert "10 clean trading days" in short.summary()
    undated = evaluate(
        ExecutionMode.PAPER,
        evidence(ExecutionMode.SHADOW, NOW - timedelta(days=16), changes=()),
        shipped_settings.promotion,
    )
    assert not undated.passed
    assert any(c.passed is None for c in undated.criteria)


# ── L2 live-small ──


def test_l2_passes_after_eight_clean_weeks_of_paper(shipped_settings: ObliskConfig) -> None:
    found = evaluate(
        ExecutionMode.LIVE_SMALL,
        evidence(ExecutionMode.PAPER, NOW - timedelta(weeks=9)),
        shipped_settings.promotion,
    )
    assert found.passed, found.summary()


@pytest.mark.parametrize(
    ("changes", "failing"),
    [
        ({"uncleared": (NOW - timedelta(days=3),)}, "40 clean trading days of paper"),
        ({"placed": 30, "filled": 20}, "order success"),
        ({"placed": 5, "filled": 5}, "order success"),
        ({"tca": None}, "slippage"),
        ({"tca": analyse([execution("100.1")] * 5)}, "slippage"),
        ({"tca": analyse([execution("101")] * 25)}, "slippage"),
        ({"drills": ()}, "breaker drill"),
        ({"capped_book": False}, "a capped book"),
        ({"first_idea": FirstIdea(False, "too small")}, "the capital opens one normal idea"),
        ({"first_idea": FirstIdea(None, "no rate")}, "the capital opens one normal idea"),
    ],
)
def test_l2_cannot_pass_on_missing_data_or_a_fault(
    shipped_settings: ObliskConfig, changes: dict[str, object], failing: str
) -> None:
    found = evaluate(
        ExecutionMode.LIVE_SMALL,
        evidence(ExecutionMode.PAPER, NOW - timedelta(weeks=9), **changes),
        shipped_settings.promotion,
    )
    assert not found.passed
    assert failing in found.summary()


def test_l2_reads_only_the_latest_drill_of_each_kind_in_paper(
    shipped_settings: ObliskConfig,
) -> None:
    since = NOW - timedelta(weeks=9)
    drills = (
        Drill(since + timedelta(days=1), "kill", ExecutionMode.PAPER, True, "o", "ok"),
        Drill(
            since + timedelta(days=2), "kill", ExecutionMode.PAPER, False, "o", "the switch failed"
        ),
        Drill(since + timedelta(days=1), "breaker", ExecutionMode.SHADOW, True, "o", "ok"),
        Drill(since - timedelta(days=1), "cash_flow", ExecutionMode.PAPER, True, "o", "before"),
    )
    found = evaluate(
        ExecutionMode.LIVE_SMALL,
        evidence(ExecutionMode.PAPER, since, drills=drills),
        shipped_settings.promotion,
    )
    marks = {c.name: c.passed for c in found.criteria}
    assert marks["the kill drill"] is False
    assert marks["the breaker drill"] is None
    assert marks["the cash-flow drill"] is None


def test_a_store_that_is_not_in_paper_has_no_paper_record(shipped_settings: ObliskConfig) -> None:
    """What ``live evidence`` would carry of it."""
    shadow = evidence(ExecutionMode.SHADOW, NOW - timedelta(weeks=9))
    (only,) = paper_record(shadow, shipped_settings.promotion)
    assert (only.name, only.passed) == ("the account is in paper", False)


def test_l2_needs_eight_weeks(shipped_settings: ObliskConfig) -> None:
    found = evaluate(
        ExecutionMode.LIVE_SMALL,
        evidence(ExecutionMode.PAPER, NOW - timedelta(weeks=3)),
        shipped_settings.promotion,
    )
    assert not found.passed
    name = "40 clean trading days of paper"
    assert failing(found) == {name}
    assert detail(found, name).startswith("14 of 40, 14 clean since 2027-02-08; asia ran on 0")
    undated = evaluate(
        ExecutionMode.LIVE_SMALL,
        evidence(ExecutionMode.PAPER, NOW - timedelta(weeks=9), changes=()),
        shipped_settings.promotion,
    )
    assert not undated.passed


# ── L3 live ──


def test_l3_needs_three_months_of_live_small_and_a_monthly_report(
    shipped_settings: ObliskConfig,
) -> None:
    since = NOW - timedelta(days=100)
    report = ran(NOW.date() - timedelta(days=20), command=MONTHLY_REPORT_COMMAND)
    base = evidence(ExecutionMode.LIVE_SMALL, since)
    found = evaluate(
        ExecutionMode.LIVE, replace(base, runs=(*base.runs, report)), shipped_settings.promotion
    )
    assert found.passed, found.summary()
    no_report = evaluate(ExecutionMode.LIVE, base, shipped_settings.promotion)
    assert not no_report.passed
    assert "monthly scoreboard report" in no_report.summary()
    young = evaluate(
        ExecutionMode.LIVE,
        evidence(ExecutionMode.LIVE_SMALL, NOW - timedelta(days=40)),
        shipped_settings.promotion,
    )
    assert not young.passed
    assert failing(young) >= {
        "3 months of live-small",
        "63 clean trading days of live-small",
    }
    undated = evaluate(ExecutionMode.LIVE, replace(base, changes=()), shipped_settings.promotion)
    assert not undated.passed


def test_the_ladder_is_climbed_one_level_at_a_time(shipped_settings: ObliskConfig) -> None:
    skipped = evaluate(
        ExecutionMode.LIVE_SMALL,
        evidence(ExecutionMode.SHADOW, NOW - timedelta(weeks=20)),
        shipped_settings.promotion,
    )
    assert not skipped.passed
    assert "one level at a time" in skipped.criteria[0].detail
    bottom = evaluate(
        ExecutionMode.SHADOW,
        evidence(ExecutionMode.SHADOW, NOW - timedelta(weeks=20)),
        shipped_settings.promotion,
    )
    assert not bottom.passed
    assert mode_since([], ExecutionMode.PAPER) is None
    for target in (ExecutionMode.PAPER, ExecutionMode.LIVE):
        above = evaluate(
            target,
            evidence(ExecutionMode.PAPER, NOW - timedelta(weeks=20)),
            shipped_settings.promotion,
        )
        assert "one level at a time" in above.criteria[0].detail


# ── a machine that is off, and the faults that start the count again (DECISIONS D257) ──

CLEAN = "40 clean trading days of paper"


def without(base: Evidence, first: date, last: date, cause: Ending) -> Evidence:
    """``base`` with the bot missing from the night before ``first`` until ``last`` is over."""
    gone = on(first - timedelta(days=1), time(23))
    back = on(last + timedelta(days=1), time(6))
    return replace(
        base,
        stretches=(
            stretch(base.stretches[0].began_at, gone, cause),
            stretch(back, base.now, number=2),
        ),
        checks=tuple(c for c in base.checks if not gone < c.at < back),
        runs=tuple(r for r in base.runs if not first <= r.session_date <= last),
    )


def test_two_weeks_with_the_laptop_off_only_delay_real_money(
    shipped_settings: ObliskConfig,
) -> None:
    first, last = date(2027, 1, 18), date(2027, 1, 29)
    short = evidence(ExecutionMode.PAPER, NOW - timedelta(weeks=9))
    off = without(short, first, last, Ending.OFF)
    found = evaluate(ExecutionMode.LIVE_SMALL, off, shipped_settings.promotion)
    assert failing(found) == {CLEAN}
    assert detail(found, CLEAN).startswith("34 of 40, 34 clean since 2026-12-28")
    assert "not counted, the machine was off: 2027-01-25" in detail(found, CLEAN)
    longer = without(
        evidence(ExecutionMode.PAPER, NOW - timedelta(weeks=11)), first, last, Ending.OFF
    )
    assert evaluate(ExecutionMode.LIVE_SMALL, longer, shipped_settings.promotion).passed


def test_a_bot_that_fell_in_those_weeks_starts_them_again(shipped_settings: ObliskConfig) -> None:
    base = evidence(ExecutionMode.PAPER, NOW - timedelta(weeks=11))
    fell = without(base, date(2027, 1, 18), date(2027, 1, 29), Ending.DIED)
    found = evaluate(ExecutionMode.LIVE_SMALL, fell, shipped_settings.promotion)
    assert failing(found) == {CLEAN}
    assert detail(found, CLEAN).startswith("20 of 40, 20 clean")
    assert "the count started again after 2027-01-17: the bot fell" in detail(found, CLEAN)


def test_a_bot_missing_now_is_unmeasured_until_it_says_why(shipped_settings: ObliskConfig) -> None:
    base = evidence(ExecutionMode.PAPER, NOW - timedelta(weeks=9))
    began = base.stretches[0].began_at
    name = "how the bot last ended is known"
    for seen, cause, known in (
        (NOW - timedelta(minutes=10), None, True),
        (NOW - timedelta(hours=2), None, None),
        (NOW - timedelta(hours=2), Ending.STOPPED, True),
    ):
        found = evaluate(
            ExecutionMode.LIVE_SMALL,
            replace(base, stretches=(stretch(began, seen, cause),)),
            shipped_settings.promotion,
        )
        assert {c.name: c.passed for c in found.criteria}[name] is known


def test_an_account_that_does_not_square_now_opens_no_level(shipped_settings: ObliskConfig) -> None:
    base = evidence(ExecutionMode.PAPER, NOW - timedelta(weeks=9))
    found = evaluate(
        ExecutionMode.LIVE_SMALL,
        replace(base, checks=(*base.checks, drifted(NOW))),
        shipped_settings.promotion,
    )
    assert failing(found) == {"the account squares"}


def moved(
    at: datetime, left: ExecutionMode, to: ExecutionMode, *, actor: str = "owner", reason: str = "r"
) -> ModeChange:
    direction = "upgrade" if to.rank > left.rank else "downgrade"
    return ModeChange(
        at=at, from_mode=left, to_mode=to, direction=direction, actor=actor, reason=reason
    )


@pytest.mark.parametrize(
    ("actor", "reason", "kept"),
    [
        ("owner", "a look at something", True),
        ("service", "3 decision cycles in a row ended error or partial", True),
        ("breaker", "the hard breaker tripped", False),
        ("service", "recorded late, the store could not take it then (x)", False),
    ],
)
def test_paper_keeps_its_record_through_a_stand_down_but_the_hard_breaker_s(
    actor: str, reason: str, kept: bool
) -> None:
    paper, shadow = ExecutionMode.PAPER, ExecutionMode.SHADOW
    entered = NOW - timedelta(days=60)
    changes = [moved(entered, shadow, paper)]
    for day in (40, 20):
        changes += [
            moved(NOW - timedelta(days=day), paper, shadow, actor=actor, reason=reason),
            moved(NOW - timedelta(days=day - 1), shadow, paper),
        ]
    assert record_since(changes, paper) == (entered if kept else NOW - timedelta(days=19))
    assert record_since(changes[:2], paper) is None  # it is in shadow now
    assert record_since([], paper) is None


def test_real_money_starts_its_months_again_after_any_stand_down() -> None:
    small, shadow = ExecutionMode.LIVE_SMALL, ExecutionMode.SHADOW
    back = NOW - timedelta(days=9)
    changes = [
        moved(NOW - timedelta(days=90), shadow, small),
        moved(NOW - timedelta(days=10), small, shadow),
        moved(back, shadow, small),
    ]
    assert record_since(changes, small) == back


# ── the live account's own store ──

SHADOW, SMALL, LIVE = ExecutionMode.SHADOW, ExecutionMode.LIVE_SMALL, ExecutionMode.LIVE
STARTED = LiveStart(NOW - timedelta(days=30), "owner", "1.32.0")


IN_A_ROW = "5 clean trading days in a row of shadow on the live account"


def paper_says(*, passed: bool | None = True, age: int = 3) -> PaperEvidence:
    return PaperEvidence(
        NOW - timedelta(days=age), "1.32.0", (EvidenceItem("8 weeks of paper", passed, "d"),), {}
    )


def on_live(mode: ExecutionMode = SHADOW, **changes: object) -> Evidence:
    """The live account's store, started thirty days ago and never out of shadow."""
    since = STARTED.started_at
    given = {"changes": (), "live_start": STARTED, "paper": paper_says(), "drills": (), **changes}
    return evidence(mode, since, **given)


def stood_down(at: datetime, left: ExecutionMode, **changes: object) -> Evidence:
    """The live account's store after a stand-down from ``left`` at ``at``."""
    down = ModeChange(
        at=at, from_mode=left, to_mode=SHADOW, direction="downgrade", actor="service", reason="r"
    )
    return replace(
        evidence(SHADOW, at, changes=(down,), live_start=STARTED, paper=paper_says(age=200)),
        **changes,  # type: ignore[arg-type]
    )


def test_the_live_account_s_store_goes_from_shadow_to_live_small(
    shipped_settings: ObliskConfig,
) -> None:
    found = evaluate(SMALL, on_live(), shipped_settings.promotion)
    assert found.passed, found.summary()
    names = [c.name for c in found.criteria]
    assert "paper: 8 weeks of paper" in names
    assert IN_A_ROW in names
    assert "a capped book" in names
    assert next_level(on_live()) is SMALL


@pytest.mark.parametrize(
    ("changes", "fails"),
    [
        ({"paper": None}, "the paper account's record, read in the last 30 days"),
        ({"paper": paper_says(age=31)}, "the paper account's record, read in the last 30 days"),
        ({"paper": paper_says(passed=False)}, "paper: 8 weeks of paper"),
        ({"paper": paper_says(passed=None)}, "paper: 8 weeks of paper"),
        ({"session_events": ()}, IN_A_ROW),
        ({"stuck_intents": 1}, "no stuck intent"),
        ({"capped_book": False}, "a capped book"),
        ({"first_idea": FirstIdea(False, "too small")}, "the capital opens one normal idea"),
        ({"hard_breaker_tripped": True}, "the hard breaker is not latched"),
        (
            {"live_start": replace(STARTED, started_at=NOW - timedelta(days=4))},
            IN_A_ROW,
        ),
    ],
)
def test_real_money_waits_for_each_of_its_conditions(
    shipped_settings: ObliskConfig, changes: dict[str, object], fails: str
) -> None:
    found = evaluate(SMALL, on_live(**changes), shipped_settings.promotion)
    assert not found.passed
    assert failing(found) == {fails}


def test_a_day_off_starts_the_live_account_s_five_days_again(
    shipped_settings: ObliskConfig,
) -> None:
    """Unlike paper's: what they show is that the book will not be left unattended."""
    day = date(2027, 2, 24)
    found = evaluate(SMALL, without(on_live(), day, day, Ending.OFF), shipped_settings.promotion)
    assert failing(found) == {IN_A_ROW}
    assert detail(found, IN_A_ROW).startswith("2 of 5 in a row, 19 clean since 2027-01-30")


def test_the_live_account_s_store_has_no_paper_level_and_skips_none(
    shipped_settings: ObliskConfig,
) -> None:
    for target in (ExecutionMode.PAPER, LIVE):
        assert not evaluate(target, on_live(), shipped_settings.promotion).passed
    small = on_live(SMALL, changes=(change(SMALL, NOW - timedelta(days=100)),))
    assert not evaluate(SMALL, small, shipped_settings.promotion).passed
    assert next_level(small) is LIVE
    assert "3 months of live-small" in {
        c.name for c in evaluate(LIVE, small, shipped_settings.promotion).criteria
    }
    assert next_level(on_live(LIVE, changes=(change(LIVE, NOW),))) is None


@pytest.mark.parametrize("left", [SMALL, LIVE])
def test_after_a_stand_down_one_clean_day_opens_the_way_back(
    shipped_settings: ObliskConfig, left: ExecutionMode
) -> None:
    """The decision that broke and stood the account down is not held against the days after it.
    Nothing of the paper record is asked again."""
    at = NOW - timedelta(days=6)  # a Tuesday at noon; NOW is a Monday
    found = stood_down(at, left)
    found = replace(found, runs=(*found.runs, ran(at.date(), "cycle:us", "error", broke="x")))
    assert next_level(found) is left
    verdict = evaluate(left, found, shipped_settings.promotion)
    assert verdict.passed, verdict.summary()
    assert ("a capped book" in {c.name for c in verdict.criteria}) is (left is SMALL)
    # From live the owner may also choose the smaller level; from live-small, never the bigger.
    assert evaluate(SMALL, found, shipped_settings.promotion).passed
    assert evaluate(LIVE, found, shipped_settings.promotion).passed is (left is LIVE)


BACK = "1 clean trading day of shadow since the stand-down"


@pytest.mark.parametrize(
    ("changes", "fails"),
    [
        ({"runs": ()}, BACK),
        ({"session_events": ()}, BACK),
        ({"uncleared": (NOW - timedelta(hours=1),)}, BACK),
        ({"checks": (drifted(NOW - timedelta(hours=1)),)}, "the account squares"),
        ({"hard_breaker_tripped": True}, "the hard breaker is not latched"),
        ({"stuck_intents": 1}, "no stuck intent"),
    ],
)
def test_the_way_back_stays_closed_while_the_fault_goes_on(
    shipped_settings: ObliskConfig, changes: dict[str, object], fails: str
) -> None:
    found = stood_down(NOW - timedelta(days=6), SMALL, **changes)
    assert fails in failing(evaluate(SMALL, found, shipped_settings.promotion))


def test_only_a_stand_down_from_real_money_leaves_a_level_to_go_back_to() -> None:
    assert fallen_from(()) is None
    assert fallen_from((change(SMALL, NOW),)) is None
    assert fallen_from(evidence(SHADOW, NOW).changes) is None  # it came from paper
    assert fallen_from(stood_down(NOW, LIVE).changes) is LIVE


def test_the_day_of_the_stand_down_is_no_day_of_the_way_back(
    shipped_settings: ObliskConfig,
) -> None:
    found = stood_down(datetime(2027, 2, 26, 12, tzinfo=UTC), SMALL)  # a Friday at noon
    assert failing(evaluate(SMALL, found, shipped_settings.promotion)) == {BACK}


# ── transaction-cost analysis ──


def test_tca_by_hand_and_by_group() -> None:
    found = measure(execution("100.5"))
    assert not isinstance(found, str)
    assert found.realised == pytest.approx(0.005 + 1 / 1005)
    assert found.modelled == pytest.approx(0.002 + 1 / 1005)
    assert found.excess == pytest.approx(0.003)
    sell = measure(replace(execution("99.5"), side=OrderSide.SELL, commission=None))
    assert not isinstance(sell, str)
    assert sell.realised == pytest.approx(0.005)
    assert measure(execution("100", arrival=None)) == "no arrival quote"
    assert "cost model" in str(measure(execution("100", modelled=None)))
    report = analyse(
        [
            execution("100.5"),
            execution("100.3"),
            replace(execution("100.2"), venue="ARCA"),
            execution("100", arrival=None),
        ]
    )
    assert report.fills == 3
    assert report.unmeasured == {"no arrival quote": 1}
    arca, ibis = report.groups
    assert arca.venue == "ARCA"
    assert arca.interval is None
    assert ibis.fills == 2
    assert ibis.excess == pytest.approx(0.002)
    assert ibis.interval is not None
    assert ibis.interval[0] < 0.002 < ibis.interval[1]
    assert report.excess == pytest.approx((0.003 + 0.001 + 0.0) / 3)
    empty = analyse([])
    assert empty.excess is None
    assert empty.interval is None


# ── performance arithmetic ──


def test_a_twr_index_neutralises_flows() -> None:
    readings = [
        Reading(date(2027, 1, 1), D(1000)),
        Reading(date(2027, 1, 2), D(1600)),
        Reading(date(2027, 1, 3), D(1650)),
    ]
    index = nav_index(readings, [ExternalFlow(date(2027, 1, 2), D(500))], timing="in_reading")
    assert [p.value for p in index.points] == [D(1), D("1.1"), D("1.1") * D(1650) / D(1600)]
    assert index.growth == D("1.1") * D(1650) / D(1600) - 1
    lonely = nav_index(readings[:1], [], timing="in_reading")
    assert lonely.growth is None
    assert lonely.reason is not None


def test_a_reference_mix_rebalances_at_each_month_end() -> None:
    days = [date(2027, 1, 30), date(2027, 1, 31), date(2027, 2, 1), date(2027, 2, 2)]
    prices = {
        1: {days[0]: D(100), days[1]: D(110), days[2]: D(110), days[3]: D(121)},
        2: {days[0]: D(100), days[1]: D(100), days[2]: D(100), days[3]: D(100)},
    }

    def price(conid: int, on: date) -> Decimal | None:
        return prices[conid].get(on)

    index = reference_index("mix", {1: D("0.5"), 2: D("0.5")}, days, price)
    values = [p.value for p in index.points]
    assert values[1] == D("1.05")
    # Rebalanced to half and half at 1.05 on 31 January: half of it rises 10 % on 2 February.
    assert values[3] == D("1.05") * D("1.05")
    missing = reference_index(
        "mix", {1: D("0.5"), 3: D("0.5")}, days, lambda c, d: price(c, d) if c != 3 else None
    )
    assert missing.points == ()
    assert "no price of 3" in (missing.reason or "")
    gap = dict(prices[2])
    del gap[days[2]]
    stops = reference_index(
        "mix", {1: D("0.5"), 2: D("0.5")}, days, lambda c, d: (prices[1] if c == 1 else gap).get(d)
    )
    assert len(stops.points) == 2
    assert stops.reason is not None
    assert reference_index("mix", {1: D(1)}, [], price).reason == "no day to measure"


def fill(side: OrderSide, quantity: str, price: str, day: int, conid: int = 1) -> IntentFill:
    return IntentFill(
        Fill(
            execution_id=f"{side.value}{day}{conid}",
            coid=None,
            conid=conid,
            side=side,
            quantity=D(quantity),
            price=D(price),
            commission=D(1),
            executed_at=datetime(2027, 1, day, 15, tzinfo=UTC),
        ),
        Sleeve.SATELLITE,
        ExecutionMode.PAPER,
        IntentRole.ENTRY,
        "r",
    )


def test_each_sleeve_s_profit_by_average_cost() -> None:
    fills = [
        fill(OrderSide.BUY, "10", "100", 1),
        fill(OrderSide.BUY, "10", "110", 2),
        fill(OrderSide.SELL, "5", "120", 3),
        fill(OrderSide.BUY, "1", "50", 4, conid=2),
        fill(OrderSide.BUY, "2", "10", 5, conid=3),
        fill(OrderSide.SELL, "2", "12", 6, conid=3),
        fill(OrderSide.BUY, "1", "50", 20),
    ]
    found = sleeve_pnl(
        fills,
        currency=lambda _conid: "USD",
        multiplier=lambda _conid: D(1),
        rate=lambda _code, _on: D("0.5"),
        price=lambda conid, _on: D(60) if conid == 1 else None,
        on=date(2027, 1, 10),
    )
    assert not isinstance(found, str)
    (satellite,) = found
    cost = (D(1000) * D("0.5") + D("0.5")) + (D(1100) * D("0.5") + D("0.5"))
    basis = cost * 5 / 20
    round_trip = (D(24) * D("0.5") - D("0.5")) - (D(20) * D("0.5") + D("0.5"))
    assert satellite.realised == D(600) * D("0.5") - D("0.5") - basis + round_trip
    assert satellite.held_value == D(15) * D(60)
    assert satellite.unrealised == satellite.held_value - (cost - basis)
    assert satellite.unmarked == (2,)
    assert satellite.commissions == D(3)
    assert (
        sleeve_pnl(
            fills,
            currency=lambda _c: None,
            multiplier=lambda _c: D(1),
            rate=lambda _a, _b: D(1),
            price=lambda _a, _b: None,
            on=date(2027, 1, 10),
        )
        == "instrument 1 has no currency"
    )
    norate = sleeve_pnl(
        fills,
        currency=lambda _c: "USD",
        multiplier=lambda _c: D(1),
        rate=lambda _a, _b: None,
        price=lambda _a, _b: None,
        on=date(2027, 1, 10),
    )
    assert isinstance(norate, str)
    assert "USD rate" in norate


def test_attribution_leaves_the_rest_to_cash() -> None:
    start = [SleevePnl(Sleeve.CORE, D(0), D(10), D(110), D(0), ())]
    end = [
        SleevePnl(Sleeve.CORE, D(5), D(20), D(120), D(0), ()),
        SleevePnl(Sleeve.SATELLITE, D(0), D(3), D(30), D(0), ()),
    ]
    found = attribution(D(1000), D(1150), D(100), start, end)
    assert found.sleeves == {Sleeve.CORE: D(15), Sleeve.SATELLITE: D(3)}
    assert found.cash == D(150) - D(100) - D(18)
