"""A split in the order path: the stops, exits and intents written on the old shares, what the
gate refuses, what the broker should hold, and how the managed book is read meanwhile.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from datetime import timedelta
from decimal import Decimal as D
from typing import Any

import httpx
import pytest
from order_rig import EUR_ETF, STOCK, Rig, spec, terms

from obliskiq.domain.orders import (
    ExecutionMode,
    Fill,
    IntentRole,
    IntentState,
    OrderSide,
    Position,
    PretradeClearance,
    ReconcileStatus,
    Sleeve,
    StopResizeState,
)
from obliskiq.domain.share_change import JUMP, ShareChange, ShareDoubt
from obliskiq.execution.account import PositionsRead
from obliskiq.execution.book_holdings import expected_units, out_of_step
from obliskiq.execution.executor import RETRY_NEXT_WINDOW
from obliskiq.execution.pretrade import PretradeRefusal, Reason
from obliskiq.ibkr.orders import PlacementStatus
from obliskiq.store import orders as repo
from obliskiq.store import share_changes as change_repo


@pytest.fixture
def rig(order_rig: Any) -> Any:
    order_rig.ready()
    order_rig.make_execution()
    order_rig.broker.trade_clock = order_rig.clock
    return order_rig


def change(rig: Any, new: int = 10, old: int = 1, **kw: Any) -> ShareChange:
    """A split recorded now, whose first session began an hour ago."""
    now = rig.clock()
    fields: dict[str, Any] = {
        "conid": STOCK,
        "new_shares": new,
        "old_shares": old,
        "last_session": now.date() - timedelta(days=1),
        "effective_at": now - timedelta(hours=1),
        "recorded_at": now,
        "price_after": D(100) * old / new,
        "recorded_by": "test",
        "detail": "test",
    }
    return ShareChange(**{**fields, **kw})


async def split(rig: Any, new: int = 10, old: int = 1, **kw: Any) -> ShareChange:
    """The shares held change overnight and the bot learns of it, the broker of its shares too."""
    rig.clock.advance(3 * 3600)
    made = change(rig, new, old, **kw)
    stored: ShareChange = await rig.store(change_repo.insert_change, made)
    held, currency = rig.broker.positions.get(STOCK, (D(0), "USD"))
    rig.broker.positions[STOCK] = (held * new / old, currency)
    price = made.price_after
    rig.broker.quote(STOCK, bid=str(price * D("0.999")), ask=str(price * D("1.001")),
                     last=str(price))  # fmt: skip
    rig.clock.advance(1)
    return stored


async def doubt(rig: Any, conid: int = STOCK) -> None:
    await rig.store(
        change_repo.open_doubt,
        ShareDoubt(
            conid=conid, kind=JUMP, opened_at=rig.clock(), session=rig.clock().date(),
            close=D(100), detail="it may have split",
        ),
    )  # fmt: skip


async def bought(rig: Any, quantity: str = "10", stop: str = "95") -> Any:
    """Shares the bot bought, protected by a stop at ``stop``, 2 % deep."""
    stored = await rig.intent(
        terms(quantity=quantity, limit="100.05"),
        role=IntentRole.ENTRY,
        reason="entry",
        protective=spec(stop, D("0.02")),
    )
    clearance = await rig.gate.clear(stored.intent)
    assert isinstance(clearance, PretradeClearance), clearance
    placed = await rig.boundary.place(stored.intent.intent_id, clearance)
    assert placed.status is PlacementStatus.PLACED
    await rig.assign(STOCK, Sleeve.CORE)
    rig.clock.advance(1)
    rig.broker.fill(placed.order_id)
    await rig.store(repo.upsert_fills, list(await rig.client.trades()))
    await rig.boundary.sync_order(placed.order_id)
    rig.clock.advance(1)
    assert (await rig.protective.protect(STOCK)).action == "placed"
    return stored


def stops(rig: Any) -> list[Any]:
    return [o for o in rig.broker.live() if o.side == "SELL" and o.order_type == "STOP_LIMIT"]


# ── the stops ──


async def test_a_stop_of_the_old_shares_is_replaced_by_one_on_the_new(rig: Rig) -> None:
    await bought(rig)
    (old,) = stops(rig)
    await split(rig)
    (first,) = await rig.protective.verify()
    assert first.action == "cancelled"
    assert old.status == "Cancelled"
    (second,) = await rig.protective.verify()
    assert second.action == "placed", second.detail
    (new,) = stops(rig)
    assert (new.quantity, new.aux_price, new.price) == (D(100), D("9.5"), D("9.31"))
    assert (await rig.protective.verify())[0].action == "none"


async def test_a_stop_ibkr_cancelled_at_the_split_is_placed_at_once(rig: Rig) -> None:
    await bought(rig)
    (old,) = stops(rig)
    old.status = "Cancelled"
    await split(rig, 1, 2)
    (outcome,) = await rig.protective.verify()
    assert outcome.action == "placed", outcome.detail
    (new,) = stops(rig)
    assert (new.quantity, new.aux_price, new.price) == (D(5), D(190), D("186.2"))


async def test_a_restated_stop_rests_on_a_tick(rig: Rig) -> None:
    await bought(rig)
    (old,) = stops(rig)
    old.status = "Cancelled"
    await split(rig, 3, 1, price_after=D("33.33"))
    (outcome,) = await rig.protective.verify()
    assert outcome.action == "placed", outcome.detail
    (new,) = stops(rig)
    assert (new.quantity, new.aux_price) == (D(30), D("31.66"))  # 31.666667, down to the cent


async def test_no_new_stop_is_placed_without_the_contracts_tick(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    await bought(rig)
    (old,) = stops(rig)
    old.status = "Cancelled"
    await split(rig)

    async def none(*_: Any) -> None:
        return None

    monkeypatch.setattr(rig.protective, "_tick", none)
    (outcome,) = await rig.protective.verify()
    assert (outcome.action, "no tick" in outcome.detail) == ("refused", True)


async def test_an_old_stop_that_cannot_be_cancelled_is_said(rig: Rig) -> None:
    await bought(rig)
    await split(rig)
    rig.broker.cancel_failure = "cannot cancel now"
    (outcome,) = await rig.protective.verify()
    assert outcome.action == "refused"
    assert "of the shares before a split" in outcome.detail
    assert "the shares before a split" in rig.alerts[-1].detail


async def test_an_old_stop_never_acknowledged_is_not_sent_again(rig: Rig) -> None:
    stored = await bought(rig)
    (old,) = stops(rig)
    old.status = "Cancelled"
    rig.broker.respond_next = httpx.Response(503, json={"error": "Service Unavailable"})
    await rig.protective.verify()
    await split(rig)
    placed = len(rig.broker.placements)
    await rig.protective.verify()
    sent = rig.broker.placements[placed:]
    assert all(D(str(body["auxPrice"])) < 10 for body in sent)
    assert stored.intent.protective is not None


async def test_in_doubt_no_stop_is_placed_cut_or_repriced(rig: Rig) -> None:
    await bought(rig)
    (old,) = stops(rig)
    await doubt(rig)
    rig.broker.quote(STOCK, bid="10", ask="10.01", last="10")
    assert await rig.protective.reprice_gaps() == []
    rig.broker.hold(STOCK, "100")
    assert await rig.protective.verify() == []
    outcome = await rig.protective.protect(STOCK)
    assert (outcome.action, outcome.detail) == ("waiting", "it may have split")
    assert (old.quantity, old.status) == (D(10), "Submitted")
    assert [a for a in rig.alerts if a.conid == STOCK] == []


async def test_a_stop_of_the_old_shares_is_not_chased_down_a_gap(rig: Rig) -> None:
    await bought(rig)
    await split(rig)
    assert await rig.protective.reprice_gaps() == []


# ── exits ──


async def test_an_exit_takes_the_old_stop_away_whole(rig: Rig) -> None:
    await bought(rig)
    (old,) = stops(rig)
    await split(rig)
    leaving = await rig.staged(side=OrderSide.SELL, quantity="4", limit="9.96")
    result = await rig.coordinator.place_exit(leaving.intent.intent_id)
    assert result.placed, result.refusal
    assert old.status == "Cancelled"
    (outcome,) = await rig.protective.verify()
    assert outcome.action == "placed"
    assert [stop.quantity for stop in stops(rig)] == [D(96)]


async def test_an_old_stop_cut_for_an_exit_is_not_put_back(rig: Rig) -> None:
    await bought(rig)
    leaving = await rig.staged(side=OrderSide.SELL, quantity="4", limit="99.6")
    result = await rig.coordinator.place_exit(leaving.intent.intent_id)
    assert result.placed
    for order in rig.broker.live():
        order.status = "Cancelled"  # IBKR cancels what rests at the split
        await rig.boundary.sync_order(order.order_id)
    await split(rig)
    await rig.coordinator.settle()
    (resize,) = await rig.store(repo.stop_resizes_for_exit, leaving.intent.intent_id)
    assert resize.state is StopResizeState.CLOSED
    (outcome,) = await rig.protective.verify()
    assert outcome.action == "placed"
    assert [stop.quantity for stop in stops(rig)] == [D(100)]


# ── the gate ──


async def test_an_order_written_on_the_old_shares_is_never_sent(rig: Rig) -> None:
    await rig.reconciled()
    buying = await rig.staged(limit="100")
    await split(rig)
    refusal = await rig.gate.clear(buying.intent)
    assert not isinstance(refusal, PretradeClearance)
    assert Reason.SHARES_CHANGED.value in refusal.codes
    # The executor ends it before it changes money to pay for it.
    await rig.reconciled()
    report = await rig.executor.cycle()
    assert report.conversions == []
    stored = await rig.store(repo.get_intent, buying.intent.intent_id)
    assert stored is not None
    assert stored.intent.state is IntentState.REJECTED


async def test_a_share_in_doubt_is_not_bought_and_can_be_sold(rig: Rig) -> None:
    await rig.reconciled()
    await rig.hold(STOCK, "10")
    await doubt(rig)
    buying = await rig.staged(limit="100")
    refusal = await rig.gate.clear(buying.intent)
    assert not isinstance(refusal, PretradeClearance)
    assert Reason.SHARES_IN_DOUBT.value in refusal.codes
    selling = await rig.staged(side=OrderSide.SELL, quantity="4", limit="99.95")
    assert isinstance(await rig.gate.clear(selling.intent), PretradeClearance)
    other = await rig.gate.clear((await rig.staged(EUR_ETF, limit="100")).intent)
    assert isinstance(other, PretradeRefusal)  # for its whatif, which this rig answers in dollars
    assert Reason.SHARES_IN_DOUBT.value not in other.codes


async def test_after_a_reverse_split_no_more_than_the_new_shares_is_sold(rig: Rig) -> None:
    """The store's own count says a hundred old shares; the broker holds ten new ones."""
    await bought(rig, "100", "95")
    (old,) = stops(rig)
    old.status = "Cancelled"
    await split(rig, 1, 10, price_after=D(1000))
    selling = await rig.staged(side=OrderSide.SELL, quantity="11", limit="996")
    refusal = await rig.gate.clear(selling.intent)
    assert not isinstance(refusal, PretradeClearance)
    assert Reason.SHORT.value in refusal.codes


async def test_an_old_order_given_up_for_the_day_is_not_tried_again(rig: Rig) -> None:
    await rig.reconciled()
    await rig.hold(STOCK, "10")
    given_up = await rig.staged(
        side=OrderSide.SELL, quantity="10", limit="99.95", state=IntentState.SUBMITTED
    )
    await rig.book.fact(given_up.intent.intent_id, f"{RETRY_NEXT_WINDOW}: test")
    await rig.book.advance(given_up.intent.intent_id, IntentState.CANCELLED, "test")
    await split(rig)
    await rig.reconciled()
    await rig.executor.cycle()
    every = await rig.store(repo.intents_for_conid, STOCK)
    assert len(every) == 1


# ── what the broker should hold ──


def a_fill(rig: Any, quantity: str, at: Any, side: str = "BUY") -> Fill:
    return Fill(
        execution_id=f"{side}{quantity}{at.isoformat()}", coid=None, conid=STOCK,
        side=OrderSide(side), quantity=D(quantity), price=D(100), commission=None,
        executed_at=at,
    )  # fmt: skip


def row(rig: Any, quantity: str) -> Position:
    return Position(conid=STOCK, quantity=D(quantity), average_cost=None, currency="USD",
                    observed_at=rig.clock())  # fmt: skip


def test_expected_units_are_on_the_new_shares(rig: Rig) -> None:
    now = rig.clock()
    read = now - timedelta(hours=5)
    made = change(rig)
    before = a_fill(rig, "3", now - timedelta(hours=2))
    after = a_fill(rig, "7", now)

    def expected(*changes: ShareChange) -> set[D]:
        changed = {STOCK: changes} if changes else {}
        return set(
            expected_units([row(rig, "20")], [before, after], STOCK, since=read, changed=changed)
        )

    assert expected() == {D(30)}
    assert expected(made) == {D(237)}  # 200 and 30 of the split's, 7 bought on its morning
    # A read since the split was recorded is of the new shares.
    known = change(rig, recorded_at=read, effective_at=read - timedelta(hours=1))
    assert expected(known) == {D(30)}


@pytest.mark.parametrize("shown", ["2", "2.5", "3"])
def test_a_fraction_may_be_paid_kept_or_rounded_up(rig: Rig, shown: str) -> None:
    read = rig.clock() - timedelta(hours=5)
    changed = {STOCK: (change(rig, 1, 10),)}
    expected = expected_units([row(rig, "25")], [], STOCK, since=read, changed=changed)
    assert D(shown) in expected
    assert not {D(1), D(4), D(25)} & expected


async def test_the_reconciliation_and_the_book_are_in_step_after_a_split(rig: Rig) -> None:
    await bought(rig)
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN
    (old,) = stops(rig)
    old.status = "Cancelled"
    await split(rig)
    positions = await rig.reader.positions()

    async def step(read: PositionsRead) -> str | None:
        said: str | None = await rig.store(
            out_of_step, ExecutionMode.PAPER, read, pairs=frozenset()
        )
        return said

    assert await step(positions) is None
    rig.broker.hold(STOCK, "10")  # the broker has not handed the new shares over
    said = await step(await rig.reader.positions())
    assert said is not None
    assert "of conid 265598, the bot's fills say 100" in said
    rig.broker.hold(STOCK, "100")
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN
    # The next one starts from the new shares.
    rig.clock.advance(60)
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN
    assert await step(await rig.reader.positions()) is None
