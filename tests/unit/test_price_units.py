"""The unit IBKR quotes a listing in (London's pence, Tel Aviv's agorot): what is read from the
broker leaves ``ibkr/`` in the currency, a limit goes back in the unit, and a unit that cannot be
read is no price and no order.

The figures of Vodafone and Teva are the ones read on 24 December 2026 and 1 January 2027
(docs/knowledge/ibkr-orders.md, "Prices in a hundredth of the currency").

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
import respx
from fake_broker import ACCOUNT
from hypothesis import given
from hypothesis import strategies as st
from order_rig import STOCK, terms

from obliskiq.config import ObliskConfig
from obliskiq.errors import WriteRefusedError
from obliskiq.execution.pricing import tick_for, to_tick
from obliskiq.ibkr.client import IbkrClient
from obliskiq.ibkr.errors import PriceUnitError
from obliskiq.ibkr.guard import AccountGuard
from obliskiq.ibkr.models import Account
from obliskiq.ibkr.orders import order_body
from obliskiq.ibkr.session import BrokerSession
from obliskiq.ibkr.units import WHOLE, as_quoted, bars_divisor, in_currency

BASE = "https://gw.test/v1/api"
VOD = 140148322
OTHER = 5
LAST_BAR = datetime(2026, 12, 31, 8, 0, tzinfo=UTC)


#: The steps IBKR's market rule 1918 (London) has from half a pound up, in pounds.
LONDON_STEPS = (
    (0.5, 0.0002), (1.0, 0.0005), (2.0, 0.001), (5.0, 0.002),
    (10.0, 0.005), (20.0, 0.01), (50.0, 0.02), (100.0, 0.05),
)  # fmt: skip


def rules(magnifier: Any) -> dict[str, Any]:
    return {
        "orderTypes": ["limit"],
        "sizeIncrement": 1,
        "incrementRules": [{"lowerEdge": e, "increment": i} for e, i in LONDON_STEPS],
        "priceMagnifier": magnifier,
    }


@pytest.fixture
def client(
    make_session: Callable[..., BrokerSession], shipped_settings: ObliskConfig
) -> IbkrClient:
    guard = AccountGuard(account_id=ACCOUNT, profile="paper", paper_prefixes=("DU",))
    built = IbkrClient(make_session(), shipped_settings, guard)
    built.run_guard([Account(account_id=ACCOUNT, currency="EUR", account_type="DEMO")])
    built.price_units.know(VOD, "GBP")
    return built


class Broker:
    """Vodafone as the broker answers it: a quote in pence, its rules, and its daily closes in
    whichever unit the test says."""

    def __init__(self, router: respx.MockRouter, *, closes: float, quote: Any = None) -> None:
        self.rules: dict[str, Any] = rules(100)
        self.history = 0
        self.closes = closes
        self.quote = {"31": "126.5", "84": "126.4", "86": "126.6"} if quote is None else quote
        self.rules_route = router.post(f"{BASE}/iserver/contract/rules").mock(
            side_effect=lambda _request: httpx.Response(200, json=self.rules)
        )
        router.get(f"{BASE}/iserver/accounts").respond(200, json={"accounts": [ACCOUNT]})
        router.get(f"{BASE}/iserver/marketdata/snapshot").mock(side_effect=self._snapshot)
        router.get(f"{BASE}/iserver/marketdata/history").mock(side_effect=self._history)

    def _snapshot(self, request: httpx.Request) -> httpx.Response:
        conids = request.url.params["conids"].split(",")
        return httpx.Response(200, json=[{"conid": int(c), **self.quote} for c in conids])

    def _history(self, _request: httpx.Request) -> httpx.Response:
        self.history += 1
        rows = [
            {
                "t": int((LAST_BAR - timedelta(days=back)).timestamp() * 1000),
                "o": self.closes,
                "h": self.closes,
                "l": self.closes,
                "c": self.closes,
                "v": 10.0,
            }
            for back in range(3, -1, -1)
        ]
        return httpx.Response(200, json={"data": rows, "mdAvailability": "S"})


# ── the sums ──


@given(
    pence=st.decimals(min_value="0.0001", max_value="999999", places=4),
    magnifier=st.sampled_from([WHOLE, 100, 1000]),
)
def test_a_price_read_in_the_currency_goes_back_exactly_as_it_was_quoted(
    pence: Decimal, magnifier: int
) -> None:
    there = in_currency(float(pence), magnifier)
    assert there is not None
    assert as_quoted(Decimal(repr(there)), magnifier) == pence


def test_the_order_body_carries_the_limit_and_the_stop_as_ibkr_quotes_them() -> None:
    limited = order_body(terms(limit="1.265"), coid="a", account_id="DU1", magnifier=100)
    assert limited["price"] == 126.5
    stopped = order_body(
        terms(limit="1.14", stop="1.2", side="SELL"), coid="a", account_id="DU1", magnifier=100
    )
    assert (stopped["price"], stopped["auxPrice"]) == (114, 120)


@pytest.mark.parametrize(
    ("level", "close", "divisor"),
    [
        (126.5, 1.267, WHOLE),  # London's bars as the other route serves them: in pounds
        (126.5, 126.7, 100),  # in pence, as the quote
        (13130.0, 131.3, WHOLE),
        (126.5, 12.67, None),  # neither: nothing says which
        (126.5, 0.01267, None),
        (126.5, 0.0, None),
        (0.0, 1.267, None),
    ],
)
def test_the_unit_of_the_bars_is_told_from_the_quote(
    level: float, close: float, divisor: int | None
) -> None:
    assert bars_divisor(level, close, 100) == divisor


# ── quotes and rules ──


@respx.mock
async def test_a_quote_in_pence_is_read_in_pounds_and_says_what_it_was(client: IbkrClient) -> None:
    broker = Broker(respx.mock, closes=1.267)
    client.price_units.know(OTHER, "EUR")
    quotes = await client.marketdata.snapshot([VOD, OTHER])
    vod = quotes[VOD]
    assert (vod.bid, vod.ask, vod.last) == (1.264, 1.266, 1.265)
    assert vod.price_magnifier == 100
    assert quotes[OTHER].last == 126.5  # euros are quoted in nothing smaller
    assert broker.rules_route.call_count == 1
    await client.marketdata.snapshot([VOD])
    assert broker.rules_route.call_count == 1, "the unit is read once"
    raw = await client.marketdata.snapshot([VOD], as_quoted=(VOD,))
    assert (raw[VOD].last, raw[VOD].price_magnifier) == (126.5, 1)


@respx.mock
@pytest.mark.parametrize(
    ("pence", "taken"),
    [
        ("1800.0", True),
        ("1800.2", False),
        ("1800.3", False),
        ("1800.5", True),
        ("1999.5", True),
        ("2000.4", False),
        ("2000.5", False),
        ("2001.0", True),
    ],
)
async def test_a_share_in_pence_is_priced_on_the_steps_ibkr_takes(
    client: IbkrClient, pence: str, taken: bool
) -> None:
    """The limits IBKR's gateway took and refused on Diageo (docs/knowledge/ibkr-orders.md): the
    rules state their steps in pounds, though the limit goes in pence."""
    Broker(respx.mock, closes=1.267)
    found = await client.contracts.rules(VOD)
    assert found.price_magnifier == 100
    limit = Decimal(pence) / 100
    tick = tick_for(found, limit)
    assert tick is not None
    assert (to_tick(limit, tick, up=False) == limit) is taken


@pytest.mark.parametrize(
    "answer",
    [
        rules(1000),  # a fraction the configuration does not expect of pounds
        rules("many"),
        {"error": "no rules"},
    ],
    ids=["another", "unreadable", "silent"],
)
@respx.mock
async def test_a_quote_whose_unit_cannot_be_read_is_left_out(
    client: IbkrClient, answer: dict[str, Any]
) -> None:
    broker = Broker(respx.mock, closes=1.267)
    broker.rules = answer
    client.price_units.know(OTHER, "EUR")
    assert set(await client.marketdata.snapshot([VOD, OTHER])) == {OTHER}
    with pytest.raises(PriceUnitError):
        await client.price_units.magnifier(VOD)


@respx.mock
async def test_a_listing_in_whole_pounds_stays_as_it_is(client: IbkrClient) -> None:
    broker = Broker(respx.mock, closes=126.7)
    broker.rules = rules(None)
    quote = (await client.marketdata.snapshot([VOD]))[VOD]
    assert (quote.last, quote.price_magnifier) == (126.5, WHOLE)


# ── bars ──


@pytest.mark.parametrize("closes", [1.267, 126.7], ids=["served in pounds", "served in pence"])
@respx.mock
async def test_bars_leave_in_pounds_whichever_unit_they_came_in(
    client: IbkrClient, closes: float
) -> None:
    broker = Broker(respx.mock, closes=closes)
    history = await client.history.bars(VOD, period="5d", bar="1d")
    assert {bar.close for bar in history.bars} == {1.267}
    asked = broker.history
    await client.history.bars(VOD, period="5d", bar="1d")
    assert broker.history == asked + 1, "the unit of the bars is measured once"
    raw = await client.history.bars(VOD, period="5d", bar="1d", as_quoted=True)
    assert {bar.close for bar in raw.bars} == {closes}


@respx.mock
async def test_the_daily_walk_leaves_in_pounds(client: IbkrClient) -> None:
    Broker(respx.mock, closes=126.7)
    latest = LAST_BAR.date()
    history = await client.history.daily_between(
        VOD, earliest=latest - timedelta(days=2), latest=latest
    )
    assert [bar.close for bar in history.bars] == [1.267] * 3


@pytest.mark.parametrize(
    ("closes", "quote"),
    [(12.67, None), (1.267, {"6509": "ZBd"})],
    ids=["neither unit", "no quote to tell it by"],
)
@respx.mock
async def test_bars_whose_unit_cannot_be_told_are_refused(
    client: IbkrClient, closes: float, quote: Any
) -> None:
    Broker(respx.mock, closes=closes, quote=quote)
    with pytest.raises(PriceUnitError, match="cannot tell the unit of the bars"):
        await client.history.bars(VOD, period="5d", bar="1d")


# ── orders ──


async def test_an_order_whose_unit_cannot_be_read_is_not_sent(order_rig: Any) -> None:
    order_rig.ready()
    stored = await order_rig.staged()
    clearance = await order_rig.clear(stored.intent)
    order_rig.broker.unavailable.add("rules")
    with pytest.raises(WriteRefusedError, match="the unit IBKR takes its limit in"):
        await order_rig.boundary.place(stored.intent.intent_id, clearance)
    assert order_rig.broker.orders == {}
    order_rig.broker.unavailable.clear()
    order_rig.broker.rules_by_conid[STOCK] = rules("many")
    with pytest.raises(WriteRefusedError, match="the unit IBKR takes its limit in"):
        await order_rig.reader.whatif(stored.intent.terms)
    assert order_rig.broker.whatifs == []


async def test_a_declared_instrument_costs_no_request_to_learn_its_unit(
    client: IbkrClient, shipped_settings: ObliskConfig
) -> None:
    """No route is mocked: a currency never quoted in a fraction settles it."""
    fractions = shipped_settings.ibkr.price_units.fractions
    declared = [
        i.conid
        for i in shipped_settings.universe.instruments
        if i.conid is not None and i.currency not in fractions
    ]
    declared += [pair.conid for pair in shipped_settings.execution.currency.pairs]
    assert {await client.price_units.magnifier(conid) for conid in declared} == {WHOLE}
