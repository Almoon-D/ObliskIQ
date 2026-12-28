"""A withdrawal whose window has not opened: its money stays in the reserve, no idea is sized on
it, and cash is invested for it only when that pays (DECISIONS D240).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import AsyncIterator, Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from capital_rig import capital_parts, make_rebalancer
from service_rig import SERVICE_VENUES
from xetra_rig import CONID, OPEN, XETRA, sized, xetra_rig

from obliskiq.calendars.service import Calendars
from obliskiq.capital.idle import IdleReason
from obliskiq.capital.managed import CapitalView
from obliskiq.config import ObliskConfig
from obliskiq.decision.rebalance_core import RebalancePlan
from obliskiq.domain.capital import WithdrawalReservation
from obliskiq.domain.macro import MacroObservation
from obliskiq.domain.orders import ExecutionMode, Fill, IntentState, OrderIntent
from obliskiq.execution.capped_book import CappedBook
from obliskiq.store import capital as capital_repo
from obliskiq.store import orders as order_repo
from obliskiq.store import repos

D = Decimal
SHADOW = ExecutionMode.SHADOW
TODAY = OPEN.date()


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
        settings=sized(shipped_settings, "D50", "20000"),
        calendars=calendars,
        tmp_path=tmp_path,
    ) as built:
        yield built


async def reserve(rig: Any, amount: str, days: int) -> WithdrawalReservation:
    at = rig.clock()
    return await rig.store(
        capital_repo.record_reservation,
        WithdrawalReservation(
            amount=D(amount),
            currency="EUR",
            due_date=at.date() + timedelta(days=days),
            reason="a test withdrawal",
            created_at=at,
            created_by="owner",
            updated_at=at,
        ),
    )


async def overnight(rig: Any, percent: float = 2.7) -> None:
    on = TODAY - timedelta(days=3)
    await rig.store(
        repos.upsert_macro,
        [
            MacroObservation(
                series_id="ESTR",
                source="ecb",
                reference_date=on,
                release_date=on + timedelta(days=1),
                value=percent,
                frequency="daily",
                units="%",
                collected_at=datetime(2026, 10, 25, tzinfo=UTC),
            )
        ],
    )


async def cycle(rig: Any) -> RebalancePlan:
    """One cycle of the core, its trades filled at the quoted price."""
    rebalancer = make_rebalancer(rig)
    plan = await rebalancer.survey(SHADOW)
    assert plan.blocked is None, plan.blocked
    for intent in await rebalancer.apply(plan):
        await filled(rig, intent)
    await rig.reconciled()
    return plan


async def filled(rig: Any, intent: OrderIntent) -> None:
    stored = await rig.book.get(intent.intent_id)
    for step in (IntentState.APPROVED, IntentState.STAGED, IntentState.SUBMITTED):
        await rig.book.advance(intent.intent_id, step, "test")
    assert intent.terms.quantity is not None
    fill = Fill(
        execution_id=f"shadow-{stored.coid}",
        coid=stored.coid,
        conid=intent.conid,
        side=intent.terms.side,
        quantity=intent.terms.quantity,
        price=D(XETRA[intent.conid][1]),
        commission=D(3),
        executed_at=rig.clock(),
        simulated=True,
    )
    await rig.store(order_repo.upsert_fills, [fill])
    await rig.book.advance(intent.intent_id, IntentState.FILLED, "simulated")


async def view(rig: Any) -> CapitalView:
    found = await capital_parts(rig).capital.read(SHADOW)
    assert isinstance(found, CapitalView)
    return found


async def test_the_reserve_keeps_the_money_and_no_idea_may_use_it(rig: Any) -> None:
    await cycle(rig)
    before = await cycle(rig)
    assert before.trades == []
    await reserve(rig, "5000", 60)
    found = await view(rig)
    assert (found.reserved, found.waiting, found.due, found.unfunded) == (5000, 5000, 0, 0)
    assert found.investable == found.managed - 5000  # what ideas are sized on
    after = await cycle(rig)
    assert after.trades == []  # nothing is sold for it, and the budget keeps it
    assert after.core_capital is not None
    assert after.core_capital == found.investable * D("0.99") + 5000


async def test_no_sale_starts_before_the_window_opens(rig: Any) -> None:
    await cycle(rig)
    await reserve(rig, "5000", 60)
    parts = capital_parts(rig)
    plan = await parts.planner.survey(SHADOW)
    ((sale,),) = [line.sales for line in plan.lines]
    opens = TODAY + timedelta(days=60 - rig.settings.capital.reservations.raise_days)
    assert (sale.symbol, sale.start >= opens, sale.today_units) == ("SPPW", True, 0)
    assert sale.start <= sale.last_safe
    assert f"stays invested until {opens.isoformat()}" in sale.reason
    assert plan.lines[0].status == "planned"
    assert (await parts.planner.apply(plan)).intents == []


async def test_once_its_window_opens_the_money_is_raised_and_the_core_sells_nothing_else(
    rig: Any,
) -> None:
    await cycle(rig)
    days = rig.settings.capital.reservations.raise_days
    await reserve(rig, "5000", days + 1)
    assert (await view(rig)).waiting == 5000
    rig.clock.now += timedelta(days=1)
    await rig.reconciled()
    found = await view(rig)
    assert (found.waiting, found.due) == (0, 5000)
    assert found.unfunded > 4000
    parts = capital_parts(rig)
    plan = await parts.planner.survey(SHADOW)
    assert [sale.today_units > 0 for sale in plan.lines[0].sales] == [True]
    core = await make_rebalancer(rig).survey(SHADOW)
    assert core.trades == []
    assert "a withdrawal being raised is not yet covered" in core.render()


async def test_far_from_its_window_the_cash_is_invested(rig: Any) -> None:
    await overnight(rig)
    await reserve(rig, "5000", 120)
    plan = await cycle(rig)
    assert plan.core_capital is not None
    bought = sum(trade.notional for trade in plan.trades)
    assert bought > plan.core_capital - 100
    assert plan.idle is not None
    assert IdleReason.WITHDRAWAL not in dict(plan.idle.parts)


async def test_near_its_window_the_cash_waits_because_two_commissions_cost_more(rig: Any) -> None:
    await overnight(rig)
    days = rig.settings.capital.reservations.raise_days
    await reserve(rig, "5000", days + 5)
    plan = await cycle(rig)
    bought = sum(trade.notional for trade in plan.trades)
    assert 14000 < bought < 15000
    assert plan.idle is not None
    assert dict(plan.idle.parts)[IdleReason.WITHDRAWAL] == 5000
    assert "withdrawal 5000.00" in plan.render()


@pytest.mark.parametrize("blind", ["no rate", "no price", "no cost"])
async def test_without_a_rate_a_price_or_a_cost_the_cash_waits(
    rig: Any, blind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if blind != "no rate":
        await overnight(rig)
    if blind == "no price":
        rig.broker.quotes.pop(CONID["XEON"])
    rebalancer = make_rebalancer(rig)
    if blind == "no cost":
        monkeypatch.setattr(rebalancer, "_leg_cost", lambda *_args: None)
    await reserve(rig, "5000", 120)
    plan = await rebalancer.survey(SHADOW)
    assert plan.spendable == 20000 - 5000 - rig.settings.execution.pretrade.cash_floor


async def test_the_gate_lets_the_core_invest_a_waiting_withdrawal_and_not_one_being_raised(
    rig: Any,
) -> None:
    days = rig.settings.capital.reservations.raise_days
    await reserve(rig, "5000", days + 1)
    book = CappedBook(rig.settings, directory=rig.directory)
    for later, spendable in ((0, 20000), (1, 15000)):
        found = await rig.store(
            book.spendable, SHADOW, {"EUR": D(1)}, as_of=TODAY + timedelta(days=later)
        )
        assert found == spendable
