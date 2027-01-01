"""The currency manager on the fake broker: buys funded in their currency by one limit-capped
conversion per currency, raised to the minimum where there is room, waiting on its fill; a
conversion that fails leaves the trades unplaced; foreign cash beyond the buffer brought home.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Awaitable, Callable
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from fake_broker import EURUSD
from order_rig import EUR_ETF, OPTION, STOCK, US_ETF, whatif_answer, whole_account
from order_rig import terms as order_terms

from obliskiq.config import ObliskConfig
from obliskiq.domain.orders import (
    CashBalance,
    ExecutionMode,
    Fill,
    IntentRole,
    IntentState,
    OrderSide,
)
from obliskiq.execution.boundary import OrderAlertKind
from obliskiq.execution.currency import CurrencyManager, _Idle
from obliskiq.execution.fx import ConversionLeg
from obliskiq.execution.pretrade import PretradeClearance, PretradeRefusal, Reason
from obliskiq.store import orders as repo

type Sleep = Callable[[float], Awaitable[None]]


def filling(rig: Any, rate: str = "1.1645") -> Sleep:
    """A wait during which the broker fills every working conversion at ``rate``."""

    async def sleep(seconds: float) -> None:
        rig.clock.advance(seconds)
        for order in rig.broker.live():
            if order.sec_type == "CASH":
                rig.broker.fill(order.order_id, price=rate)

    return sleep


def idle(rig: Any) -> Sleep:
    async def sleep(seconds: float) -> None:
        rig.clock.advance(seconds)

    return sleep


def manager(rig: Any, *, sleep: Sleep | None = None, settings: ObliskConfig | None = None) -> Any:
    """The currency manager over ``rig`` and its gate, managing the whole account unless
    ``settings`` say."""
    chosen = settings if settings is not None else whole_account(rig.settings)
    return CurrencyManager(
        chosen,
        gate=rig.make_gate(settings=chosen),
        boundary=rig.boundary,
        book=rig.book,
        worker=rig.worker,
        reader=rig.reader,
        directory=rig.directory,
        rules=rig.ibkr.contracts,
        modes=rig.modes,
        alert=rig.alerts.append,
        now=rig.clock,
        sleep=sleep if sleep is not None else filling(rig),
    )


@pytest.fixture
def rig(order_rig: Any) -> Any:
    """Ten thousand euros and a hundred dollars; EUR.USD at 1.165."""
    order_rig.ready()
    order_rig.broker.cash = {"EUR": (Decimal(10000), None), "USD": (Decimal(100), Decimal("0.86"))}
    order_rig.broker.quote(EURUSD, bid="1.1649", ask="1.1651", last="1.165", sigma="8%")
    return order_rig


async def seen(rig: Any, *, days: float) -> None:
    """The account's cash read now, as reconciliation records it, and ``days`` going by."""
    now = rig.clock()
    balances = [
        CashBalance(currency=currency, cash=cash, settled_cash=None, observed_at=now)
        for currency, (cash, _) in rig.broker.cash.items()
    ]
    await rig.store(repo.record_cash, balances, observed_at=now)
    await later(rig, days=days)


async def later(rig: Any, *, days: float) -> None:
    """``days`` go by, with a green reconciliation at their end."""
    rig.clock.advance(days * 86400)
    await rig.reconciled()


def conversions(rig: Any) -> list[dict[str, Any]]:
    return rig.broker.conversions()  # type: ignore[no-any-return]


async def test_two_buys_in_dollars_are_funded_by_one_conversion(rig: Any) -> None:
    first = await rig.staged(quantity="10")  # 1,000 dollars at the limit
    second = await rig.staged(quantity="10")
    report = await manager(rig).fund([first.intent, second.intent])
    assert report.ready == {first.intent.intent_id, second.intent.intent_id}
    assert report.waiting == {}
    (body,) = conversions(rig)
    # 2,000 dollars and a buffer of 100 euros (116.28 dollars) less the 100 held: 2,016.28 dollars,
    # bought with euros at no less than 1.16265 (0.2 % under 1.165, down to the half pip).
    assert (body["conid"], body["side"], body["orderType"]) == (EURUSD, "SELL", "LMT")
    assert body["price"] == pytest.approx(1.16265)
    assert body["quantity"] == 1735
    assert not {"isCcyConv", "fxQty", "cashQty"} & body.keys()  # an ordinary order (D237)
    (outcome,) = report.conversions
    assert outcome.status == "filled"
    usd, _ = rig.broker.cash["USD"]
    assert usd > Decimal(2000) + Decimal(100) / Decimal("0.86")  # both buys and the buffer
    stored = await rig.book.get(outcome.intent_id)
    assert stored.intent.role is IntentRole.CONVERSION
    assert stored.intent.state is IntentState.FILLED
    fills = await rig.store(repo.fills_for_intent, outcome.intent_id)
    assert [fill.quantity for fill in fills] == [Decimal(1735)]  # recorded for the cash check
    # The trades it funded now clear.
    rig.broker.whatif_answer = whatif_answer("1001.00", "USD")
    assert isinstance(await rig.gate.clear(first.intent), PretradeClearance)


async def test_a_conversion_the_bot_makes_is_checked_as_its_own_and_not_as_an_owners_test(
    rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A test of the owner's by hand skips the book's own limits; the bot's money never does."""
    asked: list[bool] = []
    clear = type(rig.gate).clear

    async def noted(gate: Any, intent: Any, **kw: Any) -> Any:
        asked.append(kw.get("owner_test", False))
        return await clear(gate, intent, **kw)

    monkeypatch.setattr(type(rig.gate), "clear", noted)
    managed = manager(rig)
    await managed.fund([(await rig.staged(quantity="10")).intent])
    assert asked == [False]
    by_hand = {"mode": ExecutionMode.PAPER, "reason": "test", "owner_test": True}
    await managed.convert("EUR", "USD", Decimal(100), **by_hand)
    assert asked == [False, True]


async def test_a_small_shortfall_is_raised_to_the_minimum_conversion(rig: Any) -> None:
    buy = await rig.staged(quantity="2")  # 200 dollars
    report = await manager(rig).fund([buy.intent])
    assert report.ready == {buy.intent.intent_id}
    (body,) = conversions(rig)
    assert body["quantity"] == 1000  # the minimum conversion, 1,000 euros


async def test_a_capped_book_converts_its_shortfall_alone(rig: Any) -> None:
    """DECISIONS D104: the account's cash beyond the cap is not the book's to convert."""
    buy = await rig.staged(quantity="2")  # 200 dollars
    report = await manager(rig, settings=rig.settings).fund([buy.intent])  # capital.mode: cap
    assert report.ready == {buy.intent.intent_id}
    (body,) = conversions(rig)
    # The shortfall at the limit, not the 1,000-euro minimum: 200 dollars and the buffer's 116.28.
    # The account's 100 dollars are not the book's (D220).
    assert body["quantity"] == 273


async def test_the_minimum_gives_way_to_the_cash_the_base_currency_has(rig: Any) -> None:
    rig.broker.cash["EUR"] = (Decimal(600), None)
    buy = await rig.staged(quantity="2")
    report = await manager(rig).fund([buy.intent])
    assert report.ready == {buy.intent.intent_id}
    (body,) = conversions(rig)
    assert body["quantity"] == 575  # what the euros allow above the floor of 25


async def test_a_currency_already_funded_converts_nothing(rig: Any) -> None:
    rig.broker.cash["USD"] = (Decimal(20000), Decimal("0.86"))
    buy = await rig.staged()
    euro = await rig.staged(EUR_ETF)  # base-currency buys need no funding
    report = await manager(rig).fund([buy.intent, euro.intent])
    assert report.ready == {buy.intent.intent_id, euro.intent.intent_id}
    assert conversions(rig) == []


async def test_a_conversion_that_fails_leaves_the_trade_unplaced_and_alerts(rig: Any) -> None:
    buy = await rig.staged()
    rig.broker.reject_next = "Order rejected: no currency permission"
    report = await manager(rig).fund([buy.intent])
    assert report.ready == set()
    assert "failed" in report.waiting[buy.intent.intent_id]
    (alert,) = rig.alerts
    assert alert.kind is OrderAlertKind.CONVERSION_FAILED
    assert "no currency permission" in alert.detail
    assert rig.broker.securities() == []
    # Refused by the gate (the kill switch is on): no conversion is sent at all.
    await rig.kill.turn_on(actor="owner", reason="drill")
    report = await manager(rig).fund([buy.intent])
    assert "failed" in report.waiting[buy.intent.intent_id]
    assert "kill_switch_on" in rig.alerts[-1].detail
    rejected = await rig.store(repo.intents_in_states, [IntentState.REJECTED])
    assert {s.intent.role for s in rejected} == {IntentRole.CONVERSION}


async def test_a_conversion_cancelled_at_the_broker_leaves_the_trade_waiting(rig: Any) -> None:
    buy = await rig.staged()

    async def cancelled(seconds: float) -> None:
        rig.clock.advance(seconds)
        for order in rig.broker.live():
            order.status = "Cancelled"

    report = await manager(rig, sleep=cancelled).fund([buy.intent])
    assert "failed" in report.waiting[buy.intent.intent_id]
    assert "ended Cancelled" in rig.alerts[-1].detail


async def test_a_conversion_not_filled_in_time_keeps_the_trades_waiting_on_it(rig: Any) -> None:
    buy = await rig.staged()
    slow = manager(rig, sleep=idle(rig))
    report = await slow.fund([buy.intent])
    assert report.waiting[buy.intent.intent_id] == "the conversion into USD is working"
    again = await slow.fund([buy.intent])
    assert again.waiting[buy.intent.intent_id] == "a conversion into USD is still working"
    assert len(conversions(rig)) == 1  # never a second conversion beside a working one


async def test_a_buy_that_would_leave_dollars_negative_is_refused(rig: Any) -> None:
    buy = await rig.staged()  # 1,001 dollars against the 100 held
    answer = await rig.gate.clear(buy.intent)
    assert isinstance(answer, PretradeRefusal)
    assert Reason.MARGIN_USE.value in answer.codes
    assert Reason.INSUFFICIENT_CASH.value in answer.codes


async def test_a_conversion_the_euros_cannot_cover_is_refused_and_the_trade_waits(
    rig: Any,
) -> None:
    rig.broker.cash["EUR"] = (Decimal(500), None)
    buy = await rig.staged(quantity="50")  # 5,000 dollars
    report = await manager(rig).fund([buy.intent])
    assert "failed" in report.waiting[buy.intent.intent_id]
    assert "margin_use" in rig.alerts[-1].detail


async def test_shadow_mode_converts_nothing(rig: Any) -> None:
    buy = await rig.intent(mode=ExecutionMode.SHADOW)
    report = await manager(rig).fund([buy.intent])
    assert "shadow" in report.waiting[buy.intent.intent_id]
    assert conversions(rig) == []


async def test_without_a_pair_a_quote_or_the_cash_nothing_is_converted(rig: Any) -> None:
    buy = await rig.staged()
    currency = rig.settings.execution.currency
    execution = rig.settings.execution.model_copy(
        update={"currency": currency.model_copy(update={"pairs": []})}
    )
    no_pairs = rig.settings.model_copy(update={"execution": execution})
    report = await manager(rig, settings=no_pairs).fund([buy.intent])
    assert "no currency pair" in report.waiting[buy.intent.intent_id]
    del rig.broker.quotes[EURUSD]
    report = await manager(rig).fund([buy.intent])
    assert "no quote" in report.waiting[buy.intent.intent_id]
    rig.broker.unavailable.add("ledger")
    report = await manager(rig).fund([buy.intent])
    assert "cannot be read" in report.waiting[buy.intent.intent_id]
    assert conversions(rig) == []


async def test_dollars_beyond_the_buffer_are_brought_home(rig: Any) -> None:
    rig.broker.cash["USD"] = (Decimal(5000), Decimal("0.86"))
    await seen(rig, days=3)
    (outcome,) = await manager(rig).repatriate()
    assert outcome.status == "working"
    (body,) = conversions(rig)
    # 5,000 dollars less the 116.28 the buffer keeps, bought into euros at no more than 1.16735.
    assert body["quantity"] == 4182  # the euros 4,883 dollars buy at the limit, rounded down
    assert body["side"] == "BUY"
    assert body["price"] == pytest.approx(1.16735)


async def test_dollars_wait_until_waiting_has_cost_what_converting_costs(rig: Any) -> None:
    """1,000 dollars are 760 euros beyond the buffer: at 6.5 % a year they miss 0.135 euros a day,
    and the conversion's 2 dollars are 1.72 euros, so they come home on the thirteenth day."""
    rig.broker.cash["USD"] = (Decimal(1000), Decimal("0.86"))
    await seen(rig, days=12)
    assert await manager(rig).repatriate() == []
    await later(rig, days=1)
    (outcome,) = await manager(rig).repatriate()
    assert outcome.status == "working"


async def test_a_large_sum_waits_less_and_the_buffer_never_comes_home(rig: Any) -> None:
    rig.broker.cash["USD"] = (Decimal(50000), Decimal("0.86"))
    await seen(rig, days=0.3)
    assert len(await manager(rig).repatriate()) == 1
    rig.broker.cash["USD"] = (Decimal(116), Decimal("0.86"))  # 99.76 euros
    await later(rig, days=400)
    assert len(conversions(rig)) == 1
    assert await manager(rig).repatriate() == []


async def test_dollars_come_home_at_once_for_a_buy_the_euros_cannot_pay(rig: Any) -> None:
    """The dollars are 4,200 euros beyond their buffer and have lain still for no time at all."""
    rig.broker.cash = {
        "EUR": (Decimal(500), None),
        "USD": (Decimal(5000), Decimal("0.86")),
    }
    await seen(rig, days=0)
    await rig.staged(EUR_ETF, quantity="40")  # 4,000 euros at the limit
    (outcome,) = await manager(rig).repatriate()
    assert outcome.status == "working"


async def test_the_euros_an_open_order_takes_pay_for_no_other_buy(rig: Any) -> None:
    rig.broker.cash = {
        "EUR": (Decimal(5000), None),
        "USD": (Decimal(5000), Decimal("0.86")),
    }
    await seen(rig, days=0)
    await rig.staged(EUR_ETF, quantity="30", state=IntentState.SUBMITTED)  # 3,000 euros
    assert await manager(rig).repatriate() == []
    await rig.staged(EUR_ETF, quantity="30")
    assert len(await manager(rig).repatriate()) == 1


@pytest.mark.parametrize(
    ("euros", "quantity"),
    [("5000", "40"), ("500", "60")],  # the euros pay for it; the dollars would not complete it
)
async def test_dollars_stay_for_a_buy_they_would_not_settle(
    rig: Any, euros: str, quantity: str
) -> None:
    rig.broker.cash = {
        "EUR": (Decimal(euros), None),
        "USD": (Decimal(5000), Decimal("0.86")),
    }
    await seen(rig, days=0)
    await rig.staged(EUR_ETF, quantity=quantity)
    assert await manager(rig).repatriate() == []
    assert conversions(rig) == []


async def test_dollars_come_home_for_a_buy_in_a_third_currency(rig: Any) -> None:
    """A buy in yen is paid in euros first, so it is the euros that must be enough."""
    share = rig.directory.describe(STOCK).model_copy(
        update={"conid": 77, "symbol": "7203", "listing_exchange": "TSEJ", "currency": "JPY"}
    )
    rig.directory.add(share)
    rig.broker.cash = {
        "EUR": (Decimal(500), None),
        "USD": (Decimal(5000), Decimal("0.86")),
    }
    await seen(rig, days=0)
    await rig.staged(77, quantity="100", limit="3000")  # 300,000 yen, some 1,730 euros
    assert await manager(rig).repatriate() == []  # what a yen is worth is not known
    yen = next(p.conid for p in rig.settings.execution.currency.pairs if p.quote == "JPY")
    rig.broker.quote(yen, bid="173.42", ask="173.44", last="173.43", sigma="8%")
    (outcome,) = await manager(rig).repatriate()
    assert outcome.status == "working"
    (body,) = conversions(rig)
    assert (body["conid"], body["side"]) == (EURUSD, "BUY")


async def test_yen_come_home_priced_by_a_dollar_the_account_does_not_hold(rig: Any) -> None:
    """A conversion's commission is in dollars: their rate is then the pair's own quote."""
    yen = next(p.conid for p in rig.settings.execution.currency.pairs if p.quote == "JPY")
    rig.broker.quote(yen, bid="173.42", ask="173.44", last="173.43", sigma="8%")
    rig.broker.cash = {
        "EUR": (Decimal(10000), None),
        "JPY": (Decimal(870000), Decimal("0.00576")),
    }
    await seen(rig, days=1)  # some 4,900 euros
    assert await manager(rig).repatriate() == []
    await later(rig, days=2)
    (outcome,) = await manager(rig).repatriate()
    assert outcome.status == "working"
    (order,) = rig.broker.live()
    assert (order.conid, order.side) == (yen, "BUY")


async def test_only_the_money_a_buy_lacks_comes_home_and_never_crumbs(rig: Any) -> None:
    """The dollars settle it alone: the yen stay, and so would half a euro of any currency."""
    yen = next(p.conid for p in rig.settings.execution.currency.pairs if p.quote == "JPY")
    rig.broker.quote(yen, bid="173.42", ask="173.44", last="173.43", sigma="8%")
    rig.broker.cash = {
        "EUR": (Decimal(500), None),
        "JPY": (Decimal(100000), Decimal("0.00576")),
        "USD": (Decimal(5000), Decimal("0.86")),
    }
    await seen(rig, days=0)
    await rig.staged(EUR_ETF, quantity="40")
    assert [o.amount for o in await manager(rig).repatriate()] == [Decimal(4883)]
    for order in rig.broker.live():
        rig.broker.fill(order.order_id, price="1.165")
    await rig.reconciled()
    # 100 euros of buffer and half a euro more: less than its commission, whatever a buy lacks.
    rig.broker.cash = {
        "EUR": (Decimal("3999.9"), None),
        "JPY": (Decimal(17448), Decimal("0.00576")),
    }
    assert await manager(rig).repatriate() == []


async def test_a_sale_or_an_unknown_contract_asks_no_euros(rig: Any) -> None:
    rig.broker.cash = {
        "EUR": (Decimal(500), None),
        "USD": (Decimal(5000), Decimal("0.86")),
    }
    await seen(rig, days=0)
    await rig.staged(EUR_ETF, quantity="40", side=OrderSide.SELL, limit="99.9")
    unknown = await rig.staged(EUR_ETF, quantity="40")
    del rig.directory.instruments[unknown.intent.conid]
    assert await manager(rig).repatriate() == []


async def test_a_trade_in_the_currency_starts_the_wait_again(rig: Any) -> None:
    """A sale's dollars are likely to pay for the next buy: the days before it count for nothing."""
    rig.broker.cash["USD"] = (Decimal(5000), Decimal("0.86"))
    await seen(rig, days=30)
    sold = await rig.staged(side=OrderSide.SELL, limit="99.9", state=IntentState.SUBMITTED)
    trade = Fill(
        execution_id="sale",
        coid=sold.coid,
        conid=STOCK,
        side=OrderSide.SELL,
        quantity=Decimal(1),
        price=Decimal(100),
        commission=Decimal(1),
        executed_at=rig.clock(),
    )
    await rig.store(repo.upsert_fills, [trade])
    await rig.book.advance(sold.intent.intent_id, IntentState.FILLED, "test")
    assert await manager(rig).repatriate() == []
    await later(rig, days=3)
    assert len(await manager(rig).repatriate()) == 1


async def test_nothing_comes_home_without_a_date_a_price_or_while_a_buy_needs_it(rig: Any) -> None:
    rig.broker.cash["USD"] = (Decimal(5000), Decimal("0.86"))
    assert await manager(rig).repatriate() == []  # nothing says since when they lie still
    await seen(rig, days=30)
    unpriced = whole_account(rig.settings)
    costs = unpriced.costs.model_copy(update={"commissions": []})
    unpriced = unpriced.model_copy(update={"costs": costs})
    assert await manager(rig, settings=unpriced).repatriate() == []
    await rig.staged(quantity="1", ttl=timedelta(days=60))  # a dollar buy still pending
    assert await manager(rig).repatriate() == []
    assert conversions(rig) == []


async def test_a_capped_book_leaves_the_accounts_dollars_alone(rig: Any) -> None:
    """DECISIONS D220: 20,000 idle dollars were sold and booked to a small book."""
    rig.broker.cash["USD"] = (Decimal(20000), Decimal("0.86"))
    await seen(rig, days=30)
    funds = manager(rig, settings=rig.settings)  # capital.mode: cap
    assert await funds.repatriate() == []
    await rig.book_owns("2000")
    assert await funds.repatriate() == []  # the book's own have only just come
    await later(rig, days=8)
    (outcome,) = await funds.repatriate()
    assert outcome.status == "working"
    (body,) = conversions(rig)
    # Its 2,000 dollars less the 116.28 it keeps, at the limit of 1.16735.
    assert (body["side"], body["quantity"]) == ("BUY", 1613)
    assert rig.alerts == []


async def test_a_capped_book_pays_for_its_dollars_though_the_account_has_idle_ones(
    rig: Any,
) -> None:
    rig.broker.cash["USD"] = (Decimal(20000), Decimal("0.86"))
    buy = await rig.staged(quantity="2")  # 200 dollars
    funds = manager(rig, settings=rig.settings)
    assert (await funds.fund([buy.intent])).ready == {buy.intent.intent_id}
    (body,) = conversions(rig)
    assert (body["side"], body["quantity"]) == ("SELL", 273)  # the 200 and the buffer's 116.28
    # What it bought is now the book's: the same buy asks for no second conversion.
    assert (await funds.fund([buy.intent])).conversions == []


async def test_a_debt_in_dollars_is_no_cash_and_is_not_paid_by_the_next_buy(rig: Any) -> None:
    rig.broker.cash["USD"] = (Decimal(20000), Decimal("0.86"))
    await rig.book_owns("-500")
    buy = await rig.staged(quantity="2")
    await manager(rig, settings=rig.settings).fund([buy.intent])
    (body,) = conversions(rig)
    assert body["quantity"] == 273


async def test_a_books_cash_that_cannot_be_known_converts_nothing(rig: Any) -> None:
    rig.broker.cash["USD"] = (Decimal(20000), Decimal("0.86"))
    await rig.book_owns("5000")
    held = await rig.staged(state=IntentState.SUBMITTED)
    await rig.store(
        repo.upsert_fills,
        [
            Fill(
                execution_id="x",
                coid=held.coid,
                conid=STOCK,
                side=OrderSide.BUY,
                quantity=Decimal(1),
                price=Decimal(100),
                commission=None,
                executed_at=rig.clock(),
            )
        ],
    )
    await rig.book.advance(held.intent.intent_id, IntentState.FILLED, "test")
    buy = await rig.staged(US_ETF)
    del rig.directory.instruments[STOCK]
    funds = manager(rig, settings=rig.settings)
    report = await funds.fund([buy.intent])
    assert "the book's cash is unknown" in report.waiting[buy.intent.intent_id]
    await rig.book.advance(buy.intent.intent_id, IntentState.CANCELLED, "test")
    assert await funds.repatriate() == []
    assert conversions(rig) == []


async def test_repatriation_reads_fail_quietly(rig: Any) -> None:
    rig.broker.cash["USD"] = (Decimal(5000), Decimal("0.86"))
    await seen(rig, days=3)
    del rig.broker.quotes[EURUSD]
    assert await manager(rig).repatriate() == []
    rig.broker.unavailable.add("ledger")
    assert await manager(rig).repatriate() == []
    assert conversions(rig) == []


async def test_repatriation_waits_in_shadow(rig: Any) -> None:
    rig.broker.cash["USD"] = (Decimal(5000), Decimal("0.86"))
    await seen(rig, days=3)
    await rig.modes.downgrade(ExecutionMode.SHADOW, actor="test", reason="test")
    assert await manager(rig).repatriate() == []


async def test_a_sell_or_a_conversion_needs_no_funding(rig: Any) -> None:
    await rig.hold(STOCK, "10")
    sell = await rig.staged(side=OrderSide.SELL, limit="99.9")
    report = await manager(rig).fund([sell.intent])
    assert report.ready == {sell.intent.intent_id}


# ── failure branches ──


def test_a_legs_amounts_follow_its_side(shipped_settings: ObliskConfig) -> None:
    from datetime import UTC, datetime

    from obliskiq.domain.orders import Fill
    from obliskiq.execution.fx import ConversionLeg, conversion_leg, leg_for

    pair, *_ = shipped_settings.execution.currency.pairs
    home = leg_for(pair, source="USD", target="EUR")
    away = leg_for(pair, source="EUR", target="USD")
    assert (home, away) == (ConversionLeg(pair, OrderSide.BUY), ConversionLeg(pair, OrderSide.SELL))
    assert leg_for(pair, source="EUR", target="GBP") is None
    rate = Decimal("1.25")
    assert (home.received(Decimal(125), rate), home.needed(Decimal(100), rate)) == (100, 125)
    assert (away.received(Decimal(100), rate), away.needed(Decimal(125), rate)) == (125, 100)
    fill = Fill(
        execution_id="e1",
        coid=None,
        conid=pair.conid,
        side=OrderSide.BUY,
        quantity=Decimal(100),
        price=rate,
        commission=None,
        executed_at=datetime(2026, 10, 20, tzinfo=UTC),
    )
    assert (home.spent([fill]), away.spent([fill])) == (125, 100)
    from order_rig import terms

    assert conversion_leg([pair], terms(conid=999, cash="10", conversion=True)) is None


async def test_without_a_ledger_rate_the_pairs_quote_values_the_currency(rig: Any) -> None:
    rig.broker.cash["USD"] = (Decimal(100), None)
    buy = await rig.staged()
    report = await manager(rig).fund([buy.intent])
    assert report.ready == {buy.intent.intent_id}
    assert len(conversions(rig)) == 1
    del rig.broker.quotes[EURUSD]
    report = await manager(rig).fund([buy.intent])
    assert report.waiting[buy.intent.intent_id] == "no rate for USD: no quote for EUR.USD"
    rig.broker.unavailable.add("snapshot")
    report = await manager(rig).fund([buy.intent])
    assert report.waiting[buy.intent.intent_id] == "no rate for USD: no quote for EUR.USD"


async def test_a_buy_sized_in_cash_is_funded_by_its_cash(rig: Any) -> None:
    from order_rig import terms

    buy = await rig.intent(terms(cash="3000"))
    report = await manager(rig).fund([buy.intent])
    assert report.ready == {buy.intent.intent_id}
    (body,) = conversions(rig)
    assert body["quantity"] == 2595  # (3,000 + 116.28 buffer - 100 held) / 1.16265


async def test_the_open_orders_and_conversions_of_a_currency_are_counted_once(rig: Any) -> None:
    from order_rig import terms

    rig.broker.cash["USD"] = (Decimal(5000), Decimal("0.86"))
    await seen(rig, days=3)
    (home,) = await manager(rig).repatriate()  # 4,883 dollars on their way home, not filled
    assert home.status == "working"
    await rig.intent(
        terms(conid=999, cash="10", conversion=True),  # a pair no longer configured
        role=IntentRole.CONVERSION,
        reason="old",
        state=IntentState.SUBMITTED,
    )
    await rig.staged(EUR_ETF, state=IntentState.SUBMITTED)  # a euro buy: another currency
    await rig.staged(quantity="5", state=IntentState.SUBMITTED)  # 500 dollars committed
    await rig.intent(terms(cash="1000"), state=IntentState.SUBMITTED)  # and 1,000 more
    buy = await rig.staged(quantity="2", state=IntentState.SUBMITTED)  # already sent: its own
    report = await manager(rig).fund([buy.intent])
    assert report.ready == {buy.intent.intent_id}
    (body,) = [b for b in conversions(rig) if b["side"] == "SELL"]
    # (200 + 116.28 buffer - (5,000 held - 4,883 - 500 - 1,000 committed)) / 1.16265
    assert body["quantity"] == 1462


async def test_open_orders_commit_only_what_they_have_not_filled(rig: Any) -> None:
    """Sign flips in this arithmetic survived the suite: an order partly filled must free the
    cash it has spent, never commit it twice."""
    from order_rig import STOCK, terms

    from obliskiq.domain.orders import Fill, OrderSide
    from obliskiq.store import orders as repo

    def fill(stored: Any, n: int, quantity: str, price: str, conid: int = STOCK) -> Fill:
        return Fill(
            execution_id=f"x{n}",
            coid=stored.coid,
            conid=conid,
            side=stored.intent.side,
            quantity=Decimal(quantity),
            price=Decimal(price),
            commission=None,
            executed_at=rig.clock(),
        )

    sized = await rig.staged(quantity="5", state=IntentState.SUBMITTED)  # 500 dollars at 100
    in_cash = await rig.intent(terms(cash="1000"), state=IntentState.SUBMITTED)
    home = await rig.intent(
        terms(conid=EURUSD, side=OrderSide.BUY, cash="233", limit="1.165", conversion=True),
        role=IntentRole.CONVERSION,
        reason="repatriation",
        state=IntentState.SUBMITTED,
    )  # buying EUR.USD sells dollars: 233 of them, for euros at 1.165
    funds = manager(rig)
    assert await funds._open("USD", set()) == (Decimal(1733), Decimal(0))
    assert await funds._open("EUR", set()) == (Decimal(0), Decimal(200))
    await rig.store(
        repo.upsert_fills,
        [
            fill(sized, 1, "2", "100"),  # 2 of 5 filled: three fifths of 500 are left
            fill(in_cash, 2, "4", "100"),  # 400 of the 1,000 spent
            fill(home, 3, "100", "1.165", conid=EURUSD),  # 100 euros bought for 116.5 dollars
        ],
    )
    assert await funds._open("USD", set()) == (Decimal(300) + Decimal(600) + Decimal("116.5"), 0)
    committed, incoming = await funds._open("EUR", set())
    assert (committed, incoming) == (Decimal(0), Decimal("116.5") / Decimal("1.165"))
    assert await funds._open("USD", {sized.intent.intent_id}) == (Decimal("716.5"), 0)


async def test_the_minimum_conversion_leaves_room_for_open_buys_and_the_currency_cap(
    rig: Any,
) -> None:
    """The room for a conversion: the base cash less what working conversions out of it commit
    and the floor, and never past the single-foreign-currency cap with the cash already held in
    the currency."""
    funds = manager(rig)
    cash = await rig.reader.cash()
    rate = Decimal("0.86")
    assert await funds._room("USD", cash, rate) == Decimal(1000)  # the minimum conversion
    from order_rig import terms

    await rig.intent(
        terms(conid=EURUSD, side=OrderSide.SELL, cash="9500", limit="1.165", conversion=True),
        role=IntentRole.CONVERSION,
        reason="funds buys",
        state=IntentState.SUBMITTED,
    )  # a conversion already working out of euros commits 9,500 of them
    assert await funds._room("USD", cash, rate) == Decimal(475)  # 10,000 - 9,500 - 25
    capped = rig.settings.model_copy(
        update={
            "positions": rig.settings.positions.model_copy(
                update={"max_single_foreign_currency_pct": Decimal("0.001")}
            )
        }
    )
    # A cap of 100 euros on a NAV of 100,000, with 100 dollars (86 euros) already held.
    assert await manager(rig, settings=whole_account(capped))._room("USD", cash, rate) == 14


async def test_a_conversion_needs_the_rules_and_a_nav_to_reach_the_minimum(rig: Any) -> None:
    buy = await rig.staged(quantity="2")
    rig.broker.unavailable.add("rules")
    report = await manager(rig).fund([buy.intent])
    assert report.waiting[buy.intent.intent_id].startswith("no limit for EUR.USD")
    rig.broker.unavailable.clear()
    rig.broker.nav = None
    report = await manager(rig).fund([buy.intent])
    assert report.conversions[0].amount == 187  # no room is known: the shortfall alone


async def test_a_pending_conversion_or_missing_rules_or_mode_stop_repatriation(
    rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from order_rig import terms

    rig.broker.cash["USD"] = (Decimal(5000), Decimal("0.86"))
    await seen(rig, days=3)
    pending = await rig.intent(
        terms(side=OrderSide.SELL, cash="1000", limit="1.162", conversion=True, conid=EURUSD),
        role=IntentRole.CONVERSION,
        reason="funding",
    )
    assert await manager(rig).repatriate() == []
    await rig.book.advance(pending.intent.intent_id, IntentState.CANCELLED, "test")
    rig.broker.unavailable.add("rules")
    assert await manager(rig).repatriate() == []
    rig.broker.unavailable.clear()

    async def unreadable() -> Any:
        raise RuntimeError("the store is gone")

    monkeypatch.setattr(rig.modes, "current", unreadable)
    assert await manager(rig).repatriate() == []
    assert conversions(rig) == []


async def test_a_direct_conversion_needs_a_pair_a_quote_and_rules(rig: Any) -> None:
    currencies = manager(rig)
    terms = await currencies.conversion_terms("EUR", "USD", Decimal(10))
    assert not isinstance(terms, str)
    assert (terms.side, terms.cash_quantity, terms.conversion) == (OrderSide.SELL, 10, True)
    assert await currencies.conversion_terms("USD", "GBP", Decimal(10)) == (
        "no currency pair converts USD into GBP"
    )
    outcome = await currencies.convert(
        "USD", "GBP", Decimal(10), mode=ExecutionMode.PAPER, reason="test"
    )
    assert outcome.status == "failed"
    assert rig.alerts[-1].kind is OrderAlertKind.CONVERSION_FAILED
    rig.broker.unavailable.add("rules")
    assert await currencies.conversion_terms("EUR", "USD", Decimal(10)) == (
        "the rules of EUR.USD give no tick"
    )
    del rig.broker.quotes[EURUSD]
    assert await currencies.conversion_terms("EUR", "USD", Decimal(10)) == "no quote for EUR.USD"


async def test_a_conversion_whose_status_cannot_be_read_stays_working(rig: Any) -> None:
    rig.broker.status_unavailable = True
    outcome = await manager(rig, sleep=idle(rig)).convert(
        "EUR", "USD", Decimal(1000), mode=ExecutionMode.PAPER, reason="test"
    )
    assert outcome.status == "working"


async def test_a_filled_conversion_whose_trades_cannot_be_read_is_filled(rig: Any) -> None:
    async def fills_then_trades_fail(seconds: float) -> None:
        await filling(rig)(seconds)
        rig.broker.unavailable.add("trades")

    outcome = await manager(rig, sleep=fills_then_trades_fail).convert(
        "EUR", "USD", Decimal(1000), mode=ExecutionMode.PAPER, reason="test"
    )
    assert outcome.status == "filled"  # the order's status says so; the trades come later


async def test_a_conversion_the_boundary_refuses_fails(
    rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from obliskiq.errors import ObliskError

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise ObliskError("the boundary refused")

    monkeypatch.setattr(rig.boundary, "place", broken)
    outcome = await manager(rig).convert(
        "EUR", "USD", Decimal(1000), mode=ExecutionMode.PAPER, reason="test"
    )
    assert (outcome.status, outcome.detail) == ("failed", "not placed: the boundary refused")


# ── edges a small change could move unseen (docs/AUDIT.md, Session 20a) ──


async def test_an_options_buy_is_funded_by_its_whole_premium(rig: Any) -> None:
    """Twenty calls at five dollars are ten thousand dollars: a contract is a hundred shares."""
    stored = await rig.staged(OPTION, quantity="20", limit="5")
    report = await manager(rig).fund([stored.intent])
    (outcome,) = report.conversions
    assert outcome.amount is not None
    assert Decimal(8600) < outcome.amount < Decimal(8650)  # less the 100 held, with the buffer


async def test_what_the_euros_lack_counts_every_order_and_the_way_through_them(rig: Any) -> None:
    """A buy of 300,000 yen with 50,000 held, 20,000 of them taken by an open order: 270,000 and
    the buffer's 100 euros, converted at most 0.2 % worse; then the 1,000 euros another order
    takes and the 25 that stay, less the 500 there are."""
    share = rig.directory.describe(STOCK).model_copy(
        update={"conid": 77, "symbol": "7203", "listing_exchange": "TSEJ", "currency": "JPY"}
    )
    rig.directory.add(share)
    rig.broker.cash = {
        "EUR": (Decimal(500), None),
        "JPY": (Decimal(50000), Decimal("0.00576")),
    }
    buy = await rig.staged(77, quantity="100", limit="3000")
    await rig.staged(77, quantity="10", limit="2000", state=IntentState.SUBMITTED)
    await rig.staged(EUR_ETF, quantity="10", state=IntentState.SUBMITTED)
    usable = {"EUR": Decimal(500), "JPY": Decimal(50000)}
    cash = await rig.reader.cash()
    money = manager(rig)
    short = await money._base_short([buy.intent], cash, usable)
    assert short == Decimal("2183.5104")
    assert await money._base_short([], cash, usable) == 0  # nobody waits: nobody is short
    rig.broker.cash = {"JPY": (Decimal(50000), Decimal("0.00576"))}
    assert await money._base_short([buy.intent], await rig.reader.cash(), usable) == 0


def test_what_comes_home_is_less_than_what_leaves(shipped_settings: ObliskConfig) -> None:
    pair = shipped_settings.execution.currency.pairs[0]
    money = _Idle(
        leg=ConversionLeg(pair, OrderSide.BUY),
        reference=Decimal("1.165"),
        excess=Decimal(1165),
        worth=Decimal(1000),
        cost=Decimal("1.72"),
    )
    assert money.brings(Decimal("0.002")) == Decimal("996.28")


async def test_a_conversion_of_a_pair_no_longer_traded_stops_no_other(rig: Any) -> None:
    await seen(rig, days=30)
    rig.broker.cash["USD"] = (Decimal(5000), Decimal("0.86"))
    await rig.intent(
        order_terms(side=OrderSide.SELL, cash="100", limit="2", conversion=True, conid=999),
        role=IntentRole.CONVERSION,
        reason="funding",
        state=IntentState.SUBMITTED,
    )
    (outcome,) = await manager(rig).repatriate()
    assert outcome.status == "working"
