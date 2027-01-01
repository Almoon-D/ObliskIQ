"""The reserve's move from the static risk balance (A) to world equities with a trend brake (D50):
a book that holds A's funds, cycle by cycle, on simulated fills (MASTER_PLAN §5.4, DECISIONS D232).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from capital_rig import make_rebalancer
from service_rig import SERVICE_VENUES
from xetra_rig import CONID, OPEN, XETRA, month_end_closes, sized, xetra_rig

from obliskiq.calendars.service import Calendars
from obliskiq.capital.idle import IdleReason
from obliskiq.config import ObliskConfig
from obliskiq.decision.breakers import TRIPPED_STATE
from obliskiq.decision.rebalance_core import CoreRebalancer, RebalancePlan
from obliskiq.domain.core import Trigger
from obliskiq.domain.orders import ExecutionMode, Fill, IntentState, OrderIntent, OrderSide
from obliskiq.store import breakers as breaker_repo
from obliskiq.store import orders as order_repo
from obliskiq.store.breakers import ManagedReading

D = Decimal
SHADOW = ExecutionMode.SHADOW
COMMISSION = D(3)
#: The world-equity lines and the money-market one: what D50 may hold.
KEPT = {"SPPW", "XDWD", "XEON"}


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
    async with xetra_rig(
        make_session=make_session,
        settings=shipped_settings,
        calendars=calendars,
        tmp_path=tmp_path,
    ) as built:
        yield built


class Book:
    """The simulated book: its cash and its units, moved by each fill at the quoted price."""

    def __init__(self, rig: Any, cap: str) -> None:
        self.rig = rig
        self.cash = D(cap)
        self.units: dict[str, Decimal] = {}

    async def trade(self, intent: OrderIntent) -> tuple[str, str, Decimal]:
        """The intent filled; the cash and the units may never go below nothing."""
        symbol, price = XETRA[intent.conid]
        units = intent.terms.quantity
        assert units is not None
        stored = await self.rig.book.get(intent.intent_id)
        for step in (IntentState.APPROVED, IntentState.STAGED, IntentState.SUBMITTED):
            await self.rig.book.advance(intent.intent_id, step, "test")
        fill = Fill(
            execution_id=f"shadow-{stored.coid}",
            coid=stored.coid,
            conid=intent.conid,
            side=intent.terms.side,
            quantity=units,
            price=D(price),
            commission=COMMISSION,
            executed_at=self.rig.clock(),
            simulated=True,
        )
        await self.rig.store(order_repo.upsert_fills, [fill])
        await self.rig.book.advance(intent.intent_id, IntentState.FILLED, "simulated")
        sign = 1 if intent.terms.side is OrderSide.BUY else -1
        self.cash -= sign * units * D(price) + COMMISSION
        self.units[symbol] = self.units.get(symbol, D(0)) + sign * units
        assert self.cash >= 0
        assert self.units[symbol] >= 0
        return symbol, intent.terms.side.value, units

    async def cycle(self, rebalancer: CoreRebalancer) -> tuple[RebalancePlan, list[Any]]:
        """One cycle: its buys fill before its sales, the worse order for the cash."""
        plan = await rebalancer.survey(SHADOW)
        assert plan.blocked is None, plan.blocked
        intents = await rebalancer.apply(plan)
        intents.sort(key=lambda intent: intent.terms.side is OrderSide.SELL)
        done = [await self.trade(intent) for intent in intents]
        self.rig.clock.now += timedelta(minutes=30)
        await self.rig.reconciled()
        return plan, done

    def held(self) -> dict[str, Decimal]:
        return {symbol: units for symbol, units in self.units.items() if units}


async def risk_balance(rig: Any, settings: ObliskConfig, cap: str) -> Book:
    """A book that bought A's funds and holds inside A's bands."""
    book, static = Book(rig, cap), make_rebalancer(rig, sized(settings, "A", cap))
    _, trades = await book.cycle(static)
    assert sold(trades) == {}
    return book


def sold(trades: Sequence[tuple[str, str, Decimal]]) -> dict[str, Decimal]:
    return {symbol: units for symbol, side, units in trades if side == "SELL"}


def bought(trades: Sequence[tuple[str, str, Decimal]]) -> dict[str, Decimal]:
    return {symbol: units for symbol, side, units in trades if side == "BUY"}


def worth(units: Mapping[str, Decimal]) -> Decimal:
    return sum((n * D(XETRA[CONID[symbol]][1]) for symbol, n in units.items()), D(0))


async def test_the_book_sells_what_d50_does_not_hold_once_and_buys_world_equities(
    rig: Any, shipped_settings: ObliskConfig
) -> None:
    book = await risk_balance(rig, shipped_settings, "100000")
    before = book.held()
    assert set(before) == {"SPPW", "XMME", "DBXQ", "DBXG", "XUTD", "TIUP"}
    settings = sized(shipped_settings, "D50", "100000")
    move = make_rebalancer(rig, settings)

    # The first cycle sells every fund D50 has no role for, whole, and none of the world fund:
    # no more than the plan needs. It buys only with the cash the book has now.
    plan, first = await book.cycle(move)
    assert plan.portfolio is not None
    assert plan.portfolio.trigger is Trigger.BAND
    assert sold(first) == {symbol: n for symbol, n in before.items() if symbol not in KEPT}
    assert set(bought(first)) == {"SPPW"}
    assert plan.spendable is not None
    assert worth(bought(first)) <= plan.spendable
    assert "wait for cash" in plan.render()

    # The next one buys with what those sales brought.
    _, second = await book.cycle(move)
    assert (sold(second), set(bought(second))) == ({}, {"SPPW"})

    # Then the book is at its target, and inside the bands nothing trades.
    plan, third = await book.cycle(move)
    assert (plan.portfolio and plan.portfolio.trigger, third) == (Trigger.HOLD, [])
    assert set(book.held()) == {"SPPW"}
    assert plan.core_capital is not None
    assert plan.core_capital - worth(book.held()) < 40  # less than one unit away
    least = settings.trading.min_trade.absolute_base
    assert least is not None
    assert all(worth({symbol: n}) >= least for symbol, _, n in first + second)


async def test_a_small_book_keeps_the_world_fund_it_holds(
    rig: Any, shipped_settings: ObliskConfig
) -> None:
    book = Book(rig, "1000")
    static = make_rebalancer(rig, sized(shipped_settings, "A", "1000"))
    for symbol, units in {"X57E": 2, "XDWD": 1, "XMME": 1, "XUTD": 3, "TIUP": 1}.items():
        made = await static._maker.make(
            conid=CONID[symbol],
            side=OrderSide.BUY,
            quantity=D(units),
            sleeve=static._sleeve,
            reason="test",
            mode=SHADOW,
        )
        assert isinstance(made, OrderIntent), made
        await book.trade(made)
    move = make_rebalancer(rig, sized(shipped_settings, "D50", "1000"))
    trades: list[Any] = []
    for _ in range(3):
        _, done = await book.cycle(move)
        trades += done
    assert sold(trades) == {"X57E": 2, "XMME": 1, "XUTD": 3, "TIUP": 1}
    # The world fund it held is the one it buys more of: nothing is sold to change funds.
    assert (book.held(), done) == ({"XDWD": 7}, [])


async def test_while_the_market_trends_down_three_quarters_wait_in_the_money_fund(
    rig: Any, shipped_settings: ObliskConfig
) -> None:
    book = await risk_balance(rig, shipped_settings, "100000")
    await month_end_closes(rig, {"SPPW": -0.01, "XDWD": -0.01})
    move = make_rebalancer(rig, sized(shipped_settings, "D50", "100000"))
    for _ in range(3):
        plan, _ = await book.cycle(move)
    assert plan.core_capital is not None
    held = {s: worth({s: n}) / plan.core_capital for s, n in book.held().items()}
    assert set(held) == {"SPPW", "XEON"}
    assert held["SPPW"] == pytest.approx(D("0.25"), abs=D("0.005"))
    assert held["XEON"] == pytest.approx(D("0.75"), abs=D("0.005"))


async def test_a_market_that_turns_down_sells_the_shares_the_simulated_book_holds(
    rig: Any, shipped_settings: ObliskConfig
) -> None:
    """Its own fills are its tax lots: without them every reduction was held as one whose tax is
    unknown, and the simulated reserve stayed in shares through the fall."""
    book = await risk_balance(rig, shipped_settings, "100000")
    move = make_rebalancer(rig, sized(shipped_settings, "D50", "100000"))
    for _ in range(3):
        await book.cycle(move)
    before = book.held()
    assert set(before) == {"SPPW"}
    await month_end_closes(rig, {"SPPW": -0.01, "XDWD": -0.01})
    plan, trades = await book.cycle(move)
    assert "the tax exceeds the benefit" not in plan.render()
    assert sold(trades)["SPPW"] / before["SPPW"] == pytest.approx(D("0.75"), abs=D("0.01"))
    _, later = await book.cycle(move)
    assert set({**bought(trades), **bought(later)}) == {"XEON"}


class Lots:
    """A tax record under which buying any of ``barred`` would undo a loss already taken."""

    def __init__(self, *barred: str) -> None:
        self.barred = {CONID[symbol] for symbol in barred}

    async def hooks(self, mode: ExecutionMode) -> Any:
        return self

    def complete(self, conid: int, units: Decimal) -> bool:
        return True

    def basis(self, conid: int) -> Decimal:
        return D(0)

    def trial_tax(self, sales: Any, *, on: date) -> Decimal:
        return D(0)

    def purchase_defers_loss(self, conid: int, on: date) -> bool:
        return conid in self.barred


async def test_a_loss_of_the_world_fund_sold_two_months_ago_or_less_buys_its_twin(
    rig: Any, shipped_settings: ObliskConfig
) -> None:
    """No research history measures the two funds here, as on the owner's machine: both track
    MSCI World, so the money does not wait two months for the first (DECISIONS D240)."""
    book = await risk_balance(rig, shipped_settings, "100000")
    before = book.held()
    move = make_rebalancer(rig, sized(shipped_settings, "D50", "100000"), tax=Lots("SPPW"))
    _, trades = await book.cycle(move)
    assert set(bought(trades)) == {"XDWD"}
    assert set(sold(trades)) == set(before) - KEPT


async def test_with_the_twin_barred_too_the_money_waits(
    rig: Any, shipped_settings: ObliskConfig
) -> None:
    book = await risk_balance(rig, shipped_settings, "100000")
    move = make_rebalancer(rig, sized(shipped_settings, "D50", "100000"), tax=Lots("SPPW", "XDWD"))
    plan, trades = await book.cycle(move)
    assert "it would defer a loss the two-month rule still holds open" in plan.render()
    assert bought(trades) == {}


async def latched(rig: Any) -> None:
    for back in (2, 1):  # the book stood at twice what it is worth now, the market where it is
        at = OPEN - timedelta(days=back)
        await rig.store(
            breaker_repo.record_reading,
            ManagedReading(
                "shadow", at.date(), D(200000), CONID["XDWD"], D(120), is_close=True, recorded_at=at
            ),
        )


async def test_with_its_breakers_latched_the_book_keeps_its_funds_until_they_are_reset(
    rig: Any, shipped_settings: ObliskConfig
) -> None:
    """Sold, they would be cash that earns nothing until the owner's reset (DECISIONS D240)."""
    book = await risk_balance(rig, shipped_settings, "100000")
    await latched(rig)
    before = book.held()
    move = make_rebalancer(rig, sized(shipped_settings, "D50", "100000"))
    plan, trades = await book.cycle(move)
    assert plan.breakers is not None
    assert plan.breakers.hard.status == TRIPPED_STATE
    assert (trades, book.held()) == ([], before)
    assert "buy: the" in plan.render()
    assert "sell: nothing may be bought with its proceeds" in plan.render()
    assert plan.idle is not None
    assert dict(plan.idle.parts)[IdleReason.FROZEN] > 0


async def test_with_its_breakers_latched_the_trend_brake_still_sells(
    rig: Any, shipped_settings: ObliskConfig
) -> None:
    book = await risk_balance(rig, shipped_settings, "100000")
    settings = sized(shipped_settings, "D50", "100000")
    for _ in range(3):
        await book.cycle(make_rebalancer(rig, settings))
    before = book.held()
    assert set(before) == {"SPPW"}
    await latched(rig)
    await month_end_closes(rig, {"SPPW": -0.01, "XDWD": -0.01})
    _, trades = await book.cycle(make_rebalancer(rig, settings, tax=Lots()))
    assert bought(trades) == {}
    assert sold(trades)["SPPW"] / before["SPPW"] == pytest.approx(D("0.75"), abs=D("0.01"))
