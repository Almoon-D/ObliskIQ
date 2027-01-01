"""What works on a book and what its cash owes: an open buy commits only what it has not bought
yet, at its contract's size and in the base currency, and a conversion is no buy.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from capital_rig import capital_parts
from fake_broker import EURUSD
from order_rig import EUR_ETF, OPTION, STOCK, terms, whole_account

from obliskiq.capital.managed import CapitalView
from obliskiq.decision.book_cash import BookCash, CashRoom
from obliskiq.domain.orders import ExecutionMode, Fill, IntentRole, IntentState, OrderSide
from obliskiq.store import orders as repo

D = Decimal
PAPER, SHADOW = ExecutionMode.PAPER, ExecutionMode.SHADOW
WORKING = IntentState.SUBMITTED


@pytest.fixture
def rig(order_rig: Any) -> Any:
    """Ten thousand euros and a thousand dollars of 0.80 euros."""
    order_rig.ready()
    order_rig.broker.cash = {"EUR": (D(10000), None), "USD": (D(1000), D("0.80"))}
    order_rig.settings = whole_account(order_rig.settings)
    return order_rig


def reading(rig: Any) -> BookCash:
    return BookCash(
        rig.settings,
        capital=capital_parts(rig, directory=rig.directory).capital,
        directory=rig.directory,
        worker=rig.worker,
        now=rig.clock,
    )


async def partly_bought(rig: Any) -> Any:
    """Ten of STOCK at 100 dollars, of which four are bought."""
    stored = await rig.intent(terms(quantity="10", conid=STOCK, limit="100"), state=WORKING)
    fill = Fill(
        execution_id="part", coid=stored.coid, conid=STOCK, side=OrderSide.BUY, quantity=D(4),
        price=D(99), commission=D(1), executed_at=rig.clock(),
    )  # fmt: skip
    await rig.store(repo.upsert_fills, [fill])
    return stored.intent


async def test_an_open_buy_takes_what_it_has_not_bought_yet(rig: Any) -> None:
    buy = await partly_bought(rig)
    cash = await rig.reader.cash()
    parts = capital_parts(rig, directory=rig.directory)
    view = await parts.capital.read(PAPER, cash=cash)
    assert isinstance(view, CapitalView)
    room = await reading(rig).room(PAPER, view, cash)
    assert isinstance(room, CashRoom)
    assert room.account == D(10000) + D(1000) * D("0.80")
    assert room.waiting == {buy.intent_id: 6 * D(100) * D("0.80")}
    free = await reading(rig).free_currency(PAPER, [buy], cash)
    assert free == {"EUR": D(10000), "USD": D(1000) - 6 * D(100)}


async def test_an_option_takes_its_whole_contract(rig: Any) -> None:
    call = await rig.intent(terms(quantity="2", conid=OPTION, limit="3"), state=WORKING)
    free = await reading(rig).free_currency(PAPER, [call.intent], await rig.reader.cash())
    assert free["USD"] == D(1000) - 2 * 3 * 100


async def test_nothing_is_known_to_be_free_while_an_open_buy_cannot_be_read(rig: Any) -> None:
    unknown = await rig.intent(terms(quantity="1", conid=999_999_991), state=WORKING)
    cash = await rig.reader.cash()
    assert await reading(rig).free_currency(PAPER, [unknown.intent], cash) == {}


async def test_a_conversion_works_on_its_pair_and_is_no_buy(rig: Any) -> None:
    buy = await rig.intent(terms(quantity="1", conid=EUR_ETF), state=WORKING)
    conversion = await rig.intent(
        terms(cash="500", conid=EURUSD, limit="1.16", conversion=True),
        role=IntentRole.CONVERSION,
        state=WORKING,
    )
    other = await rig.intent(terms(quantity="1", conid=STOCK), mode=SHADOW, state=WORKING)
    busy, buys = await reading(rig).pending(PAPER)
    assert {i.intent_id for i in busy} == {buy.intent.intent_id, conversion.intent.intent_id}
    assert [i.intent_id for i in buys] == [buy.intent.intent_id]
    _, simulated = await reading(rig).pending(SHADOW)
    assert [i.intent_id for i in simulated] == [other.intent.intent_id]


async def test_a_cancelled_order_keeps_its_instrument_until_it_expires(rig: Any) -> None:
    """The next window sends it again: a second order on it would be one too many."""
    day = timedelta(hours=6)
    entry = await rig.intent(terms(quantity="1", conid=STOCK), state=WORKING, ttl=day)
    conversion = await rig.intent(
        terms(cash="500", conid=EURUSD, limit="1.16", conversion=True),
        role=IntentRole.CONVERSION,
        state=WORKING,
        ttl=day,
    )
    for stored in (entry, conversion):
        await rig.book.advance(stored.intent.intent_id, IntentState.CANCELLED, "test")
    busy, buys = await reading(rig).pending(PAPER)
    assert ([i.conid for i in busy], buys) == ([STOCK], [])
    assert (await reading(rig).pending(SHADOW))[0] == []
    rig.clock.advance(6 * 3600)
    assert (await reading(rig).pending(PAPER))[0] == []
