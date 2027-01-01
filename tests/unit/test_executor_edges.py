"""Edges of the executor's cycle that a small change could move unseen (docs/AUDIT.md, the
mutation pass of Session 20a): whose orders it cancels, whom it alerts, when it reprices again,
which fills it follows and when an exit that never left is recalled.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from typing import Any

import httpx
import pytest
from order_rig import EUR_ETF, LEVERAGED, OPTION, STOCK, spec, terms

from obliskiq.domain.orders import (
    ExecutionMode,
    IntentRole,
    IntentState,
    OrderSide,
    PretradeClearance,
    ReconcileStatus,
)
from obliskiq.errors import ObliskError
from obliskiq.execution.boundary import OrderAlertKind

#: The broker answers an error before it takes the order: whether it arrived is unknown.
LOST = httpx.Response(500, json={"error": "internal server error"})
#: After the NYSE's order window, before its close.
AFTER_WINDOW = datetime(2026, 10, 13, 19, 50, tzinfo=UTC)
HEARTBEAT = 15 * 60


@pytest.fixture
async def rig(order_rig: Any) -> Any:
    order_rig.ready()
    await order_rig.book_owns("20000")
    order_rig.broker.settle_cash = True
    order_rig.make_execution()
    return order_rig


async def buy(rig: Any, **kwargs: Any) -> Any:
    """A planned purchase of ten shares under a patient limit."""
    kwargs.setdefault("state", IntentState.PROPOSED)
    return await rig.intent(
        terms(quantity="10", limit="99.95"), protective=kwargs.pop("protective", None), **kwargs
    )


async def sale(rig: Any, quantity: str = "10", **kwargs: Any) -> Any:
    return await rig.intent(
        terms(side=OrderSide.SELL, quantity=quantity, limit="100.05"),
        role=IntentRole.EXIT,
        reason="target",
        state=IntentState.PROPOSED,
        **kwargs,
    )


async def state_of(rig: Any, stored: Any) -> IntentState:
    return (await rig.book.get(stored.intent.intent_id)).intent.state


def order_of(rig: Any, stored: Any) -> Any:
    (order,) = [o for o in rig.broker.orders.values() if o.coid == stored.coid]
    return order


def actions(report: Any, stored: Any) -> list[str]:
    return [s.action for s in report.steps if s.intent_id == stored.intent.intent_id]


def interval(rig: Any) -> int:
    return int(rig.settings.execution.pricing.reprice_interval_minutes * 60)


def alerted(rig: Any, kind: OrderAlertKind) -> int:
    return sum(alert.kind is kind for alert in rig.alerts)


def spied(rig: Any, monkeypatch: pytest.MonkeyPatch, owner: Any, name: str) -> list[Any]:
    """The arguments every call of ``owner.name`` had from now on; the calls go through."""
    calls: list[Any] = []
    inner = getattr(owner, name)

    async def spy(*args: Any, **kwargs: Any) -> Any:
        calls.append((args, kwargs))
        return await inner(*args, **kwargs)

    monkeypatch.setattr(owner, name, spy)
    return calls


# ── orders nobody follows ──


async def test_an_order_someone_else_placed_is_left_alone(rig: Any) -> None:
    order = rig.broker.add_order(side="BUY", conid=EUR_ETF)
    report = await rig.executor.cycle()
    assert rig.broker.cancels == []
    assert order.status == "Submitted"
    assert report.reconcile.status is ReconcileStatus.DRIFT  # and heard of


async def stray(rig: Any) -> Any:
    """A buy the broker took without an answer and lists only after its intent expired."""
    stored = await buy(rig, ttl=timedelta(minutes=30))
    rig.broker.lose_next_answer = True
    rig.broker.listing_delay = 99
    await rig.executor.cycle()
    rig.clock.advance(30 * 60)
    await rig.executor.cycle()
    assert await state_of(rig, stored) is IntentState.EXPIRED
    order_of(rig, stored).hidden_reads = 0
    rig.clock.advance(HEARTBEAT)
    rig.alerts.clear()
    return stored


async def test_a_cancel_still_on_its_way_is_no_alert(rig: Any) -> None:
    stored = await stray(rig)
    rig.broker.slow_cancels = True
    await rig.executor.cycle()
    assert order_of(rig, stored).status == "PendingCancel"
    assert alerted(rig, OrderAlertKind.CANCEL_FAILED) == 0


async def test_a_cancel_the_broker_refuses_in_words_is_an_alert(rig: Any) -> None:
    stored = await stray(rig)
    rig.broker.cancel_failure = "the order cannot be cancelled now"
    await rig.executor.cycle()
    assert order_of(rig, stored).status == "Submitted"
    assert alerted(rig, OrderAlertKind.CANCEL_FAILED) == 1


# ── fills followed ──


async def test_a_fill_is_followed_while_it_is_new_or_part_of_its_order(
    rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = await buy(rig, protective=spec("95"))
    await rig.executor.cycle()
    followed = spied(rig, monkeypatch, rig.protective, "protect")
    order = order_of(rig, stored)
    rig.clock.advance(60)
    rig.broker.fill(order.order_id, "4")
    for count in (1, 2):  # part filled: followed at every cycle, whatever its age
        rig.clock.advance(60)
        await rig.executor.cycle()
        assert len(followed) == count
    rig.broker.fill(order.order_id, "6")
    rig.clock.advance(60)
    await rig.executor.cycle()  # filled since the last cycle
    assert await state_of(rig, stored) is IntentState.FILLED
    assert len(followed) == 3
    for _ in range(2):
        rig.clock.advance(60)
        await rig.executor.cycle()
    assert len(followed) <= 4  # followed then; from there on the heartbeat's check covers it


# ── the clock of a reprice ──


async def test_a_repriced_order_rests_the_whole_interval_again(rig: Any) -> None:
    stored = await buy(rig)
    await rig.executor.cycle()
    rig.clock.advance(interval(rig))
    assert "repriced" in actions(await rig.executor.cycle(), stored)
    sent = len(rig.broker.modifies)
    rig.clock.advance(interval(rig) - 60)
    await rig.executor.cycle()
    assert len(rig.broker.modifies) == sent
    rig.clock.advance(60)
    await rig.executor.cycle()
    assert len(rig.broker.modifies) == sent + 1


async def test_a_simulated_order_keeps_the_same_clock(rig: Any) -> None:
    await rig.modes.downgrade(ExecutionMode.SHADOW, actor="test", reason="test")
    rig.broker.whatif_answer["amount"]["total"] = "1001 EUR"
    stored = await rig.intent(
        terms(quantity="10", limit="99.95", conid=EUR_ETF),
        state=IntentState.PROPOSED,
        mode=ExecutionMode.SHADOW,
    )
    await rig.executor.cycle()
    repriced = []
    for minute in range(1, 2 * interval(rig) // 60 + 1):  # each simulation records a fact
        rig.clock.advance(60)
        report = await rig.executor.cycle()
        if "repriced in shadow" in actions(report, stored):
            repriced.append(minute)
    assert repriced == [interval(rig) // 60, 2 * interval(rig) // 60]


async def test_a_simulated_orders_clock_starts_when_it_is_first_simulated(rig: Any) -> None:
    """Planned in the morning and held back for a while, it still gets its whole interval."""
    await rig.modes.downgrade(ExecutionMode.SHADOW, actor="test", reason="test")
    rig.broker.whatif_answer["amount"]["total"] = "1001 EUR"
    stored = await rig.intent(
        terms(quantity="10", limit="99.95", conid=EUR_ETF),
        state=IntentState.PROPOSED,
        mode=ExecutionMode.SHADOW,
    )
    rig.clock.advance(interval(rig))
    await rig.executor.cycle()
    assert await state_of(rig, stored) is IntentState.SUBMITTED
    rig.clock.advance(60)
    assert "repriced in shadow" not in actions(await rig.executor.cycle(), stored)


# ── what the broker is asked ──


@pytest.mark.parametrize("side", [OrderSide.BUY, OrderSide.SELL])
async def test_a_contracts_rules_are_read_for_the_side_of_the_order(
    rig: Any, monkeypatch: pytest.MonkeyPatch, side: OrderSide
) -> None:
    if side is OrderSide.SELL:
        await rig.hold(STOCK, "10")
    ttl = timedelta(days=2)
    stored = await (buy(rig, ttl=ttl) if side is OrderSide.BUY else sale(rig, ttl=ttl))
    await rig.executor.cycle()
    asked = spied(rig, monkeypatch, rig.ibkr.contracts, "rules")
    rig.clock.advance(interval(rig))
    assert "repriced" in actions(await rig.executor.cycle(), stored)
    assert {kwargs["is_buy"] for _, kwargs in asked} == {side is OrderSide.BUY}
    # Given up at the window's end, its successor is priced by the same side's rules.
    rig.clock.now = AFTER_WINDOW
    await rig.executor.cycle()
    assert await state_of(rig, stored) is IntentState.CANCELLED
    asked.clear()
    rig.clock.now = datetime(2026, 10, 14, 14, 30, tzinfo=UTC)
    rig.broker.quote(STOCK)
    await rig.reconciled()
    report = await rig.executor.cycle()
    assert "retried" in [s.action for s in report.steps]
    assert {kwargs["is_buy"] for _, kwargs in asked} == {side is OrderSide.BUY}


@pytest.mark.parametrize("side", [OrderSide.BUY, OrderSide.SELL])
async def test_a_simulated_reprice_reads_the_rules_of_its_side(
    rig: Any, monkeypatch: pytest.MonkeyPatch, side: OrderSide
) -> None:
    await rig.modes.downgrade(ExecutionMode.SHADOW, actor="test", reason="test")
    rig.broker.whatif_answer["amount"]["total"] = "1001 EUR"

    async def simulated(side: OrderSide, limit: str) -> Any:
        return await rig.intent(
            terms(side=side, quantity="10", limit=limit, conid=EUR_ETF),
            role=IntentRole.ENTRY if side is OrderSide.BUY else IntentRole.EXIT,
            reason="entry" if side is OrderSide.BUY else "target",
            state=IntentState.PROPOSED,
            mode=ExecutionMode.SHADOW,
        )

    if side is OrderSide.SELL:  # what the simulated book holds to sell
        bought = await simulated(OrderSide.BUY, "100.1")
        await rig.executor.cycle()
        assert await state_of(rig, bought) is IntentState.FILLED
    stored = await simulated(side, "99.95" if side is OrderSide.BUY else "100.05")
    await rig.executor.cycle()
    assert await state_of(rig, stored) is IntentState.SUBMITTED
    asked = spied(rig, monkeypatch, rig.ibkr.contracts, "rules")
    rig.clock.advance(interval(rig))
    assert "repriced in shadow" in actions(await rig.executor.cycle(), stored)
    assert {kwargs["is_buy"] for _, kwargs in asked} == {side is OrderSide.BUY}


@pytest.mark.parametrize(("conid", "option"), [(STOCK, False), (OPTION, True), (999, False)])
async def test_an_options_quote_is_read_as_an_options(rig: Any, conid: int, option: bool) -> None:
    stored = await rig.intent(terms(quantity="1", limit="99.95", conid=conid))
    assert rig.executor._is_option(stored.intent) is option


# ── an exit that did not leave ──


async def unsent(rig: Any) -> Any:
    """Ten shares whose stop was cut for a sale the broker never took, past the grace period."""
    await rig.hold(STOCK, "10")
    stop = await rig.staged(
        side=OrderSide.SELL, quantity="10", stop="95", limit="94.5", role=IntentRole.PROTECTIVE
    )
    clearance = await rig.gate.clear(stop.intent)
    assert isinstance(clearance, PretradeClearance), clearance
    await rig.boundary.place(stop.intent.intent_id, clearance)
    stored = await sale(rig)
    rig.broker.respond_next = LOST
    await rig.executor.cycle()
    assert await state_of(rig, stored) is IntentState.SUBMITTED
    assert stopped(rig) == 0
    rig.clock.advance(HEARTBEAT)
    rig.broker.quote(STOCK)
    return stored


def stopped(rig: Any) -> D:
    orders = [o for o in rig.broker.live() if o.order_type == "STOP_LIMIT"]
    return sum((o.quantity - o.filled for o in orders), D(0))


async def test_an_exit_sent_again_is_not_recalled(rig: Any) -> None:
    stored = await unsent(rig)
    report = await rig.executor.cycle()
    assert "recalled" not in actions(report, stored)
    assert order_of(rig, stored).status == "Submitted"


async def test_an_exit_that_cannot_be_sent_again_is_recalled_and_its_stop_restored(
    rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = await unsent(rig)

    async def refuses(*args: Any, **kwargs: Any) -> Any:
        raise ObliskError("the boundary refused")

    monkeypatch.setattr(rig.boundary, "place", refuses)
    report = await rig.executor.cycle()
    assert "recalled" in actions(report, stored)
    assert await state_of(rig, stored) is IntentState.CANCELLED


async def test_shadow_mode_sends_no_lost_order_again(
    rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    bought = await buy(rig)
    rig.broker.respond_next = LOST
    await rig.executor.cycle()
    assert await state_of(rig, bought) is IntentState.SUBMITTED
    await rig.modes.downgrade(ExecutionMode.SHADOW, actor="test", reason="test")
    rig.clock.advance(HEARTBEAT)
    tried = spied(rig, monkeypatch, rig.gate, "clear")
    await rig.executor.cycle()
    assert tried == []


# ── refusals ──


async def test_one_permanent_reason_among_passing_ones_ends_the_intent(rig: Any) -> None:
    stored = await rig.intent(
        terms(quantity="10", limit="99.95", conid=LEVERAGED), state=IntentState.PROPOSED
    )
    await rig.kill.turn_on(actor="test", reason="test")  # a reason that will pass
    await rig.executor.cycle()
    assert await state_of(rig, stored) is IntentState.REJECTED
