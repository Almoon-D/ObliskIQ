"""The capped book pays from its own cash: the gate holds a buy to it whatever the account holds,
and reconciliation says so when it is negative. A conversion is the book's only as far as its money
is.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from datetime import timedelta
from decimal import Decimal as D
from typing import Any

import pytest
from fake_broker import EURUSD
from order_rig import EUR_ETF, STOCK, terms, whatif_answer, whole_account

from obliskiq.domain.capital import Adjustment, AdjustmentKind, WithdrawalReservation
from obliskiq.domain.orders import (
    ClearanceAction,
    ExecutionMode,
    Fill,
    IntentRole,
    IntentState,
    OrderSide,
    PretradeClearance,
    ReconcileStatus,
)
from obliskiq.execution.boundary import OrderAlertKind
from obliskiq.execution.capped_book import CappedBook
from obliskiq.execution.fill_cash import conversion_fee, fill_cash
from obliskiq.execution.pretrade import PretradeRefusal
from obliskiq.ibkr.orders import PlacementStatus
from obliskiq.store import capital as capital_repo
from obliskiq.store import orders as repo


@pytest.fixture
def rig(order_rig: Any) -> Any:
    """A book of 1,000 EUR in an account that holds 10,000 EUR and 20,000 USD."""
    order_rig.ready(book="1000")
    order_rig.make_execution()
    order_rig.broker.whatif_for = lambda body: whatif_answer(
        str(D(str(body["price"])) * D(str(body["quantity"])) + 1),
        "EUR" if body["conid"] in (EUR_ETF, EURUSD) else "USD",
    )
    return order_rig


async def buy(rig: Any, quantity: str, conid: int = EUR_ETF, **kw: Any) -> Any:
    return await rig.intent(terms(quantity=quantity, conid=conid, limit="100"), **kw)


async def place(rig: Any, stored: Any) -> str:
    clearance = await rig.gate.clear(stored.intent)
    assert isinstance(clearance, PretradeClearance), clearance
    result = await rig.boundary.place(stored.intent.intent_id, clearance)
    assert result.status is PlacementStatus.PLACED
    return str(result.order_id)


async def refusal(rig: Any, stored: Any) -> PretradeRefusal:
    answer = await rig.gate.clear(stored.intent)
    assert isinstance(answer, PretradeRefusal)
    return answer


async def interest(rig: Any, amount: str) -> None:
    """A cash flow of ``amount`` counted in the book."""
    at = rig.clock()
    await rig.store(
        capital_repo.record_flow,
        Adjustment(
            amount=D(amount),
            currency="EUR",
            on=at.date(),
            recorded_at=at,
            recorded_by="test",
            matched_at=at,
            category=AdjustmentKind.INTEREST,
        ),
    )


async def simulated(rig: Any, quantity: str, price: str = "100") -> None:
    """A buy the shadow book made."""
    stored = await buy(rig, quantity, mode=ExecutionMode.SHADOW, state=IntentState.SUBMITTED)
    fill = Fill(
        execution_id=f"shadow-{stored.coid}",
        coid=stored.coid,
        conid=EUR_ETF,
        side=OrderSide.BUY,
        quantity=D(quantity),
        price=D(price),
        commission=D(0),
        executed_at=rig.clock(),
        simulated=True,
    )
    await rig.store(repo.upsert_fills, [fill])
    await rig.book.advance(stored.intent.intent_id, IntentState.FILLED, "test")


async def test_a_buy_beyond_the_books_cash_is_refused_though_the_account_could_pay(
    rig: Any,
) -> None:
    await interest(rig, "-25")
    refused = await refusal(rig, await buy(rig, "13"))
    assert refused.codes == ("book_cash",)
    assert "may spend 975.00 EUR of its own" in refused.reason
    assert "this takes 1301.00" in refused.reason
    assert isinstance(await rig.gate.clear((await buy(rig, "9")).intent), PretradeClearance)


async def test_the_whole_account_is_the_books_when_it_is_managed_whole(rig: Any) -> None:
    rig.make_gate(settings=whole_account(rig.settings))
    assert isinstance(await rig.gate.clear((await buy(rig, "13")).intent), PretradeClearance)


async def test_open_buys_in_any_currency_are_counted_against_the_book(rig: Any) -> None:
    order = await place(rig, await buy(rig, "6", STOCK))  # 600 USD at 0.86: 516 EUR
    second = await buy(rig, "6")
    refused = await refusal(rig, second)
    assert refused.codes == ("book_cash",)
    assert "516.00 committed" in refused.reason
    rig.broker.fill(order, quantity="3")  # spent now, not committed: the book is no richer
    await rig.assign(STOCK)
    again = await refusal(rig, second)
    assert "258.00 committed" in again.reason
    assert isinstance(await rig.gate.clear((await buy(rig, "4")).intent), PretradeClearance)


async def test_a_fill_the_trades_do_not_show_yet_still_counts(rig: Any) -> None:
    order = await place(rig, await buy(rig, "6"))
    rig.broker.fill(order)
    await rig.assign(EUR_ETF)
    late, rig.broker.trades = rig.broker.trades, []
    await rig.boundary.sync_order(order)
    second = await buy(rig, "6")
    assert "600.00 committed" in (await refusal(rig, second)).reason
    rig.broker.trades = late
    assert "may spend 399.00 EUR of its own, 0.00 committed" in (await refusal(rig, second)).reason


async def test_a_part_filled_buy_counts_until_its_trades_show_although_it_was_cancelled(
    rig: Any,
) -> None:
    first = await buy(rig, "8")
    order = await place(rig, first)
    rig.broker.fill(order, quantity="6")
    await rig.assign(EUR_ETF)
    late, rig.broker.trades = rig.broker.trades, []
    await rig.boundary.cancel(order)
    assert (await rig.book.get(first.intent.intent_id)).intent.state is IntentState.CANCELLED
    second = await buy(rig, "6")
    assert "600.00 committed" in (await refusal(rig, second)).reason
    rig.broker.trades = late
    assert "may spend 399.00 EUR of its own, 0.00 committed" in (await refusal(rig, second)).reason


async def test_a_reserved_withdrawal_is_not_spent(rig: Any) -> None:
    at = rig.clock()
    await rig.store(
        capital_repo.record_reservation,
        WithdrawalReservation(
            amount=D(500),
            currency="EUR",
            due_date=at.date(),
            reason="car",
            created_at=at,
            created_by="test",
            updated_at=at,
        ),
    )
    assert (await refusal(rig, await buy(rig, "6"))).codes == ("book_cash",)
    assert isinstance(await rig.gate.clear((await buy(rig, "4")).intent), PretradeClearance)


async def test_a_reprice_counts_what_the_order_has_left_to_fill(rig: Any) -> None:
    stored = await buy(rig, "9")
    order = await place(rig, stored)
    rig.broker.fill(order, quantity="8")
    await rig.assign(EUR_ETF)
    await rig.boundary.sync_order(order)
    dearer = terms(quantity="9", conid=EUR_ETF, limit="100.1")
    answer = await rig.gate.clear(
        stored.intent, action=ClearanceAction.MODIFY, order_id=order, terms=dearer
    )
    assert isinstance(answer, PretradeClearance), answer


async def test_simulated_buys_share_the_shadow_books_cash(rig: Any) -> None:
    await rig.modes.stand_down(actor="test", reason="shadow")
    shadow = {"mode": ExecutionMode.SHADOW}
    await buy(rig, "6", state=IntentState.SUBMITTED, **shadow)  # waiting for a simulated fill
    second = await buy(rig, "6", **shadow)
    refused = await rig.gate.check(second.intent, assume={}, simulated=True)
    assert refused is not None
    assert refused.codes == ("book_cash",)
    third = await buy(rig, "3", **shadow)
    assert await rig.gate.check(third.intent, assume={}, simulated=True) is None


async def test_a_buy_is_held_to_the_top_of_the_commission_ibkr_previews(rig: Any) -> None:
    """The top of the range holds the transaction tax: the book of 1,000 must cover it too."""

    def previewed(amount: str, total: str) -> dict[str, Any]:
        answer = whatif_answer(amount, "EUR")
        answer["amount"] = {
            "amount": f"{amount} EUR (9 Shares)",
            "commission": "3.00 ... 5.00 EUR",
            "total": f"~ {total} EUR",
        }
        return answer

    rig.broker.whatif_for = None
    stored = await buy(rig, "9")
    rig.broker.whatif_answer = previewed("995.50", "999.50")  # 1,000.50 with all of it
    refused = await refusal(rig, stored)
    assert refused.codes == ("book_cash",)
    assert "this takes 1000.50" in refused.reason
    rig.broker.whatif_answer = previewed("995.00", "999.00")
    assert isinstance(await rig.gate.clear(stored.intent), PretradeClearance)


async def test_a_conversion_beyond_the_books_cash_is_refused(rig: Any) -> None:
    def conversion(amount: str) -> Any:
        return rig.intent(
            terms(side=OrderSide.SELL, cash=amount, limit="1.10", conid=EURUSD, conversion=True),
            role=IntentRole.CONVERSION,
        )

    rig.broker.quote(EURUSD, bid="1.0999", ask="1.1001", last="1.1")
    rig.broker.whatif_for = None
    rig.broker.whatif_answer = whatif_answer("1000", "USD")
    # Its buys and the working balance of 100 kept in the currency.
    assert isinstance(await rig.gate.clear((await conversion("1100")).intent), PretradeClearance)
    refused = await refusal(rig, await conversion("1200"))
    assert "book_cash" in refused.codes


def home(rig: Any, amount: str) -> Any:
    """A conversion of ``amount`` dollars into euros."""
    return rig.intent(
        terms(side=OrderSide.BUY, cash=amount, limit="1.10", conid=EURUSD, conversion=True),
        role=IntentRole.CONVERSION,
        reason="brings USD home above its buffer",
    )


def pair_quoted(rig: Any) -> None:
    rig.broker.quote(EURUSD, bid="1.0999", ask="1.1001", last="1.1")
    rig.broker.whatif_for = None
    rig.broker.whatif_answer = whatif_answer("1000", "EUR")


async def test_the_accounts_dollars_are_not_the_books_to_convert(rig: Any) -> None:
    """The gate holds a conversion home to the book's own dollars, whoever planned it (D220)."""
    pair_quoted(rig)
    refused = await refusal(rig, await home(rig, "500"))
    assert refused.codes == ("book_cash",)
    assert "holds 0.00 USD of its own" in refused.reason
    await rig.book_owns("500")
    assert isinstance(await rig.gate.clear((await home(rig, "500")).intent), PretradeClearance)
    rig.make_gate(settings=whole_account(rig.settings))
    assert isinstance(await rig.gate.clear((await home(rig, "5000")).intent), PretradeClearance)


async def test_dollars_another_order_takes_are_not_brought_home_twice(rig: Any) -> None:
    pair_quoted(rig)
    await rig.book_owns("1000")
    first = await home(rig, "600")
    order = await place(rig, first)
    assert "600.00 committed" in (await refusal(rig, await home(rig, "500"))).reason
    # Filled at the broker, its trade not reported yet: the book still counts those dollars.
    rig.broker.fill(order, price="1.1")
    late, rig.broker.trades = rig.broker.trades, []
    await rig.boundary.sync_order(order)
    assert (await rig.book.get(first.intent.intent_id)).intent.state is IntentState.FILLED
    assert "600.00 committed" in (await refusal(rig, await home(rig, "500"))).reason
    rig.broker.trades = late
    refused = await refusal(rig, await home(rig, "500"))
    assert "holds 400.50 USD of its own, 0.00 committed" in refused.reason
    assert isinstance(await rig.gate.clear((await home(rig, "400")).intent), PretradeClearance)


async def test_dollars_a_cancelled_conversion_took_are_not_brought_home_twice(rig: Any) -> None:
    pair_quoted(rig)
    await rig.book_owns("1000")
    first = await home(rig, "600")
    order = await place(rig, first)
    rig.broker.fill(order, quantity="300", price="1.1")
    late, rig.broker.trades = rig.broker.trades, []
    await rig.boundary.cancel(order)
    assert (await rig.book.get(first.intent.intent_id)).intent.state is IntentState.CANCELLED
    assert "600.00 committed" in (await refusal(rig, await home(rig, "500"))).reason
    rig.broker.trades = late
    assert "0.00 committed" in (await refusal(rig, await home(rig, "900"))).reason
    assert isinstance(await rig.gate.clear((await home(rig, "600")).intent), PretradeClearance)


async def test_a_conversion_home_of_an_unknown_book_is_refused(rig: Any) -> None:
    pair_quoted(rig)
    await rig.book_owns("1000")
    rig.broker.fill(await place(rig, await buy(rig, "1")), price="100")
    del rig.directory.instruments[EUR_ETF]
    refused = await refusal(rig, await home(rig, "500"))
    assert "the book's cash is unknown" in refused.reason


async def recorded(rig: Any, *rows: tuple[str, str, int, str, str, str | None]) -> None:
    """Fills as the store holds them, a minute apart: reason, side, conid, quantity, price and
    commission."""
    for number, (reason, side, conid, quantity, price, commission) in enumerate(rows):
        converts = conid == EURUSD
        stored = await rig.intent(
            terms(
                side=OrderSide(side),
                quantity=None if converts else quantity,
                cash=quantity if converts else None,
                conid=conid,
                limit=price,
                conversion=converts,
            ),
            role=(
                IntentRole.CONVERSION
                if converts
                else IntentRole.ENTRY
                if side == "BUY"
                else IntentRole.EXIT
            ),
            reason=reason,
            state=IntentState.SUBMITTED,
        )
        fill = Fill(
            execution_id=f"exec-{number}",
            coid=stored.coid,
            conid=conid,
            side=OrderSide(side),
            quantity=D(quantity),
            price=D(price),
            commission=None if commission is None else D(commission),
            executed_at=rig.clock() + timedelta(minutes=number),
        )
        await rig.store(repo.upsert_fills, [fill])
        await rig.book.advance(stored.intent.intent_id, IntentState.FILLED, "test")


async def own_cash(rig: Any) -> dict[str, D]:
    book = CappedBook(rig.settings, directory=rig.directory)
    found = await rig.store(book.cash, ExecutionMode.PAPER, as_of=rig.clock().date())
    assert isinstance(found, dict)
    return found


HOME = "brings USD home above its buffer"


async def test_the_conversions_of_december_are_read_as_what_the_book_did(rig: Any) -> None:
    """The paper store's own rows, 1 to 7 December 2026: two test conversions of 100 and 2,500
    euros, a test share, and 3,310 dollars brought home by a book that had 2,772. Counted whole
    they left it owing 538 dollars; it owes the share it bought and nothing else."""
    await recorded(
        rig,
        ("execution test", "BUY", STOCK, "1", "52.31", "0.53"),
        ("execution test", "SELL", EURUSD, "100", "1.08560", "2.0"),
        ("execution test", "SELL", EURUSD, "2500", "1.08655", "2.01"),
        (HOME, "BUY", EURUSD, "3044", "1.08705", "2.01"),
    )
    assert await own_cash(rig) == {"EUR": D(1000), "USD": D("-52.84")}


async def test_a_conversion_home_counts_up_to_the_dollars_the_book_held(rig: Any) -> None:
    await rig.book_owns("250")  # a flow of that day
    await recorded(
        rig,
        ("rebalance", "SELL", STOCK, "10", "100", None),
        (HOME, "BUY", EURUSD, "2000", "1.25", None),  # 2,500 dollars, 1,250 of them the book's
        (HOME, "BUY", EURUSD, "2000", "1.25", None),  # and none of these
        ("funds 1 buy(s) in USD", "SELL", EURUSD, "100", "1.25", None),
    )
    assert await own_cash(rig) == {"EUR": D(1900), "USD": D(125)}


async def test_a_conversions_commission_leaves_the_base_currency(rig: Any) -> None:
    """IBKR reports it in dollars and charges it in euros: 100 euros sold at 1.08560 for a
    commission of 2.00 took 101.80 from the paper account (1 December 2026)."""
    await recorded(
        rig,
        ("funds 1 buy(s) in USD", "SELL", EURUSD, "100", "1.25", "2.0"),
        (HOME, "BUY", EURUSD, "200", "1.25", "2.0"),  # 250 dollars, 125 of them the book's
    )
    assert await own_cash(rig) == {"EUR": D(1000) - D("101.6") + D("99.2"), "USD": D(0)}


@pytest.mark.parametrize(
    ("quantity", "price", "commission", "euros"),
    [("100", "1.08560", "2.00", "-101.80"), ("2500", "1.08655", "2.01", "-2501.80")],
)
def test_the_paper_accounts_own_conversions_are_priced_as_ibkr_charged_them(
    rig: Any, quantity: str, price: str, commission: str, euros: str
) -> None:
    """What IBKR took for the two conversions docs/knowledge/ibkr-orders.md records."""
    pair, *_ = rig.settings.execution.currency.pairs
    fill = Fill(
        execution_id="x", coid=None, conid=EURUSD, side=OrderSide.SELL, quantity=D(quantity),
        price=D(price), commission=D(commission), executed_at=rig.clock(),
    )  # fmt: skip
    moved = fill_cash(fill, directory=rig.directory, pairs=[pair], base="EUR")
    assert moved is not None
    assert abs(moved["EUR"] - D(euros)) <= D("0.05")
    assert moved["USD"] == D(quantity) * D(price)
    # In an account kept in the pair's quote currency the commission is already in its own.
    assert conversion_fee(fill, pair, "USD") == D(commission)


def test_a_conversion_into_francs_pays_its_commission_in_euros(rig: Any) -> None:
    """Paper, 24 December: 1,000 euros at 0.9234 and 990 back at 0.9237 left exactly the 8.94
    francs between them; the two commissions, reported as 1.73 francs each, left the euros."""
    pairs = rig.settings.execution.currency.pairs
    francs = next(pair for pair in pairs if pair.quote == "CHF")
    moved = {"EUR": D(0), "CHF": D(0)}
    for side, quantity, price in ((OrderSide.SELL, 1000, "0.9234"), (OrderSide.BUY, 990, "0.9237")):
        fill = Fill(
            execution_id=side.value, coid=None, conid=francs.conid, side=side,
            quantity=D(quantity), price=D(price), commission=D("1.73"), executed_at=rig.clock(),
        )  # fmt: skip
        cash = fill_cash(fill, directory=rig.directory, pairs=pairs, base="EUR")
        assert cash is not None
        moved = {currency: moved[currency] + cash[currency] for currency in moved}
    assert moved["CHF"].quantize(D("0.01")) == D("8.94")
    assert moved["EUR"].quantize(D("0.01")) == D("-13.75")  # 10 euros and twice 1.87


async def test_a_flow_dated_after_a_conversion_does_not_make_it_the_books(rig: Any) -> None:
    await recorded(rig, (HOME, "BUY", EURUSD, "1000", "1.25", None))
    rig.clock.advance(86400)
    await rig.book_owns("300")
    assert await own_cash(rig) == {"EUR": D(1000), "USD": D(300)}


async def test_a_negative_book_buys_nothing_sells_and_warns(rig: Any) -> None:
    """The December case: interest that was not the book's was spent, then taken back out."""
    await rig.modes.stand_down(actor="test", reason="shadow")
    await simulated(rig, "12.79")
    run = await rig.reconciler.run()
    assert run.status is ReconcileStatus.GREEN  # the broker and the store agree: sales go on
    [finding] = [f for f in run.findings if f.kind == "book_cash_negative"]
    assert "own cash is -279.00 EUR" in finding.detail
    [alert] = [a for a in rig.alerts if a.kind is OrderAlertKind.BOOK_CASH_NEGATIVE]
    assert "New buys wait" in alert.detail
    small = await buy(rig, "1", mode=ExecutionMode.SHADOW)
    refused = await rig.gate.check(small.intent, assume={}, simulated=True)
    assert refused is not None
    assert "buys nothing until a sale or a deposit" in refused.reason
    await rig.assign(EUR_ETF)
    sale = await rig.intent(
        terms(side=OrderSide.SELL, quantity="5", conid=EUR_ETF, limit="100"),
        role=IntentRole.EXIT,
        reason="target",
        mode=ExecutionMode.SHADOW,
    )
    assert await rig.gate.check(sale.intent, assume={}, simulated=True) is None
    await interest(rig, "300")
    rig.alerts.clear()
    assert "book_cash_negative" not in {f.kind for f in (await rig.reconciler.run()).findings}
    assert rig.alerts == []


async def test_a_few_euros_below_zero_are_no_alarm(rig: Any) -> None:
    await interest(rig, "-1004")
    assert (await rig.reconciler.run()).findings == ()


async def test_a_books_cash_that_cannot_be_known_buys_nothing_and_is_noted(rig: Any) -> None:
    await rig.modes.stand_down(actor="test", reason="shadow")
    await simulated(rig, "1")
    del rig.directory.instruments[EUR_ETF]
    run = await rig.reconciler.run()
    assert [f.kind for f in run.findings] == ["book_cash_unreadable"]
    other = await buy(rig, "1", STOCK, mode=ExecutionMode.SHADOW)
    refused = await rig.gate.check(other.intent, assume={}, simulated=True)
    assert refused is not None
    assert refused.codes == ("book_cash",)


async def still_since(rig: Any, currency: str = "USD", *, later: int = 0) -> Any:
    """Since when the book's money in ``currency`` lies still, asked ``later`` minutes on."""
    book = CappedBook(rig.settings, directory=rig.directory)
    return await rig.store(
        book.idle_since,
        ExecutionMode.PAPER,
        currency,
        as_of=rig.clock() + timedelta(minutes=later),
    )


async def test_money_lies_still_since_the_last_thing_that_moved_its_currency(rig: Any) -> None:
    await rig.book_owns("300")
    came = rig.clock().replace(hour=0, minute=0, second=0, microsecond=0)
    assert await still_since(rig) == came
    await interest(rig, "5")  # euros, which move no dollar
    await recorded(
        rig,
        ("thesis", "BUY", STOCK, "1", "100", "1"),
        ("target", "SELL", STOCK, "1", "110", "1"),
        ("the reserve", "BUY", EUR_ETF, "1", "100", "1"),
        ("execution test", "BUY", EURUSD, "50", "1.1", "1"),
        ("thesis", "BUY", STOCK, "1", "100", "1"),
    )
    bought = rig.clock()
    assert await still_since(rig) == bought  # the first of the five; the others come later
    assert await still_since(rig, later=3) == bought + timedelta(minutes=1)
    assert await still_since(rig, later=4) == bought + timedelta(minutes=4)
    assert await still_since(rig, "EUR", later=4) == bought + timedelta(minutes=2)


async def test_a_flow_that_was_cancelled_or_is_not_the_books_moves_nothing(rig: Any) -> None:
    await recorded(rig, ("target", "SELL", STOCK, "1", "110", "1"))
    sold = rig.clock()
    rig.clock.advance(3 * 86400)
    at = rig.clock()
    apart, asked = [
        Adjustment(
            amount=D(300),
            currency="USD",
            on=at.date(),
            recorded_at=at,
            recorded_by="test",
            category=AdjustmentKind.OTHER,
            in_book=in_book,
        )
        for in_book in (False, True)
    ]
    await rig.store(capital_repo.record_flow, apart)
    asked = await rig.store(capital_repo.record_flow, asked)
    await rig.store(capital_repo.cancel_flow, asked.flow_id, at=at)
    assert await still_since(rig) == sold


async def test_a_currency_only_the_book_holds_takes_its_rate_from_the_pair(rig: Any) -> None:
    """The ledger of the account shows no line for it: the book still owns it and must value it."""
    rig.broker.cash = {"EUR": (D(10000), None)}
    pair_quoted(rig)
    await rig.book_owns("300")
    book = CappedBook(rig.settings, directory=rig.directory)
    cash = await rig.reader.cash()
    on = rig.clock().date()
    found = await book.rates(rig.worker, rig.reader, ExecutionMode.PAPER, cash, as_of=on)
    assert set(found) == {"EUR", "USD"}
    assert found["USD"] == pytest.approx(D("0.909"), abs=D("0.001"))
    held = await book.value(rig.worker, rig.reader, ExecutionMode.PAPER, cash, as_of=on)
    assert held == 1000 + 300 * found["USD"]
