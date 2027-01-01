"""The loss brake at execution: a buy planned before a breaker tripped is not sent, funded or
simulated afterwards, one resting at the broker is cancelled, and every exit goes on.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from datetime import timedelta
from decimal import Decimal as D
from typing import Any

import pytest
from alarm_rig import SPY, alarmed, confirmed
from fake_broker import EURUSD
from ideas_rig import ideas_fell
from order_rig import EUR_ETF, STOCK, spec, terms, whatif_answer

from obliskiq.decision.breakers import StoredBrake
from obliskiq.domain.orders import (
    ClearanceAction,
    ExecutionMode,
    IntentRole,
    IntentState,
    OrderSide,
    PretradeClearance,
    Sleeve,
)
from obliskiq.errors import WriteRefusedError
from obliskiq.execution.boundary import OrderAlertKind
from obliskiq.execution.brake import BrakeVerdict, held_by
from obliskiq.execution.executor import RETRY_NEXT_WINDOW
from obliskiq.execution.pretrade import PretradeRefusal
from obliskiq.store import breakers as breaker_repo
from obliskiq.store import market_alarm as alarm_repo
from obliskiq.store import orders as repo
from obliskiq.store.breakers import BreakerEvent, ManagedReading
from obliskiq.store.market_alarm import FALLING, INDEX, AlarmReading


@pytest.fixture
async def rig(order_rig: Any) -> Any:
    order_rig.ready(book="1000")
    await order_rig.book_owns("5000")
    order_rig.broker.settle_cash = True
    order_rig.broker.whatif_answer = whatif_answer("101.00", "EUR")
    order_rig.make_execution()
    return order_rig


async def fell(rig: Any, *values: str, book: str = "broker") -> None:
    """The book's daily closes, the last one today; the equity reference stood still."""
    for lag, value in zip(range(len(values) - 1, -1, -1), values, strict=True):
        at = rig.clock() - timedelta(days=lag)
        await rig.store(
            breaker_repo.record_reading,
            ManagedReading(book, at.date(), D(value), 1, D(100), True, at),  # type: ignore[arg-type]
        )


async def ideas(rig: Any, share: str) -> None:
    """The ideas, all of them in ten shares the account holds, fell ``share``."""
    await rig.hold(STOCK, "10")
    await rig.store(ideas_fell, ExecutionMode.PAPER, rig.clock(), share, conid=STOCK, symbol="STK1")


async def buy(rig: Any, **kw: Any) -> Any:
    kw.setdefault("state", IntentState.STAGED)
    return await rig.intent(terms(quantity="1", conid=EUR_ETF, limit="100"), **kw)


async def state_of(rig: Any, stored: Any) -> IntentState:
    return (await rig.book.get(stored.intent.intent_id)).intent.state


def orders_for(rig: Any, stored: Any) -> list[Any]:
    return [o for o in rig.broker.orders.values() if o.coid == stored.coid]


def live(rig: Any, stored: Any) -> list[bool]:
    return [order in rig.broker.live() for order in orders_for(rig, stored)]


async def test_a_staged_buy_is_not_sent_once_the_rolling_breaker_trips(rig: Any) -> None:
    stored = await buy(rig)
    await fell(rig, "1250", "1000")  # 20 % in a day: past the 15 % month, short of the 25 % peak
    await rig.executor.cycle()
    assert orders_for(rig, stored) == []


async def test_a_resting_buy_is_cancelled_once_the_breaker_trips(rig: Any) -> None:
    stored = await buy(rig)
    await rig.executor.cycle()
    assert live(rig, stored) == [True]
    await fell(rig, "1250", "1000")
    await rig.executor.cycle()
    assert live(rig, stored) == [False]
    assert await state_of(rig, stored) is IntentState.CANCELLED


async def test_a_control_buy_goes_out_while_the_book_is_whole(rig: Any) -> None:
    stored = await buy(rig)
    await fell(rig, "1010", "1000")
    await rig.executor.cycle()
    assert live(rig, stored) == [True]


async def test_nothing_is_converted_for_a_braked_buy_and_it_goes_out_once_the_brake_lifts(
    rig: Any,
) -> None:
    rig.broker.cash["USD"] = (D(0), D("0.86"))
    stored = await rig.intent(
        terms(quantity="1", conid=STOCK, limit="100"), state=IntentState.PROPOSED
    )
    await fell(rig, "1250", "1000")
    report = await rig.executor.cycle()
    assert rig.broker.placements == []
    assert await state_of(rig, stored) is IntentState.APPROVED
    [step] = [s for s in report.steps if s.intent_id == stored.intent.intent_id]
    assert (step.action, "rolling-month breaker is tripped" in step.detail) == ("frozen", True)
    assert rig.alerts == []
    rig.broker.cash["USD"] = (D(5000), D("0.86"))
    rig.broker.whatif_answer = whatif_answer("101.00", "USD")
    await rig.store(
        breaker_repo.record_reading,
        ManagedReading("broker", rig.clock().date(), D(1240), 1, D(100), True, rig.clock()),
    )
    await rig.executor.cycle()
    assert live(rig, stored) == [True]


async def test_the_gate_refuses_a_braked_buy_and_clears_every_sale(rig: Any) -> None:
    stored = await buy(rig)
    await rig.hold(STOCK, "10")
    exit_ = await rig.staged(STOCK, side=OrderSide.SELL)
    stop = await rig.staged(
        STOCK, side=OrderSide.SELL, stop="95", limit="93", role=IntentRole.PROTECTIVE
    )
    await fell(rig, "1250", "1000")
    refused = await rig.gate.clear(stored.intent)
    assert isinstance(refused, PretradeRefusal)
    assert refused.codes == ("loss_brake",)
    assert isinstance(await rig.gate.clear(stop.intent), PretradeClearance)
    await rig.book.advance(stop.intent.intent_id, IntentState.CANCELLED, "test")
    assert isinstance(await rig.gate.clear(exit_.intent), PretradeClearance)


async def test_a_braked_book_brings_its_dollars_home_but_buys_none(rig: Any) -> None:
    out = await rig.intent(
        terms(side=OrderSide.SELL, cash="500", limit="1.1", conid=EURUSD, conversion=True),
        role=IntentRole.CONVERSION,
    )
    home = await rig.intent(
        terms(side=OrderSide.BUY, cash="500", limit="1.2", conid=EURUSD, conversion=True),
        role=IntentRole.CONVERSION,
    )
    verdict = BrakeVerdict(buys="tripped")
    pairs = rig.settings.execution.currency.pairs
    assert held_by(verdict, out.intent, pairs=pairs, base="EUR") == "tripped"
    assert held_by(verdict, home.intent, pairs=pairs, base="EUR") is None


async def test_a_hard_trip_cancels_the_paper_buy_after_the_mode_stood_down(rig: Any) -> None:
    await rig.hold(STOCK, "10")
    stop = await rig.staged(
        STOCK, side=OrderSide.SELL, stop="95", limit="93", role=IntentRole.PROTECTIVE
    )
    clearance = await rig.gate.clear(stop.intent)
    assert isinstance(clearance, PretradeClearance), clearance
    await rig.boundary.place(stop.intent.intent_id, clearance)
    stored = await buy(rig)
    await rig.executor.cycle()
    assert live(rig, stored) == [True]
    await rig.modes.stand_down(actor="breaker", reason="test")
    await rig.store(
        breaker_repo.record_event,
        BreakerEvent(rig.clock(), "broker", "tripped", "breaker", "fell 30 %"),
    )
    await rig.executor.cycle()
    assert live(rig, stored) == [False]
    assert live(rig, stop) == [True]


async def test_shadow_neither_fills_nor_keeps_a_braked_buy(rig: Any) -> None:
    await rig.modes.stand_down(actor="test", reason="shadow")
    waiting = await buy(rig, mode=ExecutionMode.SHADOW)
    resting = await buy(rig, mode=ExecutionMode.SHADOW, state=IntentState.SUBMITTED)
    await fell(rig, "1250", "1000", book="shadow")
    await rig.executor.cycle()
    assert await state_of(rig, waiting) is IntentState.STAGED
    assert await state_of(rig, resting) is IntentState.CANCELLED
    assert await rig.store(repo.intent_fills) == []


async def test_a_brake_that_cannot_be_read_sends_nothing_and_cancels_nothing(rig: Any) -> None:
    resting = await buy(rig)
    await rig.executor.cycle()
    stale = rig.clock() - timedelta(days=9)
    for lag in (0, 1):
        at = stale - timedelta(days=lag)
        await rig.store(
            breaker_repo.record_reading,
            ManagedReading("broker", at.date(), D(1000), 1, D(100), True, at),
        )
    waiting = await buy(rig)
    await rig.executor.cycle()
    assert live(rig, resting) == [True]
    assert orders_for(rig, waiting) == []


async def test_a_store_that_fails_is_an_unmeasured_brake(rig: Any) -> None:
    class Broken:
        async def run(self, *_: Any, **__: Any) -> Any:
            raise OSError("disk")

    brake = StoredBrake(rig.settings, worker=Broken(), now=rig.clock)  # type: ignore[arg-type]
    verdict = await brake.verdict(ExecutionMode.PAPER)
    assert verdict.buys is not None
    assert not verdict.measured


async def test_the_loss_brake_stops_new_theses_and_leaves_the_reserve(rig: Any) -> None:
    resting = await buy(rig, sleeve=Sleeve.SATELLITE)
    await rig.executor.cycle()
    assert live(rig, resting) == [True]
    await fell(rig, "1000", "1000")  # the reserve made up for what the ideas lost
    await ideas(rig, "0.2")
    thesis = await buy(rig, sleeve=Sleeve.SATELLITE)
    reserve = await buy(rig)
    await rig.executor.cycle()
    assert (live(rig, resting), orders_for(rig, thesis)) == ([False], [])
    assert live(rig, reserve) == [True]


async def test_a_market_fall_the_ideas_did_not_share_stops_no_thesis(rig: Any) -> None:
    await ideas(rig, "0")
    for lag, value, reference in ((1, "1250", "100"), (0, "875", "70")):
        at = rig.clock() - timedelta(days=lag)
        await rig.store(
            breaker_repo.record_reading,
            ManagedReading("broker", at.date(), D(value), 1, D(reference), True, at),
        )
    thesis = await buy(rig, sleeve=Sleeve.SATELLITE)
    await rig.executor.cycle()
    assert live(rig, thesis) == [True]


async def test_ideas_that_cannot_be_valued_send_no_new_thesis_and_cancel_none(rig: Any) -> None:
    resting = await buy(rig, sleeve=Sleeve.SATELLITE)
    await rig.executor.cycle()
    await fell(rig, "1000", "1000")
    await ideas(rig, "0")
    await rig.store(lambda store: store.execute("DELETE FROM bars"))
    waiting = await buy(rig, sleeve=Sleeve.SATELLITE)
    reserve = await buy(rig)
    await rig.executor.cycle()
    assert (live(rig, resting), orders_for(rig, waiting)) == ([True], [])
    assert live(rig, reserve) == [True]


async def test_the_ideas_measured_fall_cancels_theirs_while_the_breakers_cannot_be_read(
    rig: Any,
) -> None:
    thesis = await buy(rig, sleeve=Sleeve.SATELLITE)
    reserve = await buy(rig)
    await rig.executor.cycle()
    verdict = BrakeVerdict(buys="unreadable", entries="the ideas fell 20 %", measured=False)
    assert verdict.cancels(thesis.intent)
    assert not verdict.cancels(reserve.intent)
    assert held_by(verdict, thesis.intent, pairs=(), base="EUR") == "unreadable"


async def test_what_fills_before_the_cancel_arrives_is_kept_and_protected(rig: Any) -> None:
    rig.broker.positions = {}
    stored = await rig.intent(
        terms(quantity="4", conid=STOCK, limit="100"), protective=spec("95", D("0.02"))
    )
    rig.broker.whatif_answer = whatif_answer("401.00", "USD")
    await rig.executor.cycle()
    [order] = orders_for(rig, stored)
    rig.broker.fill(order.order_id, quantity="1")
    rig.broker.fill_before_cancel = True
    await fell(rig, "1250", "1000")
    await rig.executor.cycle()
    assert order.filled == 4  # the rest filled before the cancel arrived
    await rig.executor.cycle()
    stops = [o for o in rig.broker.live() if o.side == "SELL"]
    assert sum(o.quantity for o in stops) == 4
    assert OrderAlertKind.CANCEL_FAILED not in {alert.kind for alert in rig.alerts}


async def test_a_cancel_that_fails_alerts_and_is_tried_again(rig: Any) -> None:
    stored = await buy(rig)
    await rig.executor.cycle()
    await fell(rig, "1250", "1000")
    rig.broker.cancel_failure = "503"
    await rig.executor.cycle()
    assert live(rig, stored) == [True]
    [alert] = [a for a in rig.alerts if a.kind is OrderAlertKind.CANCEL_FAILED]
    assert "it may still fill" in alert.detail
    rig.broker.cancel_failure = None
    await rig.executor.cycle()
    assert live(rig, stored) == [False]


async def test_a_buy_given_up_before_the_trip_gets_no_successor(rig: Any) -> None:
    stored = await buy(rig, state=IntentState.SUBMITTED)
    await rig.book.fact(stored.intent.intent_id, RETRY_NEXT_WINDOW)
    await rig.book.advance(stored.intent.intent_id, IntentState.CANCELLED, "given up")
    await fell(rig, "1250", "1000")
    report = await rig.executor.cycle()
    assert [s.action for s in report.steps] == ["frozen"]
    assert len(await rig.store(repo.intents_for_conid, EUR_ETF)) == 1


async def test_the_owners_paper_test_is_not_the_books_decision(rig: Any) -> None:
    rig.broker.whatif_answer = whatif_answer("1301.00", "EUR")
    test = await rig.intent(terms(quantity="13", conid=EUR_ETF, limit="100"))
    await fell(rig, "1250", "1000")
    refused = await rig.gate.clear(test.intent)
    assert isinstance(refused, PretradeRefusal)
    assert isinstance(await rig.gate.clear(test.intent, owner_test=True), PretradeClearance)
    await rig.modes.stand_down(actor="test", reason="shadow")
    simulated = await buy(rig, mode=ExecutionMode.SHADOW)
    await fell(rig, "1250", "1000", book="shadow")
    answer = await rig.gate.check(simulated.intent, assume={}, simulated=True, owner_test=True)
    assert answer is not None
    assert "loss_brake" in answer.codes  # only a paper test is exempt


def tripping_the_lookup(rig: Any) -> None:
    """The brake trips between the clearance and the send, while the order's id is looked up."""
    original = rig.client.find

    async def find_then_trip(coid: str) -> Any:
        found = await original(coid)
        await fell(rig, "1250", "1000")
        return found

    rig.client.find = find_then_trip


async def test_a_brake_that_trips_after_the_clearance_refuses_the_send(rig: Any) -> None:
    """DECISIONS D243: the last check reads the brake again, as it does the kill switch."""
    stored = await buy(rig)
    clearance = await rig.gate.clear(stored.intent)
    assert isinstance(clearance, PretradeClearance), clearance
    tripping_the_lookup(rig)
    with pytest.raises(WriteRefusedError) as refused:
        await rig.boundary.place(stored.intent.intent_id, clearance)
    assert refused.value.code == "loss_brake"
    assert "rolling-month breaker is tripped" in str(refused.value)
    assert rig.broker.placements == []
    assert await state_of(rig, stored) is IntentState.REJECTED


async def test_a_brake_that_trips_after_the_clearance_refuses_a_reprice(rig: Any) -> None:
    stored = await buy(rig)
    clearance = await rig.gate.clear(stored.intent)
    placed = await rig.boundary.place(stored.intent.intent_id, clearance)
    dearer = terms(quantity="1", conid=EUR_ETF, limit="100.1")
    again = await rig.gate.clear(
        stored.intent, action=ClearanceAction.MODIFY, order_id=placed.order_id, terms=dearer
    )
    assert isinstance(again, PretradeClearance), again
    await fell(rig, "1250", "1000")
    with pytest.raises(WriteRefusedError) as refused:
        await rig.boundary.modify(
            stored.intent.intent_id, order_id=placed.order_id, terms=dearer, clearance=again
        )
    assert refused.value.code == "loss_brake"
    assert rig.broker.modifies == []


async def test_a_brake_that_trips_after_the_clearance_lets_a_sale_go(rig: Any) -> None:
    await rig.hold(STOCK, "10")
    exit_ = await rig.staged(STOCK, side=OrderSide.SELL)
    clearance = await rig.gate.clear(exit_.intent)
    assert isinstance(clearance, PretradeClearance), clearance
    tripping_the_lookup(rig)
    await rig.boundary.place(exit_.intent.intent_id, clearance)
    assert live(rig, exit_) == [True]


async def test_the_last_check_leaves_the_owners_paper_test_alone(rig: Any) -> None:
    test = await buy(rig)
    await fell(rig, "1250", "1000")
    clearance = await rig.gate.clear(test.intent, owner_test=True)
    assert isinstance(clearance, PretradeClearance), clearance
    await rig.boundary.place(test.intent.intent_id, clearance)
    assert live(rig, test) == [True]


# ── the off-hours alarm ──


@pytest.fixture
async def watched(rig: Any) -> Any:
    """The rig with the alarm on."""
    rig.settings = alarmed(rig.settings)
    brake = StoredBrake(rig.settings, worker=rig.worker, now=rig.clock)
    rig.executor._brake = brake
    rig.gate._brake = brake
    rig.broker.whatif_for = lambda order: whatif_answer(
        "101.00", "USD" if order["conid"] == STOCK else "EUR"
    )
    return rig


async def test_an_index_fall_cancels_a_resting_buy_and_sends_no_new_one_until_it_ends(
    watched: Any,
) -> None:
    resting = await buy(watched)
    await watched.executor.cycle()
    assert live(watched, resting) == [True]
    fall = await confirmed(watched.store, SPY, watched.clock())
    waiting = await buy(watched)
    await watched.executor.cycle()
    assert live(watched, resting) == [False]
    assert orders_for(watched, waiting) == []
    refused = await watched.gate.clear(waiting.intent)
    assert isinstance(refused, PretradeRefusal)
    assert refused.codes == ("loss_brake",)

    watched.clock.now = fall.until  # by itself, with nobody asked
    assert (
        await StoredBrake(watched.settings, worker=watched.worker, now=watched.clock).verdict(
            ExecutionMode.PAPER
        )
        == BrakeVerdict()
    )


async def test_an_index_fall_touches_no_sale(watched: Any) -> None:
    await watched.hold(STOCK, "10")
    exit_ = await watched.staged(STOCK, side=OrderSide.SELL)
    await confirmed(watched.store, SPY, watched.clock())
    await confirmed(watched.store, STOCK, watched.clock())
    assert isinstance(await watched.gate.clear(exit_.intent), PretradeClearance)
    sells = await watched.store(repo.intents_in_states, list(IntentState))
    assert [i.intent.intent_id for i in sells] == [exit_.intent.intent_id]  # and it creates none


async def test_a_holdings_fall_cancels_and_stops_the_buys_of_it_alone(watched: Any) -> None:
    fund = await buy(watched)
    stock = await watched.intent(
        terms(quantity="1", conid=STOCK, limit="100"), state=IntentState.STAGED
    )
    await watched.executor.cycle()
    assert (live(watched, fund), live(watched, stock)) == ([True], [True])
    await confirmed(watched.store, STOCK, watched.clock())
    again = await watched.intent(
        terms(quantity="1", conid=STOCK, limit="100"), state=IntentState.STAGED
    )
    await watched.executor.cycle()
    assert (live(watched, fund), live(watched, stock)) == ([True], [False])
    assert orders_for(watched, again) == []


async def test_a_holdings_fall_cancels_even_while_the_breakers_cannot_be_read(
    watched: Any,
) -> None:
    fund = await buy(watched)
    stock = await watched.intent(
        terms(quantity="1", conid=STOCK, limit="100"), state=IntentState.STAGED
    )
    await watched.executor.cycle()
    stale = watched.clock() - timedelta(days=9)
    await watched.store(
        breaker_repo.record_reading,
        ManagedReading("broker", stale.date(), D(1000), 1, D(100), True, stale),
    )
    await confirmed(watched.store, STOCK, watched.clock())
    await watched.executor.cycle()
    assert (live(watched, fund), live(watched, stock)) == ([True], [False])


async def test_a_fall_seen_once_sends_nothing_new_and_cancels_nothing(watched: Any) -> None:
    resting = await buy(watched)
    await watched.executor.cycle()
    at = watched.clock()
    seen = AlarmReading(
        1, "It", INDEX, at, FALLING, "It fell", at.date(), at + timedelta(hours=1), at, D("0.04")
    )
    await watched.store(alarm_repo.save_look, [seen], [])
    waiting = await buy(watched)
    await watched.executor.cycle()
    assert live(watched, resting) == [True]
    assert orders_for(watched, waiting) == []


async def test_with_the_alarm_off_a_recorded_fall_holds_nothing(rig: Any) -> None:
    await confirmed(rig.store, SPY, rig.clock())
    stored = await buy(rig)
    await rig.executor.cycle()
    assert live(rig, stored) == [True]
