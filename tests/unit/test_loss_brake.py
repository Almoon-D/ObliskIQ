"""The loss brake reads the ideas alone (``capital/ideas.py``, ``decision/breakers.py``; DECISIONS
D193, D234): a market's fall the ideas did not share brakes nothing, the ideas' own halves new
ones and then stops them, and a deposit, a withdrawal, a reset and a day with no value each leave
it right.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from core_rig import seed_closes, seed_vehicle
from ideas_rig import bought, capital, closes_of, filled, sold
from thesis_rig import EMIM_CONID

from obliskiq.capital import ideas as ideas_module
from obliskiq.capital.ideas import IdeaIndex, idea_index
from obliskiq.capital.marks import StoreMarks
from obliskiq.config import ObliskConfig
from obliskiq.config.schema_engines import LossBrakeConfig
from obliskiq.decision.breakers import (
    NOT_MEASURED,
    OK,
    TRIPPED_STATE,
    UNREADABLE,
    BreakerReport,
    LossBrake,
    loss_brake,
    release,
    stored_report,
)
from obliskiq.domain.orders import ExecutionMode, ModeChange, OrderSide
from obliskiq.domain.share_change import ShareDoubt
from obliskiq.store import breakers as repo
from obliskiq.store import fx as fx_repo
from obliskiq.store import orders as order_repo
from obliskiq.store import share_changes as change_repo
from obliskiq.store.breakers import Book, BreakerEvent, ManagedReading
from obliskiq.store.db import Store
from obliskiq.store.thesis_options import HeldTerms

D = Decimal
REFERENCE = 163606916
#: Monday; the closes of the tests end the day before the day each asks about.
START = date(2026, 10, 5)
PAPER, SHADOW = ExecutionMode.PAPER, ExecutionMode.SHADOW


def moment(day: date, hour: int = 12) -> datetime:
    return datetime(day.year, day.month, day.day, hour, 0, tzinfo=UTC)


def after(days: int) -> date:
    return START + timedelta(days=days)


def book_closes(
    store: Store,
    values: Sequence[str],
    *,
    book: Book = "broker",
    reference: Sequence[str] | None = None,
    first: int = 0,
) -> None:
    """The managed book's daily closes from ``START + first``; the reference stands still."""
    for i, value in enumerate(values):
        day = after(first + i)
        unit = "100" if reference is None else reference[i]
        repo.record_reading(
            store,
            ManagedReading(book, day, D(value), REFERENCE, D(unit), True, moment(day, 20)),
        )


def one_idea(
    store: Store,
    closes: Mapping[date, float],
    *,
    mode: ExecutionMode = PAPER,
    capitals: Mapping[int, str] | None = None,
) -> int:
    """All of a capital of 1,000 in one idea, bought at 100 on the first day."""
    for day, value in (capitals or {0: "1000"}).items():
        capital(store, mode, after(day), value, moment(after(day), 8))
    thesis_id = bought(store, mode=mode, at=moment(START), price="100", quantity="10")
    closes_of(store, closes)
    return thesis_id


def closing(*values: float, first: int = 0) -> dict[date, float]:
    return {after(first + i): value for i, value in enumerate(values)}


def report(store: Store, settings: ObliskConfig, day: int, book: Book = "broker") -> BreakerReport:
    return stored_report(store, settings, book, at=moment(after(day), 21))


def brake(store: Store, settings: ObliskConfig, day: int, book: Book = "broker") -> LossBrake:
    found = report(store, settings, day, book).brake
    assert found is not None
    return found


# ── what it reads ──


def test_the_steps_are_the_owner_s_ruling(shipped_settings: ObliskConfig) -> None:
    steps = shipped_settings.portfolio_circuit_breaker.loss_brake.steps
    assert [(step.fall, step.entry_size) for step in steps] == [
        (D("0.10"), D("0.5")),
        (D("0.20"), D(0)),
    ]


def test_a_market_fall_of_30_per_cent_with_the_ideas_flat_brakes_nothing(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    one_idea(store, closing(100, 100, 100, 100))
    book_closes(store, ["1000", "1000", "850", "700"], reference=["100", "100", "85", "70"])
    # The ideas' share of the book fell with it, which is no loss of theirs.
    capital(store, PAPER, after(3), "700", moment(after(3), 8))
    found = report(store, shipped_settings, 3)
    assert found.brake is not None
    assert (found.brake.status, found.brake.fall, found.entry_size) == (OK, 0, 1)
    assert found.entries_stopped is None
    assert found.buys_refused is None  # the breakers excuse the market's fall (D163)


@pytest.mark.parametrize(
    ("price", "status", "size"),
    [
        (90.01, OK, "1"),
        (90, TRIPPED_STATE, "0.5"),
        (80.01, TRIPPED_STATE, "0.5"),
        (80, TRIPPED_STATE, "0"),
    ],
)
def test_the_ideas_own_fall_halves_and_then_stops_new_ones_while_the_market_is_flat(
    store: Store, shipped_settings: ObliskConfig, price: float, status: str, size: str
) -> None:
    one_idea(store, closing(100, 100, price))
    book_closes(store, ["10000", "10000", "10000"])  # nine tenths of the book hides the fall
    found = report(store, shipped_settings, 2)
    assert found.brake is not None
    assert (found.brake.status, found.entry_size) == (status, D(size))
    assert (found.entries_stopped is not None) == (size == "0")
    assert found.buys_refused is None  # the reserve's buys are not the brake's
    assert not found.newly_tripped  # it latches nothing and forces no mode
    assert "the ideas fell" in found.lines()[2]


def test_it_measures_from_the_highest_close_and_eases_as_the_ideas_recover(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    # Each morning's capital holds the profit of the closes before it, as the book's does.
    one_idea(
        store,
        closing(100, 120, 95, 105, 119),
        capitals={0: "1000", 1: "1000", 2: "1200", 3: "950", 4: "1050"},
    )
    book_closes(store, ["1000"] * 5)
    fallen = brake(store, shipped_settings, 2)
    assert (fallen.since, fallen.entry_size) == (after(1), 0)  # 20.8 % below its close at 120
    assert fallen.fall is not None
    assert fallen.fall == pytest.approx(D(1) - D(95) / D(120))
    assert brake(store, shipped_settings, 3).entry_size == D("0.5")
    assert brake(store, shipped_settings, 4).entry_size == 1


def test_a_loss_already_taken_counts_like_one_still_held(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    thesis_id = one_idea(store, closing(100, 100, 100))
    sold(store, thesis_id, at=moment(after(2)), price="88", quantity="10")
    book_closes(store, ["1000"] * 5)
    for day in (2, 4):  # nothing is held now, so nothing but the owner's reset brings it back
        found = brake(store, shipped_settings, day)
        assert (found.fall, found.entry_size) == (D("0.12"), D("0.5"))


def test_a_value_read_inside_the_day_raises_no_peak(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    one_idea(store, closing(100, 100, 130, 100))
    book_closes(store, ["1000", "1000"])
    midday = ManagedReading("broker", after(2), D(1300), None, None, False, moment(after(2)))
    repo.record_reading(store, midday)
    assert brake(store, shipped_settings, 3).fall == 0


# ── what moves the capital and not the ideas ──


def test_a_deposit_and_a_withdrawal_are_no_gain_and_no_loss_of_the_ideas(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    one_idea(
        store,
        closing(100, 100, 100, 100, 95),
        capitals={0: "1000", 1: "5000", 2: "500", 3: "1000"},
    )
    book_closes(store, ["1000", "5000", "500", "1000", "1000"])
    assert brake(store, shipped_settings, 2).fall == 0
    assert brake(store, shipped_settings, 3).fall == 0
    # A loss after either is measured on the capital the ideas had when they made it.
    assert brake(store, shipped_settings, 4).fall == D("0.05")


def test_a_deposit_hides_no_fall(store: Store, shipped_settings: ObliskConfig) -> None:
    one_idea(store, closing(100, 100, 78, 78), capitals={0: "1000", 3: "20000"})
    book_closes(store, ["1000", "1000", "780", "20000"])
    assert brake(store, shipped_settings, 3).entry_size == 0


def test_after_a_reset_it_measures_from_the_closes_that_follow(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    thesis_id = one_idea(store, closing(100, 100, 75, 75, 75, 66))
    book_closes(store, ["1000"] * 6)
    stopped = report(store, shipped_settings, 2)
    assert stopped.entry_size == 0
    assert "obliskiq breakers reset" in str(stopped.entries_stopped)
    at = moment(after(2), 21)
    assert release(store, shipped_settings, at=at, actor="owner", reason="looked") == ["broker"]
    # No close since: untested, so it brakes nothing, and nothing is left to reset.
    young = brake(store, shipped_settings, 2)
    assert (young.status, young.entry_size) == (NOT_MEASURED, 1)
    assert "since the last reset" in young.reason
    assert release(store, shipped_settings, at=at, actor="owner", reason="again") == []
    assert brake(store, shipped_settings, 4).fall == 0
    again = brake(store, shipped_settings, 5)
    assert again.fall == D("0.12")  # 66 after 75: the 100 before the reset is forgotten
    # Every idea sold and the brake still on: only the owner's reset opens the way.
    sold(store, thesis_id, at=moment(after(5), 13), price="50", quantity="10")
    book_closes(store, ["1000"] * 2, first=6)
    assert brake(store, shipped_settings, 7).entry_size == 0
    assert release(
        store, shipped_settings, at=moment(after(7), 21), actor="owner", reason="start again"
    ) == ["broker"]
    book_closes(store, ["1000"] * 2, first=8)
    assert brake(store, shipped_settings, 9).status == OK


def test_a_book_with_nothing_latched_and_no_fall_has_nothing_to_reset(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    one_idea(store, closing(100, 100, 100))
    book_closes(store, ["1000"] * 3)
    at = moment(after(2), 21)
    assert release(store, shipped_settings, at=at, actor="owner", reason="x") == []
    assert repo.latest_reset(store, "broker") is None


# ── what it cannot read ──


def test_with_too_few_closes_or_no_capital_it_is_untested_and_brakes_nothing(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    empty = report(store, shipped_settings, 0)
    assert empty.brake is not None
    assert (empty.brake.status, empty.entry_size) == (NOT_MEASURED, 1)
    book_closes(store, ["1000"] * 3)
    assert brake(store, shipped_settings, 2).status == NOT_MEASURED  # no idea's capital yet
    one_idea(store, closing(100, 100, 70), capitals={2: "1000"})
    young = brake(store, shipped_settings, 2)
    assert (young.status, young.entry_size) == (NOT_MEASURED, 1)
    assert "1 daily close(s) of the ideas so far, 2 needed" in young.reason


def test_a_share_with_no_close_now_that_could_hide_a_fall_stops_new_ideas_and_cancels_none(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    one_idea(store, closing(100, 100))
    book_closes(store, ["1000"] * 12)
    held = report(store, shipped_settings, 9)
    assert held.brake is not None
    assert (held.brake.status, held.brake.entry_size) == (UNREADABLE, 0)
    assert not held.brake.braking  # no measured fall
    assert held.buys_refused is None  # the reserve goes on
    assert "the loss brake cannot be read (no recent close of EMIM" in str(held.entries_stopped)
    # The closes arrive, the days behind them are read too, and the brake is as it was.
    seed_closes(store, EMIM_CONID, closing(*[99.0] * 8, first=2))
    found = brake(store, shipped_settings, 9)
    assert (found.status, found.fall) == (OK, D("0.01"))


def test_a_share_with_no_close_too_small_to_reach_a_step_stops_nothing(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    one_idea(store, closing(100, 100), capitals={0: "20000"})
    book_closes(store, ["20000"] * 12)
    found = brake(store, shipped_settings, 9)
    assert (found.status, found.fall) == (OK, D("0.05"))  # at worst, were it worth nothing
    assert "with nothing counted for EMIM" in found.reason


def test_a_share_that_never_had_a_close_leaves_its_fall_unknown(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    one_idea(store, {}, capitals={0: "20000"})
    book_closes(store, ["20000"] * 12)
    found = brake(store, shipped_settings, 9)
    assert (found.status, found.entry_size) == (UNREADABLE, 0)
    assert "no close of EMIM so far: its fall is unknown" in found.reason


def test_a_past_day_with_no_value_is_left_out_and_the_fall_runs_on(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    # Nothing was collected from the third day to the twelfth; the share came back 15 % lower.
    one_idea(store, closing(100, 100) | closing(85, 85, first=11))
    book_closes(store, ["1000"] * 13)
    found = brake(store, shipped_settings, 12)
    assert (found.status, found.fall, found.since) == (TRIPPED_STATE, D("0.15"), after(8))
    index = idea_index(
        store, shipped_settings, "paper", closes=[after(d) for d in range(13)], today=after(12)
    )
    assert not isinstance(index, str)
    assert (len(index.closes), index.unread) == (11, 2)  # the marks outlive their day by a week


def test_closes_none_of_which_can_be_read_are_not_too_few(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    one_idea(store, closing(100, first=30))
    book_closes(store, ["1000"] * 5, first=10)
    book_closes(store, ["1000"], first=30)
    found = brake(store, shipped_settings, 30)
    assert (found.status, found.entry_size) == (UNREADABLE, 0)
    assert "on 5 more a share held had no close" in found.reason


def test_a_share_that_may_have_split_has_no_price_until_it_is_known(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    one_idea(store, closing(100, 100, 100))
    book_closes(store, ["1000"] * 3)
    doubt = ShareDoubt(
        conid=EMIM_CONID,
        kind="jump",
        opened_at=moment(after(2)),
        session=after(1),
        close=D(100),
        detail="EMIM jumped",
    )
    change_repo.open_doubt(store, doubt)
    assert brake(store, shipped_settings, 2).status == UNREADABLE


def test_a_fill_without_a_rate_makes_it_unreadable_until_its_idea_is_behind_a_reset(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    capital(store, PAPER, START, "1000", moment(START, 8))
    seed_vehicle(store, 265598, "AAPL", "USD")
    seed_closes(store, 265598, closing(*[100.0] * 8))
    thesis_id = bought(
        store, mode=PAPER, at=moment(START), price="100", quantity="5", conid=265598,
        symbol="AAPL", currency="USD",
    )  # fmt: skip
    book_closes(store, ["1000"] * 3)
    found = brake(store, shipped_settings, 2)
    assert (found.status, found.entry_size) == (UNREADABLE, 0)
    assert "the ideas cannot be valued: no USD rate" in found.reason
    sold(store, thesis_id, at=moment(after(2)), price="100", quantity="5")
    repo.record_event(
        store, BreakerEvent(moment(after(2), 21), "broker", "reset", "owner", "looked")
    )
    book_closes(store, ["1000"] * 2, first=3)
    assert brake(store, shipped_settings, 4).status == OK


def test_an_option_counts_as_its_premium_spent(
    store: Store, shipped_settings: ObliskConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    thesis_id = one_idea(store, closing(100, 100, 100), capitals={0: "10000"})
    held = SimpleNamespace(option_conid=777001, currency="EUR", multiplier=100.0)
    monkeypatch.setattr(
        ideas_module.link_repo, "get", lambda _s, n: held if n == thesis_id else None
    )
    monkeypatch.setattr(
        ideas_module.link_repo, "held_terms", lambda _s, _c: HeldTerms(D(100), "EUR", EMIM_CONID)
    )
    filled(
        store, thesis_id=thesis_id, mode=PAPER, side=OrderSide.BUY, at=moment(after(1)),
        price="4", quantity="1", conid=777001, commission="0",
    )  # fmt: skip
    book_closes(store, ["10000"] * 3)
    found = brake(store, shipped_settings, 2)
    assert (found.status, found.fall) == (OK, D("0.04"))
    assert "with nothing counted for the option on EMIM" in found.reason


def test_a_loss_beyond_the_capital_is_a_fall_of_all_of_it(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    # Almost all of the capital withdrawn while the idea is still held.
    one_idea(store, closing(100, 100, 100, 80), capitals={0: "1000", 2: "100"})
    book_closes(store, ["1000", "1000", "1000", "800"])
    found = brake(store, shipped_settings, 3)
    assert (found.status, found.fall, found.entry_size) == (TRIPPED_STATE, 1, 0)


# ── each book its own ──


def test_each_book_reads_its_own_ideas(store: Store, shipped_settings: ObliskConfig) -> None:
    one_idea(store, closing(100, 100, 70), mode=SHADOW)
    capital(store, PAPER, START, "1000", moment(START, 8))
    for book in ("shadow", "broker"):
        book_closes(store, ["1000"] * 3, book=book)  # type: ignore[arg-type]
    assert brake(store, shipped_settings, 2, "shadow").entry_size == 0
    assert brake(store, shipped_settings, 2, "broker").fall == 0
    at = moment(after(2), 21)
    assert release(store, shipped_settings, at=at, actor="owner", reason="x") == ["shadow"]


def test_real_money_does_not_answer_for_what_paper_lost(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    one_idea(store, closing(100, 100, 70))
    book_closes(store, ["1000"] * 3)
    assert brake(store, shipped_settings, 2).entry_size == 0
    live = ExecutionMode.LIVE_SMALL

    def moves(before: ExecutionMode, to: ExecutionMode, hour: int) -> None:
        order_repo.record_mode_change(
            store,
            ModeChange(
                at=moment(after(2), hour),
                from_mode=before,
                to_mode=to,
                direction="upgrade" if to.rank > before.rank else "downgrade",
                actor="test",
                reason="test",
            ),
        )

    moves(SHADOW, PAPER, 19)
    assert brake(store, shipped_settings, 2).entry_size == 0
    moves(PAPER, live, 20)
    assert brake(store, shipped_settings, 2).status == NOT_MEASURED
    # Stood down to shadow, the broker's book is still the live one.
    moves(live, SHADOW, 21)
    assert brake(store, shipped_settings, 2).status == NOT_MEASURED


def test_brake_steps_that_do_not_deepen_are_refused(shipped_settings: ObliskConfig) -> None:
    first, second = shipped_settings.portfolio_circuit_breaker.loss_brake.steps
    for steps in (
        (second, first),
        (first, first),
        (first, second.model_copy(update={"entry_size": D("0.5")})),
    ):
        with pytest.raises(ValueError, match="deeper fall and a smaller entry_size"):
            LossBrakeConfig(steps=steps)
    with pytest.raises(ValueError, match="at least 1"):
        LossBrakeConfig(steps=())


# ── the marks read at once ──


def test_closes_read_at_once_answer_as_one_by_one(store: Store) -> None:
    history: dict[date, Any] = {after(d): 100.0 + d for d in (0, 1, 4, 5, 20)}
    closes_of(store, history)
    seed_vehicle(store, 265598, "AAPL", "USD")
    seed_closes(store, 265598, history)
    fx_repo.record_rates(
        store, [fx_repo.FxRate("USD", after(1), D("0.9"), "test", moment(after(1)))]
    )
    one = StoreMarks(store, base="EUR", max_age_days=7, as_of=after(25))
    many = StoreMarks(store, base="EUR", max_age_days=7, as_of=after(25))
    for conid in (EMIM_CONID, 265598):
        many.read_from(conid, after(3))
        for day in range(-2, 28):
            assert many.price(conid, after(day)) == one.price(conid, after(day)), (conid, day)


# ── edges a small change could move unseen (docs/AUDIT.md, Session 20a) ──


def read_by(settings: ObliskConfig, index: IdeaIndex) -> LossBrake:
    config = settings.portfolio_circuit_breaker
    return loss_brake(
        config.loss_brake.steps, index, minimum=config.min_observations, span="so far"
    )


def test_closes_that_would_just_suffice_had_they_been_read_hold_new_ideas(
    shipped_settings: ObliskConfig,
) -> None:
    minimum = shipped_settings.portfolio_circuit_breaker.min_observations
    closes = tuple((after(day), D(1)) for day in range(minimum - 1))
    short = read_by(shipped_settings, IdeaIndex(closes=closes, now=D(1)))
    assert (short.status, short.entry_size) == (NOT_MEASURED, D(1))
    hidden = read_by(shipped_settings, IdeaIndex(closes=closes, now=D(1), unread=1))
    assert (hidden.status, hidden.entry_size) == (UNREADABLE, D(0))


def test_ideas_that_were_never_worth_anything_are_a_whole_fall(
    shipped_settings: ObliskConfig,
) -> None:
    minimum = shipped_settings.portfolio_circuit_breaker.min_observations
    closes = tuple((after(day), D(0)) for day in range(minimum))
    lost = read_by(shipped_settings, IdeaIndex(closes=closes, now=D(0)))
    assert (lost.status, lost.fall, lost.entry_size) == (TRIPPED_STATE, D(1), D(0))
