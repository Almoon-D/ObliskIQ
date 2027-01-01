"""What can change while an order waits (docs/AUDIT.md, the table of Session 20a).

An order waits in six places: planned, staged, sent without an answer, resting at the broker,
filled in part, and being cancelled. Meanwhile a brake can trip, the book can run out of cash, the
mode can be lowered, the kill switch can be turned on and the quote can expire. Each pair is one
test here, for a buy and for a sale. A buy never goes out nor stays against the change; a sale
always leaves the position whole: what the sale does not sell, a stop covers.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from typing import Any, Final

import httpx
import pytest
from order_rig import STOCK, spec, terms

from obliskiq.domain.orders import (
    ExecutionMode,
    IntentRole,
    IntentState,
    OrderSide,
    PretradeClearance,
    ReconcileStatus,
)
from obliskiq.execution.boundary import OrderAlertKind
from obliskiq.store import breakers as breaker_repo
from obliskiq.store.breakers import ManagedReading

#: Inside the session, after the order window of execution.yaml has ended.
AFTER_WINDOW: Final = datetime(2026, 10, 13, 19, 50, tzinfo=UTC)
LOST: Final = httpx.Response(503, json={"error": "service unavailable"})
#: One heartbeat, past the grace period and the reprice interval.
HEARTBEAT: Final = 301
HELD: Final = D(10)

STATES: Final = ("planned", "staged", "sent", "resting", "part-filled", "cancelling")


@pytest.fixture
async def rig(order_rig: Any) -> Any:
    """Ten shares of a stock under a stop, in an account and a book with plenty of cash."""
    order_rig.ready()
    await order_rig.book_owns("20000")
    order_rig.broker.settle_cash = True
    order_rig.make_execution()
    return order_rig


# ── what the broker holds ──


def sells(rig: Any, kind: str) -> D:
    """What the working sells of ``kind`` may still sell."""
    orders = [o for o in rig.broker.live() if o.side == "SELL" and o.order_type == kind]
    return sum((o.quantity - o.filled for o in orders), D(0))


def stopped(rig: Any) -> D:
    return sells(rig, "STOP_LIMIT")


def held(rig: Any) -> D:
    return D(rig.broker.positions.get(STOCK, (D(0), "USD"))[0])


def order_of(rig: Any, stored: Any) -> Any:
    """The intent's order at the broker; ``None`` when none arrived."""
    found = [o for o in rig.broker.orders.values() if o.coid == stored.coid]
    assert len(found) <= 1, "an intent never has two orders"
    return found[0] if found else None


async def state_of(rig: Any, stored: Any) -> IntentState:
    return (await rig.book.get(stored.intent.intent_id)).intent.state


async def protected(rig: Any) -> Any:
    """Ten shares held and their stop resting at the broker."""
    await rig.hold(STOCK, str(HELD))
    stop = await rig.staged(
        side=OrderSide.SELL,
        quantity=str(HELD),
        stop="95",
        limit="94.5",
        role=IntentRole.PROTECTIVE,
    )
    clearance = await rig.gate.clear(stop.intent)
    assert isinstance(clearance, PretradeClearance), clearance
    await rig.boundary.place(stop.intent.intent_id, clearance)
    return stop


# ── what changes meanwhile ──


async def nothing(rig: Any) -> None:
    """The control: what the order does when nothing changes."""


async def brake(rig: Any) -> None:
    for lag, value in ((1, "1250"), (0, "1000")):  # 20 % in a day: past the month's 15 %
        at = rig.clock() - timedelta(days=lag)
        await rig.store(
            breaker_repo.record_reading,
            ManagedReading("broker", at.date(), D(value), 1, D(100), True, at),
        )


async def cash(rig: Any) -> None:
    await rig.book_owns("-200000")


async def mode(rig: Any) -> None:
    await rig.modes.downgrade(ExecutionMode.SHADOW, actor="test", reason="test")


async def kill(rig: Any) -> None:
    await rig.kill.turn_on(actor="test", reason="test")
    await rig.kill.sweep(rig.client)  # the service sweeps every few seconds while it is on


async def quote(rig: Any) -> None:
    old = rig.clock() - timedelta(hours=1)
    rig.broker.quote(STOCK, updated_ms=int(old.timestamp() * 1000))


type Change = Callable[[Any], Awaitable[None]]
CHANGES: Final[dict[str, Change]] = {
    change.__name__: change for change in (brake, cash, mode, kill, quote)
}


# ── where an order waits ──


async def waiting(rig: Any, stored: Any, state: str) -> None:
    """Bring ``stored``, a planned intent, to where it waits in ``state``."""
    intent_id = stored.intent.intent_id
    if state == "planned":
        return
    if state == "staged":
        for step in (IntentState.APPROVED, IntentState.STAGED):
            await rig.book.advance(intent_id, step, "test")
        return
    if state == "sent":
        rig.broker.respond_next = LOST
        await rig.executor.cycle()
        assert await state_of(rig, stored) is IntentState.SUBMITTED
        assert order_of(rig, stored) is None
        return
    await rig.executor.cycle()
    order = order_of(rig, stored)
    assert order is not None
    assert order.status == "Submitted"
    if state == "part-filled":
        rig.clock.advance(1)  # not in the very second the cycle read the positions
        rig.broker.fill(order.order_id, "4", price=str(order.price))
    if state == "cancelling":
        rig.broker.slow_cancels = True
        await rig.boundary.cancel(order.order_id)
        assert order.status == "PendingCancel"


async def planned_buy(rig: Any) -> Any:
    return await rig.intent(
        terms(quantity="10", limit="99.95"), state=IntentState.PROPOSED, protective=spec("95")
    )


async def planned_sale(rig: Any, ttl: timedelta = timedelta(hours=6)) -> Any:
    return await rig.intent(
        terms(side=OrderSide.SELL, quantity=str(HELD), limit="100.05"),
        role=IntentRole.EXIT,
        reason="target",
        state=IntentState.PROPOSED,
        ttl=ttl,
    )


# ── the table ──

#: What a waiting buy does under each change: ``waits`` unsent, ``rests`` untouched at the broker
#: or is ``cancelled`` there.
BUY: Final[dict[str, dict[str, str]]] = {
    "planned": dict.fromkeys(CHANGES, "waits"),
    "staged": dict.fromkeys(CHANGES, "waits"),
    "sent": dict.fromkeys(CHANGES, "waits"),
    "resting": dict.fromkeys(CHANGES, "cancelled") | {"cash": "rests", "quote": "rests"},
    "part-filled": dict.fromkeys(CHANGES, "cancelled") | {"cash": "rests", "quote": "rests"},
    "cancelling": dict.fromkeys(CHANGES, "cancelled"),
}


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("state", STATES)
async def test_a_buy_waits_while_something_changes(rig: Any, state: str, change: str) -> None:
    buy = await planned_buy(rig)
    await waiting(rig, buy, state)
    before = order_of(rig, buy)
    resting_at = None if before is None else before.price
    rig.clock.advance(HEARTBEAT)
    await rig.assign(STOCK)
    await CHANGES[change](rig)
    sent = len(rig.broker.placements)

    await rig.executor.cycle()

    rig.broker.finish_cancels()
    order = order_of(rig, buy)
    expected = BUY[state][change]
    if expected == "waits":
        assert order is None
    elif expected == "rests":
        assert order.status == "Submitted"
        assert order.price == resting_at
    else:
        assert order.status == "Cancelled"
    stops = [body for body in rig.broker.placements[sent:] if body["side"] == "SELL"]
    assert len(rig.broker.placements) - sent == len(stops), "a buy went out against the change"
    if state == "part-filled" and change != "quote":
        assert (held(rig), stopped(rig)) == (D(4), D(4))  # what filled is kept and protected

    # And it stays so: the next heartbeat sends no buy in its place.
    rig.clock.advance(HEARTBEAT)
    if change == "quote":
        await quote(rig)
    await rig.executor.cycle()
    assert [b for b in rig.broker.placements[sent:] if b["side"] == "BUY"] == []


#: What a waiting sale does under each change: it ``goes`` on (sent, or repriced where it rests),
#: ``waits`` unsent with the stop whole, or ``rests`` as it was. ``bare``: its stop was cut while
#: there was a quote and nothing is sent without one, a stop included, so the owner is told and the
#: stop comes back with the quote.
SALE: Final[dict[str, dict[str, str]]] = {
    "planned": dict.fromkeys(CHANGES, "goes") | {"mode": "waits", "quote": "waits"},
    "staged": dict.fromkeys(CHANGES, "goes") | {"mode": "waits", "quote": "waits"},
    "sent": dict.fromkeys(CHANGES, "goes") | {"mode": "waits", "quote": "bare"},
    "resting": dict.fromkeys(CHANGES, "goes") | {"mode": "rests", "quote": "rests"},
    "part-filled": dict.fromkeys(CHANGES, "goes") | {"mode": "rests", "quote": "rests"},
    "cancelling": dict.fromkeys(CHANGES, "waits") | {"quote": "bare"},
}


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("state", STATES)
async def test_a_sale_waits_while_something_changes(rig: Any, state: str, change: str) -> None:
    await protected(rig)
    sale = await planned_sale(rig)
    await waiting(rig, sale, state)
    if state == "part-filled":
        await rig.executor.cycle()  # the fill is recorded: its reprice clock starts again
    before = order_of(rig, sale)
    resting_at = None if before is None else before.price
    rig.clock.advance(HEARTBEAT)
    await CHANGES[change](rig)

    await rig.executor.cycle()

    if state == "cancelling":  # until the cancel is final the sale may still fill
        assert stopped(rig) == 0
        rig.broker.finish_cancels()
        rig.clock.advance(HEARTBEAT)
        if change == "quote":
            await quote(rig)
        await rig.executor.cycle()
    order = order_of(rig, sale)
    expected = SALE[state][change]
    if expected == "bare":
        assert stopped(rig) == 0
        kinds = {alert.kind for alert in rig.alerts}
        assert {OrderAlertKind.RESTORE_FAILED, OrderAlertKind.STOP_MISSING} <= kinds
        rig.broker.quote(STOCK)
        rig.clock.advance(HEARTBEAT)
        await rig.coordinator.settle()
        expected = "waits"
    if expected == "waits":
        assert order is None or order.status == "Cancelled"
        assert stopped(rig) == held(rig) == HELD
    elif expected == "rests":
        assert order.status == "Submitted"
        assert order.price == resting_at
    else:
        assert order.status == "Submitted"
        assert resting_at is None or order.price < resting_at
    assert stopped(rig) + sells(rig, "LMT") == held(rig)


@pytest.mark.parametrize("change", CHANGES)
async def test_a_resting_stop_outlives_every_change(rig: Any, change: str) -> None:
    await protected(rig)
    await rig.executor.cycle()
    rig.clock.advance(HEARTBEAT)
    await CHANGES[change](rig)
    await rig.executor.cycle()
    assert stopped(rig) == held(rig) == HELD
    assert rig.broker.cancels == []
    assert rig.broker.modifies == []


# ── one reading of the positions ──


@pytest.mark.parametrize("reading", ["same second", "late", "empty"])
async def test_one_reading_that_misses_a_fill_does_not_leave_it_without_a_stop(
    rig: Any, reading: str
) -> None:
    """IBKR's portfolio is a cache. A reading in the very second of a purchase, one that does not
    show it yet or an empty one is corrected by the next: the stop goes out with it, and is not
    refused as a short for the days the window of trades lasts."""
    await rig.executor.cycle()
    rig.clock.advance(HEARTBEAT)
    buy = await planned_buy(rig)
    await rig.executor.cycle()
    order = order_of(rig, buy)
    if reading != "same second":
        rig.clock.advance(1)
    rig.broker.fill(order.order_id, price="99.95")
    shown, rig.broker.positions = rig.broker.positions, {}
    if reading == "same second":
        rig.broker.positions = shown
    if reading == "empty":
        rig.broker.positions = shown
        rig.clock.advance(HEARTBEAT)
        await rig.reconciler.run()
        rig.broker.positions = {}
    rig.clock.advance(1)
    await rig.executor.cycle()
    rig.broker.positions = shown
    rig.clock.advance(HEARTBEAT)
    await rig.executor.cycle()
    assert stopped(rig) == held(rig) == HELD


@pytest.mark.parametrize("sold", [False, True])
async def test_a_position_that_reads_smaller_keeps_its_stop_until_read_so_again(
    rig: Any, sold: bool
) -> None:
    """One empty answer must not take the stop away; a sale on record cuts it at once, and so does
    a second reading."""
    await protected(rig)
    await rig.executor.cycle()
    rig.clock.advance(HEARTBEAT)
    shown, rig.broker.positions = rig.broker.positions, {}
    if sold:  # the owner's own, in IBKR's application
        foreign = rig.broker.add_order(side="SELL")
        rig.broker.positions = shown
        rig.broker.trade_clock = lambda: rig.clock.now - timedelta(seconds=2)
        rig.broker.fill(foreign.order_id)
    report = await rig.executor.cycle()
    [outcome] = report.protective
    assert (outcome.action, stopped(rig)) == (("resized down", 0) if sold else ("waiting", HELD))
    if not sold:
        assert "10.0 expected: the stops wait for a second reading" in outcome.detail
        rig.clock.advance(HEARTBEAT)
        await rig.executor.cycle()
        assert stopped(rig) == 0


async def test_a_sale_a_reading_had_not_shown_yet_explains_the_next_one(rig: Any) -> None:
    await protected(rig)
    foreign = rig.broker.add_order(side="SELL", quantity="4")
    shown = dict(rig.broker.positions)
    rig.broker.fill(foreign.order_id)
    now, rig.broker.positions = rig.broker.positions, shown
    rig.clock.advance(1)
    await rig.reconciler.run()  # the trade is listed, the position does not show it
    rig.broker.positions = now
    rig.clock.advance(HEARTBEAT)
    report = await rig.executor.cycle()
    assert [o.action for o in report.protective] == ["resized down"]
    assert stopped(rig) == held(rig) == D(6)


# ── a sale that never reached the broker ──


async def unsent_sale(rig: Any, ttl: timedelta = timedelta(hours=6)) -> Any:
    """A sale whose stop was cut and whose sending IBKR answered with a failure."""
    await protected(rig)
    sale = await planned_sale(rig, ttl)
    await waiting(rig, sale, "sent")
    assert stopped(rig) == 0
    return sale


async def test_a_sale_that_never_left_gives_its_stop_back_when_the_window_ends(rig: Any) -> None:
    sale = await unsent_sale(rig)
    rig.clock.now = AFTER_WINDOW
    report = await rig.executor.cycle()
    assert await state_of(rig, sale) is IntentState.CANCELLED
    assert stopped(rig) == HELD
    assert "recalled" in [step.action for step in report.steps]
    # Its successor goes out at the next window, and no stop was ever doubled.
    rig.clock.now = datetime(2026, 10, 14, 14, 0, tzinfo=UTC)
    await rig.reconciled()
    await rig.executor.cycle()
    assert sells(rig, "LMT") + stopped(rig) == held(rig) == HELD


@pytest.mark.parametrize("found", [False, True])
async def test_a_sale_that_may_have_left_is_not_recalled(rig: Any, found: bool) -> None:
    sale = await unsent_sale(rig)
    rig.clock.now = AFTER_WINDOW
    if found:  # it did arrive: IBKR lists it only now
        rig.broker.add_order(side="SELL", coid=sale.coid).hidden_reads = 1
    else:
        rig.broker.snapshot = False  # a list that is not whole proves nothing
    await rig.executor.cycle()
    assert await state_of(rig, sale) is (IntentState.WORKING if found else IntentState.SUBMITTED)
    assert stopped(rig) == 0


# ── an order whose intent ended ──


async def lost_buy(rig: Any, *, hidden: int = 99) -> Any:
    """A buy IBKR took, whose answer was lost and which it does not list yet, past its expiry."""
    buy = await rig.intent(
        terms(quantity="10", limit="99.95"),
        state=IntentState.PROPOSED,
        protective=spec("95"),
        ttl=timedelta(minutes=30),
    )
    rig.broker.lose_next_answer = True
    rig.broker.listing_delay = hidden
    await rig.executor.cycle()
    assert await state_of(rig, buy) is IntentState.SUBMITTED
    rig.clock.advance(30 * 60)
    return buy


async def test_an_order_listed_after_its_intent_expired_is_cancelled(rig: Any) -> None:
    buy = await lost_buy(rig)
    await rig.executor.cycle()
    assert await state_of(rig, buy) is IntentState.EXPIRED
    order_of(rig, buy).hidden_reads = 0
    await rig.executor.cycle()  # within the grace period IBKR may only be slow to show its end
    assert order_of(rig, buy).status == "Submitted"
    rig.clock.advance(HEARTBEAT)
    report = await rig.executor.cycle()
    assert order_of(rig, buy).status == "Cancelled"
    assert report.reconcile.status is ReconcileStatus.GREEN


async def test_an_order_that_outlives_its_intent_is_drift_and_heard_of(rig: Any) -> None:
    buy = await lost_buy(rig)
    await rig.executor.cycle()
    order_of(rig, buy).hidden_reads = 0
    rig.broker.cancel_failure = "503"
    rig.clock.advance(HEARTBEAT)
    rig.alerts.clear()
    report = await rig.executor.cycle()
    assert report.reconcile.status is ReconcileStatus.DRIFT
    assert "order_outlives_intent" in [f.kind for f in report.reconcile.findings]
    assert OrderAlertKind.CANCEL_FAILED in [alert.kind for alert in rig.alerts]


@pytest.mark.parametrize("unread", ["partial", "unavailable"])
async def test_an_intent_does_not_expire_on_a_list_nobody_read(rig: Any, unread: str) -> None:
    buy = await lost_buy(rig)
    if unread == "partial":
        rig.broker.snapshot = False
    else:
        rig.broker.unavailable = {"orders"}
    report = await rig.executor.cycle()
    assert await state_of(rig, buy) is IntentState.SUBMITTED
    assert ("waiting", "expired; the live orders are unread") in [
        (step.action, step.detail) for step in report.steps
    ]


async def test_a_stop_still_working_covers_although_its_intent_ended(rig: Any) -> None:
    stop = await protected(rig)
    await rig.book.advance(stop.intent.intent_id, IntentState.CANCELLED, "test")
    rig.clock.advance(HEARTBEAT)
    report = await rig.executor.cycle()
    assert [o.action for o in report.protective] == ["none"]
    assert (stopped(rig), rig.broker.cancels) == (HELD, [])
    assert report.reconcile.status is ReconcileStatus.GREEN


async def test_a_sale_that_expires_unsent_gives_its_stop_back_once(rig: Any) -> None:
    sale = await unsent_sale(rig, timedelta(minutes=30))
    rig.clock.advance(30 * 60)
    rig.alerts.clear()
    await rig.executor.cycle()
    assert await state_of(rig, sale) is IntentState.EXPIRED
    assert (stopped(rig), rig.alerts) == (HELD, [])


# ── an order made for another level ──


async def test_no_money_is_converted_for_a_buy_of_another_level(rig: Any) -> None:
    rig.broker.cash["USD"] = (D(0), D("0.86"))
    buy = await rig.intent(terms(quantity="1"), mode=ExecutionMode.LIVE_SMALL)
    report = await rig.executor.cycle()
    assert rig.broker.placements == []
    assert await state_of(rig, buy) is IntentState.STAGED
    [step] = report.steps
    assert step.detail == "it was sent in live-small and the mode is now paper"


async def test_a_mode_that_cannot_be_read_cancels_nothing(
    rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    buy = await planned_buy(rig)
    await waiting(rig, buy, "resting")

    async def unreadable() -> ExecutionMode:
        raise OSError("disk")

    monkeypatch.setattr(rig.modes, "current", unreadable)
    await rig.executor.cycle()
    assert order_of(rig, buy).status == "Submitted"
