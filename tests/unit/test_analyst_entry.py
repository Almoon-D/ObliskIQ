"""What an idea of the analyst needs before real money buys it (``capital/entry.py``; DECISIONS
D232, D234): a recorded pass, its weeks of paper, and a normal idea it can pay for at the
account's size. Each is met, not met or untested, and only three met let it in.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

import pytest
from core_rig import eurusd
from ideas_rig import bought, sold, written_by

from obliskiq.capital.entry import Criterion, analyst_entry, missing
from obliskiq.config import ObliskConfig
from obliskiq.domain.orders import ExecutionMode, ModeChange
from obliskiq.domain.research import ExamReading
from obliskiq.errors import ObliskError
from obliskiq.store import orders as order_repo
from obliskiq.store import repos
from obliskiq.store.db import Store

D = Decimal
NOW = datetime(2027, 3, 1, 20, tzinfo=UTC)
MODEL, OTHER = "gemini-3.5-flash-lite", "gemini-helium"
THETA = 0.03
SHADOW, PAPER = ExecutionMode.SHADOW, ExecutionMode.PAPER


def reading(
    verdict: Literal["go_on", "stop", "cannot_tell"],
    estimate: float | None = 0.05,
    *,
    on: date = date(2027, 1, 5),
    model: str = MODEL,
    beats_fund: bool | None = None,
) -> ExamReading:
    return ExamReading(
        exam="H19",
        model_id=model,
        reading=verdict,
        estimate=estimate,
        theta=THETA,
        beats_fund=beats_fund,
        read_on=on,
    )


def conditions(
    store: Store,
    settings: ObliskConfig,
    *,
    exams: Sequence[ExamReading] = (),
    capital: str | None = "20000",
    now: datetime = NOW,
) -> tuple[Criterion, Criterion, Criterion]:
    found = analyst_entry(
        store,
        settings,
        [MODEL],
        exams=lambda: exams,
        capital=None if capital is None else D(capital),
        now=now,
    )
    exam, paper, cost = found[MODEL]
    return exam, paper, cost


def mode(store: Store, at: datetime, source: ExecutionMode, target: ExecutionMode) -> None:
    up = target is not SHADOW and source is not ExecutionMode.LIVE
    order_repo.record_mode_change(
        store,
        ModeChange(
            at=at,
            from_mode=source,
            to_mode=target,
            direction="upgrade" if up else "downgrade",
            actor="owner",
            reason="test",
        ),
    )


def idea_on_paper(store: Store, at: datetime, *, model: str = MODEL) -> int:
    thesis_id = bought(store, mode=PAPER, at=at, price="50", quantity="2")
    written_by(store, thesis_id, model, at)
    return thesis_id


# ── the exam ──


def test_an_exam_nobody_recorded_is_untested(store: Store, shipped_settings: ObliskConfig) -> None:
    exam, *_ = conditions(store, shipped_settings, exams=[reading("go_on", model=OTHER)])
    assert exam.passed is None
    assert exam.detail == f"no exam of {MODEL} is recorded"


def test_an_exam_that_cannot_be_read_is_untested(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    def unreadable() -> list[ExamReading]:
        raise ObliskError("the registry is not a list")

    found = analyst_entry(
        store, shipped_settings, [MODEL], exams=unreadable, capital=D(20000), now=NOW
    )
    exam = found[MODEL][0]
    assert exam.passed is None
    assert exam.detail == "the exams cannot be read: the registry is not a list"


@pytest.mark.parametrize(
    ("readings", "passed"),
    [
        ([reading("go_on")], True),
        ([reading("go_on", THETA)], True),
        # It adds something, and not enough to pay for its own trading.
        ([reading("go_on", 0.02)], False),
        ([reading("go_on", None)], False),
        ([reading("stop", -0.01)], False),
        ([reading("cannot_tell", 0.04)], False),
        # The last exam that decided counts, whatever the order they were written in.
        ([reading("stop", 0.0, on=date(2027, 2, 1)), reading("go_on")], False),
        ([reading("go_on", on=date(2027, 2, 1)), reading("stop", 0.0)], True),
        # One that cannot tell takes no pass away and gives none.
        ([reading("go_on"), reading("cannot_tell", 0.0, on=date(2027, 2, 1))], True),
        ([reading("stop", 0.0), reading("cannot_tell", 0.05, on=date(2027, 2, 1))], False),
        # Another model's pass is not its own.
        ([reading("go_on", model=OTHER), reading("stop", 0.0)], False),
    ],
)
def test_the_last_exam_that_decided_is_the_pass(
    store: Store, shipped_settings: ObliskConfig, readings: list[ExamReading], passed: bool
) -> None:
    exam, *_ = conditions(store, shipped_settings, exams=readings)
    assert exam.passed is passed


def test_the_exam_says_what_was_read_and_what_it_needed(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    exam, *_ = conditions(store, shipped_settings, exams=[reading("go_on", 0.02)])
    assert exam.detail == (
        f"H19 read go on for {MODEL} on 2027-01-05, estimate +0.0200 (0.03 needed)"
    )


def test_a_go_on_whose_favourites_did_not_beat_the_fund_opens_nothing(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    """The exam on companies' filings (H20, DECISIONS D235): an edge over other situations that
    trails a world fund is no reason to buy them with real money."""
    exam, *_ = conditions(store, shipped_settings, exams=[reading("go_on", beats_fund=False)])
    assert exam.passed is False
    assert exam.detail.endswith("(0.03 needed); it did not beat the world fund")
    exam, *_ = conditions(store, shipped_settings, exams=[reading("go_on", beats_fund=True)])
    assert exam.passed is True
    assert exam.detail.endswith("(0.03 needed); it beat the world fund")


# ── the weeks of paper ──


def test_without_an_idea_held_on_paper_its_weeks_are_untested(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    start = NOW - timedelta(days=80)
    mode(store, start, SHADOW, PAPER)
    _, paper, _ = conditions(store, shipped_settings)
    assert (paper.passed, paper.detail) == (None, "none of its ideas has been held on paper")
    # Another model's weeks, and those of an idea of the owner's, are not its own.
    idea_on_paper(store, start, model=OTHER)
    bought(store, mode=PAPER, at=start, price="50", quantity="2")
    assert conditions(store, shipped_settings)[1].passed is None


@pytest.mark.parametrize(("held", "passed"), [(55, False), (56, True)])
def test_eight_weeks_of_days_with_one_of_its_ideas_held_are_enough(
    store: Store, shipped_settings: ObliskConfig, held: int, passed: bool
) -> None:
    start = NOW - timedelta(days=held - 1)
    mode(store, start - timedelta(days=30), SHADOW, PAPER)
    idea_on_paper(store, start)
    _, paper, _ = conditions(store, shipped_settings)
    assert paper.name == "8 weeks of its ideas on paper"
    assert (paper.passed, paper.detail) == (
        passed,
        f"{held // 7} weeks ({held} days with one of them held)",
    )


def test_only_the_days_in_paper_count_and_two_ideas_at_once_count_once(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    first = NOW - timedelta(days=99)
    mode(store, first, SHADOW, PAPER)
    thesis_id = idea_on_paper(store, first)
    idea_on_paper(store, first + timedelta(days=5))
    sold(store, thesis_id, at=first + timedelta(days=9), price="60", quantity="2")
    # Thirty days of paper, thirty in shadow, and paper again.
    mode(store, first + timedelta(days=29), PAPER, SHADOW)
    mode(store, first + timedelta(days=60), SHADOW, PAPER)
    _, paper, _ = conditions(store, shipped_settings)
    assert paper.detail == "10 weeks (70 days with one of them held)"
    # What came after the day asked about counts for nothing on it.
    early = conditions(store, shipped_settings, now=first + timedelta(days=2))[1]
    assert (early.passed, early.detail) == (False, "0 weeks (3 days with one of them held)")


def test_an_idea_counts_until_its_exit(store: Store, shipped_settings: ObliskConfig) -> None:
    first = NOW - timedelta(days=99)
    mode(store, first, SHADOW, PAPER)
    thesis_id = idea_on_paper(store, first)
    sold(store, thesis_id, at=first + timedelta(days=9), price="60", quantity="2")
    assert conditions(store, shipped_settings)[1].detail == (
        "1 weeks (10 days with one of them held)"
    )


def test_a_mode_the_audit_does_not_date_counts_no_day(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    idea_on_paper(store, NOW - timedelta(days=80))
    assert conditions(store, shipped_settings)[1].passed is None


# ── what a normal idea costs at the size ──


def rate(store: Store) -> None:
    repos.upsert_macro(store, [eurusd(NOW.date() - timedelta(days=3), 1.10)])


def test_the_size_that_pays_a_normal_idea_at_one_percent(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    rate(store)
    *_, cost = conditions(store, shipped_settings, capital="6000")
    # Enough for the limit of each single trade, 2 %, and not for this one.
    assert cost.name == "a normal idea's round trip within 1.0% at the account's size"
    assert cost.passed is False
    assert "6000 EUR makes a normal idea 375.00, which opens in none" in cost.detail
    assert conditions(store, shipped_settings, capital="15000")[2].passed is True


def test_a_size_nobody_named_or_a_rate_nobody_read_is_untested(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    unnamed = conditions(store, shipped_settings, capital=None)[2]
    assert (unnamed.passed, "no capital is named" in unnamed.detail) == (None, True)
    dollars = [e for e in shipped_settings.capital.viability.examples if e.currency == "USD"]
    shown = shipped_settings.capital.viability.model_copy(update={"examples": dollars})
    capital = shipped_settings.capital.model_copy(update={"viability": shown})
    blind = conditions(store, shipped_settings.model_copy(update={"capital": capital}))[2]
    assert (blind.passed, "USD has no rate to the base" in blind.detail) == (None, True)


# ── the three together ──


def test_what_is_missing_is_named_and_nothing_read_is_never_enough() -> None:
    met = Criterion("a", True, "")
    assert missing([met, met]) is None
    assert missing([met, Criterion("b", False, ""), Criterion("c", None, "")]) == (
        "b (not met), c (untested)"
    )
    assert missing([]) == "its conditions, which were not read"


def test_with_the_three_met_nothing_is_missing_and_each_model_has_its_own(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    rate(store)
    start = NOW - timedelta(days=60)
    mode(store, start, SHADOW, PAPER)
    idea_on_paper(store, start)
    found: dict[str, Any] = dict(
        analyst_entry(
            store,
            shipped_settings,
            [MODEL, OTHER],
            exams=lambda: [reading("go_on")],
            capital=D(20000),
            now=NOW,
        )
    )
    assert missing(found[MODEL]) is None
    assert missing(found[OTHER]) == (
        "an exam its model passed (untested), 8 weeks of its ideas on paper (untested)"
    )
