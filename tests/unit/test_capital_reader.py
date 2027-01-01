"""The capital reader over the fake broker: a capped book follows the owner's flows and its own
returns, the whole account manages the NAV less what no sleeve owns, a deposit is deployed in
tranches, and every reading it cannot make stops it with why.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import AsyncIterator, Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import respx
from capital_rig import capital_parts, make_rebalancer, store_close
from fake_broker import EURUSD, FakeBroker
from order_rig import OPTION, Directory, build_rig, spec, terms
from service_rig import EMIM, IBGM, IWDA, SERVICE_VENUES, skeleton_market

from obliskiq.calendars.service import Calendars
from obliskiq.capital.managed import CapitalView
from obliskiq.config import ObliskConfig
from obliskiq.domain.capital import Deposit, Withdrawal, WithdrawalReservation
from obliskiq.domain.orders import (
    UNMANAGED,
    ExecutionMode,
    Fill,
    IntentRole,
    IntentState,
    OrderSide,
    ReconcileStatus,
    Sleeve,
)
from obliskiq.domain.share_change import ShareDoubt
from obliskiq.execution.instruments import UniverseDirectory
from obliskiq.store import capital as capital_repo
from obliskiq.store import orders as repo
from obliskiq.store.share_changes import open_doubt

D = Decimal
NOW = datetime(2026, 10, 21, 8, 0, tzinfo=UTC)
PAPER, SHADOW = ExecutionMode.PAPER, ExecutionMode.SHADOW


@pytest.fixture(scope="module")
def calendars(shipped_settings: ObliskConfig) -> Calendars:
    return Calendars.from_settings(
        shipped_settings, reference=date(2026, 10, 9), venues=SERVICE_VENUES
    )


@pytest.fixture
async def rig(
    make_session: Callable[..., Any],
    shipped_settings: ObliskConfig,
    calendars: Calendars,
    tmp_path: Path,
) -> AsyncIterator[Any]:
    with respx.mock(assert_all_called=False) as router:
        broker = FakeBroker(router)
        built = await build_rig(
            settings=shipped_settings,
            session=make_session(),
            broker=broker,
            tmp_path=tmp_path,
            calendars=calendars,
        )
        skeleton_market(broker)
        built.clock.now = NOW
        await built.reconciled()
        await built.to_paper()
        yield built
        await built.aclose()


def settings_with(settings: ObliskConfig, **capital: Any) -> ObliskConfig:
    return settings.model_copy(update={"capital": settings.capital.model_copy(update=capital)})


async def read(rig: Any, mode: ExecutionMode = PAPER, **kw: Any) -> CapitalView | str:
    return await capital_parts(rig, **kw).capital.read(mode)


async def sold(rig: Any, conid: int, units: str, price: str) -> None:
    """A sale the simulation made."""
    stored = await rig.intent(
        terms(conid=conid, quantity=units, limit=price, side=OrderSide.SELL),
        role=IntentRole.EXIT,
        reason="target",
        state=IntentState.SUBMITTED,
        mode=SHADOW,
    )
    fill = Fill(
        execution_id=f"sold-{units}", coid=stored.coid, conid=conid, side=OrderSide.SELL,
        quantity=D(units), price=D(price), commission=D(1), executed_at=NOW, simulated=True,
    )  # fmt: skip
    await rig.store(repo.upsert_fills, [fill])
    await rig.book.advance(stored.intent.intent_id, IntentState.FILLED, "test")


async def bought(rig: Any, conid: int, units: str, price: str, *, mode: ExecutionMode) -> None:
    stored = await rig.intent(
        terms(conid=conid, quantity=units, limit=price), state=IntentState.SUBMITTED, mode=mode
    )
    await rig.store(
        repo.upsert_fills,
        [
            Fill(
                execution_id=f"{conid}-{units}-{mode}",
                coid=stored.coid,
                conid=conid,
                side=OrderSide.BUY,
                quantity=D(units),
                price=D(price),
                commission=D(1),
                executed_at=NOW,
                simulated=mode is SHADOW,
            )
        ],
    )
    await rig.book.advance(stored.intent.intent_id, IntentState.FILLED, "test")
    if mode is not SHADOW:
        rig.broker.hold(conid, units, "EUR")
        await rig.assign(conid, Sleeve.CORE)


def deposit(amount: str, **kw: Any) -> Deposit:
    return Deposit(
        amount=D(amount), currency="EUR", on=NOW.date(), recorded_at=NOW, recorded_by="o", **kw
    )


# ── a capped book ──


async def test_a_capped_book_follows_its_fills_flows_and_returns(rig: Any) -> None:
    await bought(rig, IBGM, "3", "170", mode=PAPER)  # 511 paid with the commission
    view = await read(rig)
    assert isinstance(view, CapitalView)
    assert view.book_cash == D(489)
    assert view.book_value == D("532.50")  # marked at the mid: a gain of 21.50 kept
    assert view.managed == D("1021.50")
    await rig.store(capital_repo.record_flow, deposit("500"))
    await rig.store(
        capital_repo.record_flow,
        Withdrawal(amount=D(100), currency="EUR", on=NOW.date(), recorded_at=NOW, recorded_by="o"),
    )
    after = await read(rig)
    assert isinstance(after, CapitalView)
    assert after.managed == D("1421.50")  # a paper account's cash never moved: the book did
    outside = deposit("50", in_book=False)
    await rig.store(capital_repo.record_flow, outside)
    assert (await read(rig)).managed == D("1421.50")  # type: ignore[union-attr]


async def test_shadow_reads_the_books_simulated_fills_only(rig: Any) -> None:
    await bought(rig, EMIM, "2", "46", mode=SHADOW)
    shadow = await read(rig, SHADOW)
    assert isinstance(shadow, CapitalView)
    assert [(h.conid, h.units) for h in shadow.holdings] == [(EMIM, D(2))]
    assert shadow.book_cash == D(907)  # 1,000 less 92 and the commission
    paper = await read(rig, PAPER)
    assert isinstance(paper, CapitalView)
    assert paper.holdings == ()


async def test_a_simulated_sale_leaves_the_simulated_book(rig: Any) -> None:
    await bought(rig, EMIM, "3", "46", mode=SHADOW)
    await sold(rig, EMIM, "1", "47")
    left = await read(rig, SHADOW)
    assert isinstance(left, CapitalView)
    assert [(h.conid, h.units) for h in left.holdings] == [(EMIM, D(2))]
    assert left.book_cash == 1000 - 3 * 46 - 1 + 47 - 1
    await sold(rig, EMIM, "2", "47")
    gone = await read(rig, SHADOW)
    assert isinstance(gone, CapitalView)
    assert gone.holdings == ()


async def test_a_deposit_is_deployed_in_tranches(rig: Any) -> None:
    deployment = rig.settings.capital.deployment.model_copy(update={"tranche_days": 4})
    settings = settings_with(rig.settings, deployment=deployment)
    await rig.store(capital_repo.record_flow, deposit("800"))
    plan = await make_rebalancer(rig, settings).survey(PAPER)
    assert plan.capital is not None
    assert plan.capital.managed == D(1800)
    # A quarter of the 800 released today: 1,800 less 600 held back and the floor of 25.
    assert plan.spendable == D(1800) - D(600) - D(25)
    rig.clock.now = NOW + timedelta(days=3)
    await rig.reconciled()
    later = await make_rebalancer(rig, settings).survey(PAPER)
    assert later.spendable == D(1800) - D(25)


# ── the whole account ──


async def test_the_whole_account_counts_unmanaged_holdings_but_never_invests_them(
    rig: Any,
) -> None:
    whole = settings_with(rig.settings, mode="whole_account", cap_base=None)
    rig.broker.hold(EMIM, "100", "EUR")  # the owner's own: unmanaged
    await rig.assign(EMIM, UNMANAGED)
    view = await read(rig, settings=whole)
    assert isinstance(view, CapitalView)
    assert view.unmanaged == D("4642")  # IBKR's mark
    assert view.investable == D(100000) - D(4642)
    assert view.detail == "the whole account"
    await rig.store(
        capital_repo.record_reservation,
        WithdrawalReservation(
            amount=D(1000), currency="EUR", due_date=NOW.date() + timedelta(days=5),
            reason="r", created_at=NOW, created_by="o", updated_at=NOW,
        ),
    )  # fmt: skip
    reserved = await read(rig, settings=whole)
    assert isinstance(reserved, CapitalView)
    assert reserved.investable == D(100000) - D(4642) - D(1000)


async def test_what_is_in_dollars_is_counted_at_what_a_dollar_is_worth(rig: Any) -> None:
    """The owner's own shares, and the withdrawals promised, one of them not being raised yet."""
    whole = settings_with(rig.settings, mode="whole_account", cap_base=None)
    rig.broker.cash["USD"] = (D(0), D("0.80"))
    rig.broker.hold(IWDA, "10", "USD")
    rig.broker.marks[IWDA] = D(150)
    for amount, days in ((1000, 5), (500, 60)):
        promised = WithdrawalReservation(
            amount=D(amount), currency="USD", due_date=NOW.date() + timedelta(days=days),
            reason="r", created_at=NOW, created_by="o", updated_at=NOW,
        )  # fmt: skip
        await rig.store(capital_repo.record_reservation, promised)
    view = await read(rig, settings=whole)
    assert isinstance(view, CapitalView)
    assert (view.unmanaged, view.reserved, view.waiting) == (D(1200), D(1200), D(400))
    assert view.investable == D(100000) - D(1200) - D(1200)


# ── what stops it ──


async def test_every_reading_it_cannot_make_stops_it_with_why(rig: Any) -> None:
    rig.broker.hold(EMIM, "10", "EUR")  # unregistered: unmanaged
    del rig.broker.marks[EMIM]
    assert "carries no market value" in str(await read(rig))
    rig.broker.marks[EMIM] = D("46.42")
    rig.broker.hold(EMIM, "10", "GBP")  # a currency with no rate
    assert "has no rate" in str(await read(rig))
    rig.broker.positions.pop(EMIM)
    await rig.store(
        capital_repo.record_reservation,
        WithdrawalReservation(
            amount=D(10), currency="CHF", due_date=NOW.date(), reason="r", created_at=NOW,
            created_by="o", updated_at=NOW,
        ),
    )  # fmt: skip
    assert "CHF has no rate" in str(await read(rig))


async def test_a_book_fill_nobody_describes_or_foreign_cash_without_a_rate_stops_it(
    rig: Any,
) -> None:
    await bought(rig, IBGM, "1", "170", mode=PAPER)
    narrow = UniverseDirectory(
        i for i in UniverseDirectory.from_settings(rig.settings).instruments() if i.conid != IBGM
    )
    assert "cannot be priced in cash" in str(await read(rig, directory=narrow))
    rig.broker.positions.pop(IBGM)
    assert "cannot be priced in cash" in str(await read(rig, directory=narrow))
    await rig.store(
        capital_repo.record_flow,
        Deposit(amount=D(5), currency="GBP", on=NOW.date(), recorded_at=NOW, recorded_by="o"),
    )
    assert "cannot be valued" in str(await read(rig))


# ── a holding without a quote ──


async def test_a_holding_without_a_quote_is_valued_at_ibkrs_mark_and_named(rig: Any) -> None:
    """A company whose contract is replaced has no quote any more: it does not stop the book."""
    await bought(rig, IBGM, "3", "170", mode=PAPER)
    del rig.broker.quotes[IBGM]
    rig.broker.marks[IBGM] = D("176")
    view = await read(rig)
    assert isinstance(view, CapitalView)
    assert (view.apart, view.book_value, view.managed) == (None, D(528), D(1017))
    assert view.aged == ("IBGM has no quote now: valued at IBKR's mark of the position",)


async def test_a_mark_is_its_own_position_s_and_in_its_own_currency(rig: Any) -> None:
    """Listed after another holding, and in dollars worth 0.80 euros."""
    rig.broker.hold(IBGM, "3", "EUR")
    rig.broker.marks[IBGM] = D(176)
    await rig.assign(IBGM, UNMANAGED)
    await bought(rig, IWDA, "2", "150", mode=PAPER)
    rig.broker.hold(IWDA, "2", "USD")
    rig.broker.marks[IWDA] = D(150)
    rig.broker.cash["USD"] = (D(0), D("0.80"))
    del rig.broker.quotes[IWDA]
    view = await read(rig)
    assert isinstance(view, CapitalView)
    assert [(h.conid, h.value) for h in view.holdings] == [(IWDA, D(240))]


async def test_the_last_stored_close_values_it_where_ibkr_marks_nothing(rig: Any) -> None:
    await bought(rig, EMIM, "2", "46", mode=SHADOW)
    del rig.broker.quotes[EMIM]
    oldest = NOW.date() - timedelta(days=rig.settings.scoreboard.max_mark_age_days)
    await rig.store(store_close, EMIM, 45.5, oldest)
    view = await read(rig, SHADOW)
    assert isinstance(view, CapitalView)
    assert (view.apart, view.book_value) == (None, D(91))
    assert view.aged == (f"EMIM has no quote now: valued at its last stored price, of {oldest}",)
    # On the broker's book too, when its mark is 0 (IBKR's way of having none).
    await bought(rig, EMIM, "2", "46", mode=PAPER)
    rig.broker.marks[EMIM] = D(0)
    paper = await read(rig)
    assert isinstance(paper, CapitalView)
    assert (paper.apart, paper.book_value) == (None, D(91))


async def test_a_holding_with_no_price_at_all_leaves_the_book_without_a_value(rig: Any) -> None:
    await bought(rig, EMIM, "2", "46", mode=SHADOW)
    del rig.broker.quotes[EMIM]
    stale = NOW.date() - timedelta(days=rig.settings.scoreboard.max_mark_age_days + 1)
    await rig.store(store_close, EMIM, 45.5, stale)
    view = await read(rig, SHADOW)
    assert isinstance(view, CapitalView)
    assert (view.apart, view.aged) == ("a held position has no price: EMIM", ())
    assert view.holdings[0].value is None  # never counted at nothing as if it had been lost


async def test_a_mark_in_a_currency_without_a_rate_values_nothing(rig: Any) -> None:
    """IBKR marks the position in Swiss francs, which the account's ledger gives no rate for."""
    await bought(rig, EMIM, "2", "46", mode=PAPER)
    del rig.broker.quotes[EMIM]
    rig.broker.marks[EMIM] = D("46")
    held, _ = rig.broker.positions[EMIM]
    rig.broker.positions[EMIM] = (held, "CHF")
    view = await read(rig)
    assert isinstance(view, CapitalView)
    assert (view.apart, view.aged) == ("a held position has no price: EMIM", ())


async def test_a_share_in_pence_is_never_valued_at_a_mark_whose_unit_is_not_known(rig: Any) -> None:
    """Vodafone at a pound: IBKR's mark of 100 may be pence, and the stored close is in pounds."""
    vodafone = 140148322
    await bought(rig, vodafone, "20", "1", mode=PAPER)
    rig.broker.positions[vodafone] = (D(20), "GBP")
    rig.broker.cash["GBP"] = (D(0), D("1.25"))
    rig.broker.quotes.pop(vodafone, None)
    rig.broker.marks[vodafone] = D(100)
    view = await read(rig)
    assert isinstance(view, CapitalView)
    assert (view.apart, view.aged) == ("a held position has no price: VOD", ())
    await rig.store(store_close, vodafone, 1.0, NOW.date())
    view = await read(rig)
    assert isinstance(view, CapitalView)
    assert view.holdings[0].value == D(25)


async def test_a_stored_price_of_an_option_is_of_one_share_and_in_dollars(rig: Any) -> None:
    await bought(rig, OPTION, "2", "3", mode=SHADOW)
    await rig.store(store_close, OPTION, 4.5, NOW.date(), currency="USD")
    rig.broker.cash["USD"] = (D(0), D("0.80"))
    view = await read(rig, SHADOW, directory=Directory())
    assert isinstance(view, CapitalView)
    assert view.book_value == 2 * D("4.5") * 100 * D("0.80")


async def test_a_stored_close_in_a_currency_without_a_rate_values_nothing(rig: Any) -> None:
    await bought(rig, IWDA, "1", "146", mode=SHADOW)
    await rig.store(store_close, IWDA, 146.5, NOW.date())
    del rig.broker.quotes[IWDA]
    del rig.broker.quotes[EURUSD]
    rig.broker.cash = {"EUR": (D(10000), None)}
    assert await read(rig, SHADOW) == "the book's cash in a foreign currency cannot be valued"


async def test_an_unreadable_account_or_nav_manages_nothing(rig: Any) -> None:
    rig.broker.unavailable.add("positions")
    assert "the account cannot be read" in str(await read(rig))
    rig.broker.unavailable.clear()
    for unread in (None, D(0), D("-5")):
        rig.broker.nav = unread
        assert "nothing is managed" in str(await read(rig))


async def test_a_conversion_in_the_book_moves_its_cash_but_is_no_holding(rig: Any) -> None:
    await rig.book_owns("116.51")
    conversion = await rig.intent(
        terms(side=OrderSide.BUY, cash="116.51", conversion=True, conid=EURUSD),
        role=IntentRole.CONVERSION,
        reason="fund a trade",
        state=IntentState.SUBMITTED,
        mode=SHADOW,
    )
    await rig.store(
        repo.upsert_fills,
        [
            Fill(
                execution_id="fx-1", coid=conversion.coid, conid=EURUSD, side=OrderSide.BUY,
                quantity=D(100), price=D("1.1651"), commission=D(0), executed_at=NOW,
                simulated=True,
            )
        ],
    )  # fmt: skip
    view = await read(rig, SHADOW)
    assert isinstance(view, CapitalView)
    assert view.holdings == ()
    # Buying EUR.USD: 100 euros in, the book's 116.51 dollars out.
    assert view.book_cash == D("1100")


# ── cash and holdings of the same moment (DECISIONS D219) ──

APART = "not of the same moment"


async def anchored(rig: Any) -> None:
    """A real reconciliation: its reads are what later positions are compared with."""
    run = await rig.reconciler.run()
    assert run.status is ReconcileStatus.GREEN, run.findings


def fill_of(stored: Any, conid: int, side: OrderSide, units: str, price: str, rig: Any) -> Fill:
    return Fill(
        execution_id=f"{side.value}-{conid}-{units}", coid=stored.coid, conid=conid,
        side=side, quantity=D(units), price=D(price), commission=D(1),
        executed_at=rig.clock(), simulated=False,
    )  # fmt: skip


async def trade(rig: Any, conid: int, side: OrderSide, units: str, price: str) -> None:
    """A fill of the bot's recorded now; the broker's position is the test's to move."""
    role = IntentRole.ENTRY if side is OrderSide.BUY else IntentRole.EXIT
    stored = await rig.intent(
        terms(conid=conid, side=side, quantity=units, limit=price),
        role=role,
        reason="entry" if side is OrderSide.BUY else "rebalance",
        state=IntentState.SUBMITTED,
    )
    await rig.store(repo.upsert_fills, [fill_of(stored, conid, side, units, price, rig)])


async def apart(rig: Any) -> str | None:
    view = await read(rig)
    assert isinstance(view, CapitalView), view
    return view.apart


async def test_a_buy_that_shows_one_side_only_is_no_value_of_the_book(rig: Any) -> None:
    rig.make_execution()
    await anchored(rig)
    assert await apart(rig) is None
    rig.clock.advance(1)
    await trade(rig, IBGM, OrderSide.BUY, "3", "177.50")
    # The cash is spent and the position is not shown: 466.50 of 1,000 would be a false loss.
    assert f"{APART}: the broker holds 0 of conid {IBGM}" in str(await apart(rig))
    rig.broker.hold(IBGM, "3", "EUR")
    assert f"{APART}: conid {IBGM} was bought and is not registered" in str(await apart(rig))
    await rig.assign(IBGM, Sleeve.CORE)
    whole = await read(rig)
    assert isinstance(whole, CapitalView)
    assert (whole.apart, whole.managed) == (None, D(999))  # the commission


async def test_a_sale_that_shows_one_side_only_is_no_value_of_the_book(rig: Any) -> None:
    rig.make_execution()
    await bought(rig, IBGM, "3", "177.50", mode=PAPER)
    rig.clock.advance(1)
    await anchored(rig)
    rig.clock.advance(1)
    rig.broker.positions.pop(IBGM)  # sold, and the trade is not recorded yet
    assert f"the broker holds 0 of conid {IBGM}, the bot's fills say 3" in str(await apart(rig))
    await trade(rig, IBGM, OrderSide.SELL, "3", "177.50")
    sold = await read(rig)
    assert isinstance(sold, CapitalView)
    assert (sold.apart, sold.managed) == (None, D(998))
    rig.broker.hold(IBGM, "3", "EUR")  # the trade is recorded and the position still shown
    assert "the broker holds 3.0 of conid" in str(await apart(rig))


async def test_a_stop_made_in_shadow_pays_the_brokers_book_what_it_sold(rig: Any) -> None:
    """A mode set down to shadow keeps placing the broker's stops (DECISIONS D204): what one
    sells is the broker's book's money, whatever mode the stop was made in."""
    described = UniverseDirectory.from_settings(rig.settings).describe(IBGM)
    assert described is not None
    rig.directory.add(described)
    rig.make_execution()
    entry = await rig.intent(
        terms(conid=IBGM, quantity="3", limit="177.50"),
        state=IntentState.SUBMITTED,
        protective=spec("170"),
    )
    await rig.store(repo.upsert_fills, [fill_of(entry, IBGM, OrderSide.BUY, "3", "177.50", rig)])
    rig.broker.hold(IBGM, "3", "EUR")
    await rig.assign(IBGM, Sleeve.CORE)
    await rig.modes.downgrade(SHADOW, actor="test", reason="a breaker fired")
    (placed,) = await rig.protective.verify()
    assert placed.action == "placed", placed.detail
    rig.clock.advance(1)
    await anchored(rig)
    rig.clock.advance(1)
    (stop,) = rig.broker.live()
    rig.broker.trade_clock, rig.broker.settle_cash = rig.clock, True
    rig.broker.fill(stop.order_id, price="170")
    rig.clock.advance(600)  # past the settling grace: the run anchors on what the broker shows
    await anchored(rig)
    view = await read(rig, PAPER)
    assert isinstance(view, CapitalView)
    assert (view.apart, view.holdings) == (None, ())
    # 1,000 less the 22.50 the stop lost and the commissions, not less the whole position.
    assert D(970) < view.managed < D("977.50")
    shadow = await read(rig, SHADOW)
    assert isinstance(shadow, CapitalView)
    assert shadow.managed == D(1000)  # the simulated book had no part in it


async def test_a_partial_fill_and_one_in_the_anchors_own_second_agree(rig: Any) -> None:
    rig.make_execution()
    await anchored(rig)
    await trade(rig, IBGM, OrderSide.BUY, "2", "177.50")  # may or may not be in the anchor
    rig.broker.hold(IBGM, "2", "EUR")
    await rig.assign(IBGM, Sleeve.CORE)
    assert await apart(rig) is None
    rig.clock.advance(1)
    await trade(rig, IBGM, OrderSide.BUY, "1", "177.50")
    rig.broker.hold(IBGM, "3", "EUR")
    assert await apart(rig) is None


async def test_what_is_not_the_books_never_sets_it_apart(rig: Any) -> None:
    rig.make_execution()
    await anchored(rig)
    rig.clock.advance(1)
    rig.broker.hold(EMIM, "100", "EUR")  # the owner's own, moved by hand
    await rig.assign(EMIM, UNMANAGED)
    assert await apart(rig) is None
    conversion = await rig.intent(
        terms(side=OrderSide.BUY, cash="116.51", conversion=True, conid=EURUSD),
        role=IntentRole.CONVERSION,
        reason="fund a trade",
        state=IntentState.SUBMITTED,
    )
    await rig.store(
        repo.upsert_fills,
        [
            Fill(
                execution_id="fx-real", coid=conversion.coid, conid=EURUSD, side=OrderSide.BUY,
                quantity=D(100), price=D("1.1651"), commission=D(0), executed_at=rig.clock(),
                simulated=False,
            )
        ],
    )  # fmt: skip
    assert await apart(rig) is None  # a conversion has no position to wait for
    await bought(rig, IBGM, "1", "170", mode=SHADOW)  # no position at the broker, by design
    shadow = await read(rig, SHADOW)
    assert isinstance(shadow, CapitalView)
    assert shadow.apart is None


async def test_a_book_set_apart_plans_no_trade_of_the_reserve_and_no_withdrawal(rig: Any) -> None:
    rig.make_execution()
    await anchored(rig)
    rig.clock.advance(1)
    await trade(rig, IBGM, OrderSide.BUY, "3", "177.50")
    await rig.store(
        capital_repo.record_reservation,
        WithdrawalReservation(
            amount=D(300), currency="EUR", due_date=NOW.date() + timedelta(days=5), reason="r",
            created_at=NOW, created_by="o", updated_at=NOW,
        ),
    )  # fmt: skip
    reserve = await make_rebalancer(rig).survey(PAPER)
    assert APART in str(reserve.blocked)
    assert reserve.breakers is not None
    assert APART in str(reserve.breakers.buys_refused)
    withdrawal = await capital_parts(rig).planner.survey(PAPER)
    assert APART in str(withdrawal.blocked)


async def test_a_holding_that_may_have_split_sets_the_book_apart(rig: Any) -> None:
    """Its units are of the old shares and its price perhaps of the new: no value of the book."""
    await bought(rig, EMIM, "2", "46", mode=SHADOW)
    assert (await read(rig, SHADOW)).apart is None
    doubt = ShareDoubt(
        conid=EMIM, kind="jump", opened_at=NOW, session=NOW.date(),
        close=D(46), detail="it may have split",
    )  # fmt: skip
    await rig.store(open_doubt, doubt.model_copy(update={"conid": IBGM}))
    assert (await read(rig, SHADOW)).apart is None  # one the book does not hold
    await rig.store(open_doubt, doubt)
    assert (await read(rig, SHADOW)).apart == "it may have split"
