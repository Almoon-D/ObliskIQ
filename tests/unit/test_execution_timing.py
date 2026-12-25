"""When an order may go, and how far its price may follow the market (DECISIONS D228): a stop is
placed until the session closes, a gapped stop is judged in the order window alone and never rests
unheard of, an entry never pays more than its idea allows, and what a lagging trade list hides is
not bought twice.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from order_rig import STOCK, spec, terms

from obliskiq.calendars.incidents import IncidentBook
from obliskiq.domain.calendar import Incident, IncidentScope, IncidentSource
from obliskiq.domain.orders import (
    ClearanceAction,
    ExecutionMode,
    IntentRole,
    IntentState,
    OrderSide,
    StopLimitPrice,
    StopResizeState,
)
from obliskiq.execution.boundary import OrderAlertKind
from obliskiq.execution.pretrade import PretradeRefusal
from obliskiq.store import orders as repo

DAY = datetime(2026, 10, 13, tzinfo=UTC)  # New York: open 13:30, orders 14:00 to 19:45, close 20:00
#: The last heartbeat whose next reprice would still fall inside the order window, and the one
#: after it, which starts once the window has ended.
LAST_BEAT = DAY.replace(hour=19, minute=39, second=50)
AFTER_WINDOW = DAY.replace(hour=19, minute=45, second=10)
CLOSING_AUCTION = DAY.replace(hour=19, minute=52)
AFTER_CLOSE = DAY.replace(hour=20, minute=5)
PRE_MARKET = (DAY + timedelta(days=1)).replace(hour=12)
FIRST_MINUTES = (DAY + timedelta(days=1)).replace(hour=13, minute=40)
IN_WINDOW = (DAY + timedelta(days=1)).replace(hour=14, minute=5)


@pytest.fixture
async def rig(order_rig: Any) -> Any:
    order_rig.ready()
    await order_rig.book_owns("20000")  # the account's dollars, so that no buy needs a conversion
    order_rig.broker.settle_cash = True
    order_rig.make_execution()
    return order_rig


async def entry(rig: Any, *, stop: str | None = "95", cap: str | None = None) -> Any:
    """A proposed entry of ten shares, with its stop and the most its idea may pay."""
    return await rig.intent(
        terms(quantity="10", limit="99.95"),
        role=IntentRole.ENTRY,
        reason="entry",
        state=IntentState.PROPOSED,
        protective=None if stop is None else spec(stop, Decimal("0.02")),
        ttl=timedelta(hours=8),
        price_cap=None if cap is None else Decimal(cap),
    )


async def held(rig: Any) -> Any:
    """Ten shares bought and protected at 95: the resting stop."""
    stored = await entry(rig)
    await rig.executor.cycle()
    rig.broker.fill(order_of(rig, stored).order_id, price="99.95")
    await rig.executor.cycle()
    (stop,) = stops(rig)
    rig.alerts.clear()
    return stop


def order_of(rig: Any, stored: Any) -> Any:
    (order,) = [o for o in rig.broker.orders.values() if o.coid == stored.coid]
    return order


def stops(rig: Any) -> list[Any]:
    return [o for o in rig.broker.live() if o.side == "SELL" and o.order_type == "STOP_LIMIT"]


def falls_to(rig: Any, bid: str) -> None:
    ask = Decimal(bid) + Decimal("0.2")
    rig.broker.quote(STOCK, bid=bid, ask=str(ask), last=bid)


def gapped(rig: Any) -> list[Any]:
    return [a for a in rig.alerts if a.kind is OrderAlertKind.STOP_GAPPED]


# ── a stop is placed until the session closes ──


@pytest.mark.parametrize("seen", [AFTER_WINDOW, CLOSING_AUCTION])
async def test_an_entry_filled_as_the_window_ends_is_protected_before_the_close(
    rig: Any, seen: datetime
) -> None:
    rig.clock.now = LAST_BEAT - timedelta(minutes=5)
    await rig.reconciled()
    stored = await entry(rig)
    await rig.executor.cycle()
    rig.clock.now = LAST_BEAT
    await rig.executor.cycle()
    rig.clock.now = LAST_BEAT + timedelta(minutes=3)
    rig.broker.fill(order_of(rig, stored).order_id, price="99.95")
    rig.clock.now = seen
    await rig.executor.cycle()
    assert [s.quantity for s in stops(rig)] == [Decimal(10)]
    assert rig.alerts == []


async def test_an_exit_unfilled_as_the_window_ends_gives_its_stop_back_before_the_close(
    rig: Any,
) -> None:
    await rig.hold(STOCK, "10")
    stop = await rig.staged(
        side=OrderSide.SELL, stop="95", limit="94.5", role=IntentRole.PROTECTIVE
    )
    await rig.boundary.place(stop.intent.intent_id, await rig.gate.clear(stop.intent))
    leaving = await rig.intent(
        terms(side=OrderSide.SELL, quantity="10", limit="100.05"),
        role=IntentRole.EXIT,
        reason="target",
        state=IntentState.PROPOSED,
    )
    rig.clock.now = LAST_BEAT
    await rig.executor.cycle()
    assert stops(rig) == []  # the exit works for the whole position
    rig.clock.now = AFTER_WINDOW
    await rig.executor.cycle()
    assert [s.quantity for s in stops(rig)] == [Decimal(10)]
    (resize,) = await rig.store(repo.stop_resizes_for_exit, leaving.intent.intent_id)
    assert resize.state is StopResizeState.RESTORED
    assert rig.alerts == []


@pytest.mark.parametrize("at", [AFTER_CLOSE, PRE_MARKET])
async def test_a_stop_is_not_placed_while_the_venue_is_closed(rig: Any, at: datetime) -> None:
    await rig.hold(STOCK, "10")
    stop = await rig.staged(
        side=OrderSide.SELL,
        stop="95",
        limit="94.5",
        role=IntentRole.PROTECTIVE,
        ttl=timedelta(days=2),
    )
    rig.clock.now = at
    refused = await rig.gate.clear(stop.intent)
    assert isinstance(refused, PretradeRefusal)
    assert refused.codes == ("venue_not_tradable",)
    rig.clock.now = FIRST_MINUTES
    assert not isinstance(await rig.gate.clear(stop.intent), PretradeRefusal)


async def test_an_exit_still_waits_for_the_order_window(rig: Any) -> None:
    await rig.hold(STOCK, "10")
    sale = await rig.staged(side=OrderSide.SELL, limit="100.05", ttl=timedelta(days=2))
    rig.clock.now = FIRST_MINUTES
    refused = await rig.gate.clear(sale.intent)
    assert isinstance(refused, PretradeRefusal)
    assert refused.codes == ("venue_not_tradable",)


# ── a gapped stop ──


@pytest.mark.parametrize("at", [PRE_MARKET, FIRST_MINUTES])
async def test_a_price_below_the_stop_outside_the_window_is_no_gapped_stop(
    rig: Any, at: datetime
) -> None:
    stop = await held(rig)
    before = stop.price
    rig.clock.now = at
    falls_to(rig, "90")
    await rig.executor.cycle()
    assert (gapped(rig), stop.price) == ([], before)
    rig.clock.now = IN_WINDOW
    falls_to(rig, "90")
    await rig.executor.cycle()
    assert stop.price < before


async def test_a_gapped_stop_whose_venue_is_halted_is_still_heard_of(
    rig: Any, build_calendars: Any
) -> None:
    await held(rig)
    halt = Incident(
        incident_id="nyse-halt",
        origin="manual-incidents.yaml",
        source=IncidentSource.MANUAL,
        scope=IncidentScope.VENUE,
        venue="XNYS",
        conid=None,
        start=IN_WINDOW - timedelta(minutes=10),
        expected_end=IN_WINDOW + timedelta(hours=1),
        reason="exchange-wide halt",
    )
    rig.make_gate(calendars=build_calendars(("XNYS", "XETR"), incidents=IncidentBook((halt,))))
    rig.make_execution()
    rig.clock.now = IN_WINDOW
    falls_to(rig, "90")
    await rig.protective.reprice_gaps()
    (alert,) = gapped(rig)
    assert "exchange-wide halt" in alert.detail


async def test_a_triggered_stop_is_resized_outside_the_window_but_not_repriced(rig: Any) -> None:
    stop = await held(rig)
    (stored,) = [
        s
        for s in await rig.store(repo.intents_for_conid, STOCK)
        if s.intent.role is IntentRole.PROTECTIVE
    ]
    rig.clock.now = FIRST_MINUTES
    falls_to(rig, "93")

    async def asked(**changes: Any) -> Any:
        return await rig.gate.clear(
            stored.intent,
            action=ClearanceAction.MODIFY,
            order_id=stop.order_id,
            terms=stored.intent.terms.model_copy(update=changes),
        )

    assert not isinstance(await asked(quantity=Decimal(6)), PretradeRefusal)
    lower = StopLimitPrice(stop=Decimal(95), limit=Decimal("93"))
    refused = await asked(price=lower)
    assert isinstance(refused, PretradeRefusal)
    assert refused.codes == ("venue_not_tradable",)
    rig.clock.now = IN_WINDOW
    falls_to(rig, "93")
    assert not isinstance(await asked(price=lower), PretradeRefusal)


async def test_a_gap_deeper_than_every_reprice_is_alerted(rig: Any) -> None:
    stop = await held(rig)
    gap = rig.settings.execution.protective.gap
    for _ in range(gap.max_steps):
        rig.clock.advance(gap.step_interval_minutes * 60)
        falls_to(rig, "80")
        await rig.protective.reprice_gaps()
    assert gapped(rig) == []
    rests_at = stop.price
    assert rests_at > Decimal(80)
    rig.clock.advance(gap.step_interval_minutes * 60)
    falls_to(rig, "80")
    assert await rig.protective.reprice_gaps() == []
    (alert,) = gapped(rig)
    assert f"all {gap.max_steps} reprices are spent" in alert.detail
    assert alert.case == "spent"
    assert stop.price == rests_at


async def test_a_stop_on_an_undescribed_or_unmapped_instrument_is_not_between_windows(
    rig: Any,
) -> None:
    rig.clock.now = PRE_MARKET
    assert rig.gate.between_windows(STOCK)
    described = rig.directory.instruments[STOCK]
    rig.directory.instruments[STOCK] = described.model_copy(update={"listing_exchange": "NOWHERE"})
    assert not rig.gate.between_windows(STOCK)
    del rig.directory.instruments[STOCK]
    assert not rig.gate.between_windows(STOCK)


# ── what the idea may pay ──


async def test_an_entry_is_never_repriced_above_what_its_idea_may_pay(rig: Any) -> None:
    stored = await entry(rig, cap="100.07")
    await rig.executor.cycle()
    order = order_of(rig, stored)
    for _ in range(4):
        rig.clock.advance(rig.settings.execution.pricing.reprice_interval_minutes * 60)
        rig.broker.quote(STOCK, bid="100.4", ask="100.6", last="100.5")
        await rig.executor.cycle()
    assert order.price == Decimal("100.07")
    assert order.status == "Submitted"  # it rests at the cap: the market may come back to it


async def test_the_order_that_follows_keeps_the_cap(rig: Any) -> None:
    await entry(rig, cap="100.07")
    interval = rig.settings.execution.pricing.reprice_interval_minutes * 60
    for _ in range(3):
        rig.clock.advance(interval)
        await rig.executor.cycle()
    rig.clock.advance(interval)
    rig.broker.quote(STOCK, bid="100.4", ask="100.6", last="100.5")
    for _ in range(2):
        report = await rig.executor.cycle()
        rig.clock.advance(interval)
    (retried,) = [s for s in report.steps if s.action == "retried"]
    successor = (await rig.book.get(retried.intent_id)).intent
    assert successor.price_cap == Decimal("100.07")
    assert successor.terms.price.limit == Decimal("100.07")


async def test_a_shadow_entry_keeps_to_its_cap_too(rig: Any) -> None:
    await rig.modes.downgrade(ExecutionMode.SHADOW, actor="test", reason="test")
    stored = await rig.intent(
        terms(quantity="10", limit="99.95"),
        state=IntentState.PROPOSED,
        mode=ExecutionMode.SHADOW,
        price_cap=Decimal("100.07"),
    )
    for _ in range(4):
        rig.broker.quote(STOCK, bid="100.4", ask="100.6", last="100.5")
        await rig.executor.cycle()
        rig.clock.advance(rig.settings.execution.pricing.reprice_interval_minutes * 60)
    kept = (await rig.book.get(stored.intent.intent_id)).intent
    assert kept.state is IntentState.SUBMITTED
    assert kept.terms.price.limit == Decimal("100.07")


# ── what already traded ──


async def test_what_fills_as_the_cancel_crosses_it_is_not_bought_again(
    rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cycle read the trades before it gave the order up, so only the order's own status,
    read back after the cancel, knows of the four shares."""
    await entry(rig, stop=None)
    await rig.executor.cycle()
    interval = rig.settings.execution.pricing.reprice_interval_minutes * 60
    for _ in range(rig.settings.execution.pricing.max_reprices):
        rig.clock.advance(interval)
        await rig.executor.cycle()
    cancel = rig.boundary.cancel

    async def crossed(order_id: str) -> Any:
        rig.broker.fill(order_id, "4", price="99.95")
        return await cancel(order_id)

    monkeypatch.setattr(rig.boundary, "cancel", crossed)
    rig.clock.advance(interval)
    report = await rig.executor.cycle()
    (retried,) = [s for s in report.steps if s.action == "retried"]
    assert (await rig.book.get(retried.intent_id)).intent.terms.quantity == Decimal(6)
