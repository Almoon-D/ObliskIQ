"""Edges of the gate that a small change could move unseen (docs/AUDIT.md, the mutation pass of
Session 20a): each test fails when the one operator it names is changed.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Sequence
from datetime import date, timedelta
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest
from fake_broker import EURUSD
from order_rig import EUR_ETF, OPTION, STOCK, US_ETF, spec, terms, whatif_answer

from obliskiq.config import load_config
from obliskiq.domain.orders import (
    ClearanceAction,
    ExecutionMode,
    Fill,
    IntentRole,
    IntentState,
    OrderSide,
    Position,
    PretradeClearance,
)
from obliskiq.execution.boundary import OrderAlertKind
from obliskiq.execution.pretrade import PretradeRefusal, Reason
from obliskiq.ibkr.orders import PlacementStatus
from obliskiq.store import orders as repo


@pytest.fixture
def rig(order_rig: Any) -> Any:
    order_rig.ready()
    return order_rig


async def answer(rig: Any, stored: Any, **kwargs: Any) -> Any:
    return await rig.gate.clear(stored.intent, **kwargs)


async def codes(rig: Any, stored: Any, **kwargs: Any) -> tuple[str, ...]:
    """The codes a clearance is refused with; none when it is given."""
    found = await answer(rig, stored, **kwargs)
    return found.codes if isinstance(found, PretradeRefusal) else ()


async def place(rig: Any, stored: Any) -> Any:
    clearance = await answer(rig, stored)
    assert isinstance(clearance, PretradeClearance), clearance
    result = await rig.boundary.place(stored.intent.intent_id, clearance)
    assert result.status is PlacementStatus.PLACED
    return rig.broker.orders[result.order_id]


async def conversion(rig: Any, cash: str = "1000", *, out: bool = False) -> Any:
    """Euros sold for dollars, or dollars (``out``) for euros."""
    side, limit = (OrderSide.BUY, "1.168") if out else (OrderSide.SELL, "1.162")
    return await rig.intent(
        terms(side=side, cash=cash, limit=limit, conversion=True, conid=EURUSD),
        role=IntentRole.CONVERSION,
        reason="funding",
    )


def pair_quote(rig: Any, **extra: Any) -> None:
    rig.broker.quote(EURUSD, bid="1.1649", ask="1.1651", last="1.165", sigma="8%", **extra)


# ── the mode ──


async def test_a_sale_that_is_no_stop_is_not_written_in_shadow(rig: Any) -> None:
    """Shadow writes protective stops alone (D204)."""
    await rig.hold(STOCK, "10")
    sale = await rig.staged(side=OrderSide.SELL)
    await rig.modes.stand_down(actor="test", reason="test")
    assert Reason.MODE_FORBIDS_WRITE in await codes(rig, sale)


@pytest.mark.parametrize("side", [OrderSide.BUY, OrderSide.SELL])
async def test_only_what_adds_risk_is_held_to_the_level_it_was_made_for(
    rig: Any, monkeypatch: pytest.MonkeyPatch, side: OrderSide
) -> None:
    await rig.hold(STOCK, "10")
    role, reason = (
        (IntentRole.ENTRY, "entry") if side is OrderSide.BUY else (IntentRole.EXIT, "target")
    )
    made = await rig.intent(
        terms(side=side), role=role, reason=reason, mode=ExecutionMode.LIVE_SMALL
    )

    async def live() -> ExecutionMode:
        return ExecutionMode.LIVE

    monkeypatch.setattr(rig.modes, "current", live)
    assert (Reason.INTENT_MODE in await codes(rig, made)) is (side is OrderSide.BUY)


# ── the quotes ──


async def test_a_conversion_never_rests_on_a_quote_from_a_closed_market(rig: Any) -> None:
    pair_quote(rig, availability="ZP")
    assert await codes(rig, await conversion(rig)) == (Reason.QUOTE_POLICY,)
    pair_quote(rig)
    assert await codes(rig, await conversion(rig)) == ()


async def test_an_option_takes_a_delayed_quote_on_paper_alone(
    rig: Any,
) -> None:
    await rig.hold(OPTION, "2")
    shipped = load_config(Path(__file__).parents[2] / "config").settings.execution
    execution = rig.settings.execution.model_copy(
        update={"paper_quote_policy": shipped.paper_quote_policy}
    )
    rig.make_gate(settings=rig.settings.model_copy(update={"execution": execution}))
    rig.broker.quote(OPTION, bid="4.9", ask="5.1", last="5", option=True, availability="DP")
    close = {"side": OrderSide.SELL, "quantity": "1", "limit": "4.98"}
    paper = await answer(rig, await rig.staged(OPTION, **close))
    assert isinstance(paper, PretradeClearance), paper
    assert paper.paper
    await rig.modes.stand_down(actor="test", reason="test")
    shadow = await rig.intent(
        terms(conid=OPTION, side=OrderSide.SELL, quantity="1", limit="4.98"),
        role=IntentRole.EXIT,
        reason="target",
        mode=ExecutionMode.SHADOW,
    )
    refused = await rig.gate.check(shadow.intent, assume={}, simulated=True)
    assert refused is not None
    assert refused.codes == (Reason.QUOTE_POLICY,)


async def test_an_options_underlying_is_read_as_the_share_it_is(
    rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await rig.hold(OPTION, "1")
    rig.broker.marks[OPTION] = D(5)
    asked: dict[int, bool] = {}
    read = rig.reader.quote

    async def quote(conid: int, *, option: bool) -> Any:
        asked[conid] = option
        return await read(conid, option=option)

    monkeypatch.setattr(rig.reader, "quote", quote)
    close = await rig.staged(OPTION, side=OrderSide.SELL, quantity="1", limit="4.98")
    assert await codes(rig, close) == ()
    pair_quote(rig)
    assert await codes(rig, await conversion(rig)) == ()
    assert asked == {OPTION: True, STOCK: False, EURUSD: False}


async def test_a_blocked_option_close_is_told_whatever_else_refuses_it(rig: Any) -> None:
    close = await rig.staged(OPTION, side=OrderSide.SELL, quantity="1", limit="4.98")
    rig.broker.snapshot = False  # a second reason, beside the missing quote
    del rig.broker.quotes[OPTION]
    refused = await codes(rig, close)
    assert set(refused) == {Reason.ACCOUNT_UNREADABLE, Reason.QUOTE_POLICY}
    assert [a.kind for a in rig.alerts] == [OrderAlertKind.OPTION_CLOSE_BLOCKED]


async def test_an_option_is_date_critical_from_the_first_day_it_must_be_closed(rig: Any) -> None:
    """The calendars then refuse a day their sources disagree on."""
    await rig.hold(OPTION, "1")
    seen: list[bool] = []

    class Watched:
        def __getattr__(self, name: str) -> Any:
            return getattr(rig.calendars, name)

        def tradability(self, *args: Any, date_critical: bool = False, **kwargs: Any) -> Any:
            seen.append(date_critical)
            return rig.calendars.tradability(*args, date_critical=date_critical, **kwargs)

    rig.make_gate(calendars=Watched())
    close = await rig.staged(OPTION, side=OrderSide.SELL, quantity="1", limit="4.98")
    for day, critical in ((27, True), (28, False)):  # the tenth session before it: the 13th, today
        rig.directory.instruments[OPTION] = rig.directory.instruments[OPTION].model_copy(
            update={"expiry": date(2026, 10, day)}
        )
        seen.clear()
        assert await codes(rig, close) == ()
        assert seen == [critical, critical]


# ── the protective spec ──


async def test_a_stop_may_rest_at_the_widest_offset_and_with_its_limit_at_the_stop(
    rig: Any,
) -> None:
    await rig.hold(STOCK, "20")
    widest = rig.settings.execution.protective.limit_offset.max_fraction
    for limit, protective in (("95", spec("95")), ("94.5", spec("95", widest))):
        stop = await rig.intent(
            terms(side=OrderSide.SELL, stop="95", limit=limit),
            role=IntentRole.PROTECTIVE,
            reason="stop",
            protective=protective,
        )
        assert await codes(rig, stop) == ()


async def test_a_stop_is_triggered_at_its_very_price(rig: Any) -> None:
    """From there on it is a working limit: held to the collar, not to its spec."""
    await rig.hold(STOCK, "10")
    stop = await rig.staged(
        side=OrderSide.SELL, stop="95", limit="94.5", role=IntentRole.PROTECTIVE
    )
    order = await place(rig, stop)
    rig.broker.quote(STOCK, bid="94.9", ask="95.1", last="95")
    deep = terms(side=OrderSide.SELL, stop="95", limit="92")  # inside the spec, past the collar
    found = await answer(
        rig, stop, action=ClearanceAction.MODIFY, order_id=order.order_id, terms=deep
    )
    assert isinstance(found, PretradeRefusal)
    assert "a triggered stop is repriced inside the collar" in found.reason


# ── no short ──


async def test_the_shadow_book_sells_no_more_than_it_still_has(rig: Any) -> None:
    async def simulated(side: OrderSide, quantity: str) -> Any:
        return await rig.intent(
            terms(side=side, quantity=quantity),
            role=IntentRole.ENTRY if side is OrderSide.BUY else IntentRole.EXIT,
            reason="entry" if side is OrderSide.BUY else "target",
            mode=ExecutionMode.SHADOW,
        )

    await rig.modes.stand_down(actor="test", reason="test")
    await rig.assign(STOCK)
    for side, quantity in ((OrderSide.BUY, "10"), (OrderSide.SELL, "6")):
        stored = await simulated(side, quantity)
        filled = Fill(
            execution_id=f"shadow-{stored.coid}",
            coid=stored.coid,
            conid=STOCK,
            side=side,
            quantity=D(quantity),
            price=D(100),
            commission=D(0),
            executed_at=rig.clock(),
            simulated=True,
        )
        await rig.store(repo.upsert_fills, [filled])
    for quantity, short in (("4", False), ("5", True)):
        stored = await simulated(OrderSide.SELL, quantity)
        found = await rig.gate.check(stored.intent, assume={}, simulated=True)
        assert (found is not None) is short


async def test_a_position_read_older_than_the_trades_ibkr_serves_proves_nothing(rig: Any) -> None:
    """The bot was off for a week and the owner bought meanwhile: IBKR no longer lists that
    trade, so the last reading before it must not stand against today's."""
    await rig.hold(STOCK, "8")
    days = rig.settings.execution.orders.trades_lookup_days
    old = rig.clock() - timedelta(days=days, hours=1)
    empty: Sequence[Position] = ()
    await rig.store(repo.record_positions, empty, observed_at=old)
    sold = Fill(
        execution_id="owners",
        coid=None,
        conid=STOCK,
        side=OrderSide.SELL,
        quantity=D(2),
        price=D(100),
        commission=D(0),
        executed_at=rig.clock() - timedelta(days=1),
    )
    await rig.store(repo.upsert_fills, [sold])
    assert await codes(rig, await rig.staged(side=OrderSide.SELL, quantity="8")) == ()


async def test_a_stop_about_to_be_cut_is_counted_as_cut_though_it_was_just_resized(
    rig: Any,
) -> None:
    """The exit's first check assumes the stop's new size, whatever its last modify left."""
    await rig.hold(STOCK, "10")
    stop = await rig.staged(
        side=OrderSide.SELL, quantity="10", stop="95", limit="94.5", role=IntentRole.PROTECTIVE
    )
    order = await place(rig, stop)
    raised = terms(side=OrderSide.SELL, quantity="10", stop="96", limit="95.5")
    clearance = await answer(
        rig, stop, action=ClearanceAction.MODIFY, order_id=order.order_id, terms=raised
    )
    assert isinstance(clearance, PretradeClearance), clearance
    await rig.boundary.modify(
        stop.intent.intent_id, order_id=order.order_id, terms=raised, clearance=clearance
    )
    sale = await rig.staged(side=OrderSide.SELL, quantity="4")
    assert await rig.gate.check(sale.intent, assume={order.order_id: D(6)}) is None
    assert await rig.gate.check(sale.intent, assume={order.order_id: D(7)}) is not None


# ── the cash in the order's currency ──


async def test_an_options_notional_counts_its_hundred_shares(rig: Any) -> None:
    rig.broker.whatif_answer = whatif_answer("501.00", "USD")
    found = await answer(rig, await rig.staged(OPTION, quantity="1", limit="5"))
    assert isinstance(found, PretradeClearance), found
    assert found.notional == D(500)


async def test_a_preview_that_says_the_order_costs_nothing_is_no_preview(rig: Any) -> None:
    rig.broker.whatif_answer = whatif_answer("1", "USD") | {"amount": {"total": "0 USD"}}
    assert Reason.WHATIF_REFUSED in await codes(rig, await rig.staged())


async def test_the_floor_is_the_base_currencys_at_the_ledgers_rate(rig: Any) -> None:
    """A cost of 1,001 dollars, and a floor in euros that is more in dollars."""
    floor = rig.settings.execution.pretrade.cash_floor / D("0.86")
    buy = await rig.staged()
    for spare, refused in ((D("0.01"), False), (D("-0.01"), True)):
        rig.broker.cash["USD"] = (D(1001) + floor + spare, D("0.86"))
        assert (Reason.INSUFFICIENT_CASH in await codes(rig, buy)) is refused


async def test_a_conversion_home_leaves_the_floor_and_what_the_buys_need(rig: Any) -> None:
    pair_quote(rig)
    await rig.book_owns("20000")
    floor = rig.settings.execution.pretrade.cash_floor / D("0.86")
    await place(rig, await rig.staged())  # 1,000 dollars committed
    home = await conversion(rig, "500", out=True)
    for spare, refused in ((D("0.01"), False), (D("-0.01"), True)):
        rig.broker.cash["USD"] = (D(1500) + floor + spare, D("0.86"))
        assert (Reason.INSUFFICIENT_CASH in await codes(rig, home)) is refused


@pytest.mark.parametrize(
    ("order", "counts"),
    [
        ({"side": "SELL", "conid": STOCK}, False),
        ({"side": "SELL", "conid": EURUSD, "sec_type": "CASH"}, True),
        ({"side": "BUY", "conid": STOCK, "coid": "another-programs"}, True),
    ],
)
async def test_what_the_bot_did_not_place_and_spends_cash_stops_a_buy(
    rig: Any, order: dict[str, Any], counts: bool
) -> None:
    sec_type = order.pop("sec_type", "STK")
    rig.broker.add_order(**order).sec_type = sec_type
    assert (Reason.CASH_UNACCOUNTED in await codes(rig, await rig.staged())) is counts


# ── what the open orders commit ──


async def test_an_order_commits_its_cash_long_after_its_clearance_ended(rig: Any) -> None:
    await place(rig, await rig.staged())
    rig.clock.advance(3600)
    rig.broker.quote(STOCK)
    await rig.reconciled()
    rig.broker.cash["USD"] = (D(1500), D("0.86"))
    found = await answer(rig, await rig.staged())
    assert isinstance(found, PretradeRefusal)
    assert "1000.00 committed" in found.reason


async def test_a_repriced_buy_commits_the_dearer_of_its_prices(rig: Any) -> None:
    first = await rig.staged()
    order = await place(rig, first)
    dearer = terms(limit="100.4")
    clearance = await answer(
        rig, first, action=ClearanceAction.MODIFY, order_id=order.order_id, terms=dearer
    )
    assert isinstance(clearance, PretradeClearance), clearance
    rig.broker.cash["USD"] = (D(1500), D("0.86"))
    found = await answer(rig, await rig.staged())
    assert isinstance(found, PretradeRefusal)
    assert "1004.00 committed" in found.reason


async def test_a_conversion_part_done_commits_the_rest_in_what_it_sells(rig: Any) -> None:
    """600 of 1,000 euros sold: 400 more may go, and the dollars of those 400 may come."""
    pair_quote(rig)
    order = await place(rig, await conversion(rig))
    rig.broker.fill(order.order_id, quantity="600", price="1.165")
    rig.broker.cash["EUR"] = (D(1000), None)
    buy = await rig.staged(EUR_ETF)
    rig.broker.whatif_answer = whatif_answer("1001.00", "EUR")
    found = await answer(rig, buy)
    assert isinstance(found, PretradeRefusal)
    assert "400.00 committed" in found.reason


# ── the currency cap ──


async def dollars(rig: Any, nav: str) -> tuple[str, ...]:
    """A conversion of 1,000 euros against a cap of four fifths of ``nav``."""
    rig.broker.nav = D(nav)
    return await codes(rig, await conversion(rig))


async def test_the_currency_cap_counts_the_positions_quoted_in_it(rig: Any) -> None:
    pair_quote(rig)
    rig.broker.cash = {"EUR": (D(5000), None), "USD": (D(0), D("0.86"))}
    rig.broker.marks = {US_ETF: D(100), EUR_ETF: D(100)}
    await rig.hold(US_ETF, "10")  # 1,000 dollars: some 858 euros, and 1,000 more come in
    await rig.hold(EUR_ETF, "10")  # euros are no exposure
    assert await dollars(rig, "2400") == ()
    assert await dollars(rig, "2200") == (Reason.CURRENCY_CAP,)


async def test_the_currency_cap_forgets_a_conversion_cleared_and_never_sent(rig: Any) -> None:
    pair_quote(rig)
    rig.broker.cash = {"EUR": (D(5000), None), "USD": (D(0), D("0.86"))}
    assert await dollars(rig, "2000") == ()
    assert await dollars(rig, "2000") == (Reason.CURRENCY_CAP,)  # the first may still be sent
    rig.clock.advance(61)
    pair_quote(rig)
    assert await dollars(rig, "2000") == ()


async def test_the_currency_cap_counts_what_a_conversion_has_left_to_bring(rig: Any) -> None:
    """600 of 1,000 euros are dollars already, held as cash: they count once."""
    pair_quote(rig)
    rig.broker.cash = {"EUR": (D(5000), None), "USD": (D(0), D("0.86"))}
    rig.broker.nav = D(20000)
    order = await place(rig, await conversion(rig))
    rig.broker.fill(order.order_id, quantity="600", price="1.165")
    assert rig.broker.cash["USD"][0] > 0
    assert await dollars(rig, "2520") == ()
    assert await dollars(rig, "2480") == (Reason.CURRENCY_CAP,)


# ── the book's own cash ──


async def book(rig: Any, amount: str) -> None:
    """A capped book of ``amount`` euros in the same account."""
    rig.ready(book=amount)
    rig.broker.whatif_for = lambda body: whatif_answer(
        str(D(str(body["price"])) * D(str(body["quantity"])) + 1),
        "EUR" if body["conid"] in (EUR_ETF, EURUSD) else "USD",
    )


async def european(rig: Any, quantity: str, **kwargs: Any) -> Any:
    return await rig.intent(terms(quantity=quantity, conid=EUR_ETF, limit="100"), **kwargs)


async def test_a_conversion_under_way_spends_none_of_the_books_cash(rig: Any) -> None:
    await book(rig, "1000")
    pair_quote(rig)
    await place(rig, await conversion(rig, "900"))
    assert await codes(rig, await european(rig, "9")) == ()


async def test_a_dearer_price_needs_the_books_cash_for_what_is_left(rig: Any) -> None:
    await book(rig, "1000")
    first = await european(rig, "9")
    order = await place(rig, first)
    rig.broker.fill(order.order_id, quantity="1")
    await rig.assign(EUR_ETF)
    await rig.book_owns("-200", "EUR")  # 699 left, and 8 shares to pay
    dearer = terms(quantity="9", conid=EUR_ETF, limit="100.1")
    assert await codes(
        rig, first, action=ClearanceAction.MODIFY, order_id=order.order_id, terms=dearer
    ) == (Reason.BOOK_CASH,)


@pytest.mark.parametrize(
    ("currency", "says"),
    [("USD", "516.00 committed"), (None, "cannot be valued"), ("JPY", "cannot be valued")],
)
async def test_a_buy_cleared_without_its_value_is_valued_now_or_refuses(
    rig: Any, currency: str | None, says: str
) -> None:
    await book(rig, "1000")
    other = await rig.staged(quantity="6")
    bare = await rig.clear(other.intent, record=False)
    await rig.store(
        repo.record_clearance,
        bare.model_copy(update={"currency": currency, "notional": D(600)}),
    )
    found = await answer(rig, await european(rig, "6"))
    assert isinstance(found, PretradeRefusal)
    assert Reason.BOOK_CASH in found.codes
    assert says in found.reason


async def test_the_shadow_books_waiting_buys_are_valued_in_euros_or_refuse(rig: Any) -> None:
    await book(rig, "1000")
    await rig.modes.stand_down(actor="test", reason="test")
    shadow: dict[str, Any] = {"mode": ExecutionMode.SHADOW}
    await rig.intent(terms(quantity="10"), state=IntentState.SUBMITTED, **shadow)  # 860 euros

    async def check(quantity: str) -> PretradeRefusal | None:
        stored = await european(rig, quantity, **shadow)
        found: PretradeRefusal | None = await rig.gate.check(
            stored.intent, assume={}, simulated=True
        )
        return found

    assert await check("1") is None
    assert await check("2") is not None
    rig.broker.cash["USD"] = (D(20000), None)  # and no rate: nothing says what the first takes
    refused = await check("1")
    assert refused is not None
    assert "cannot be valued" in refused.reason
