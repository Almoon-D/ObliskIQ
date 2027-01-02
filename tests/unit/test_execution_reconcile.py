"""Reconciliation on the fake broker: green when the broker and the store agree; an order inside
the grace period is not drift and one past it is; drift and partial data freeze new risk until a
green run; positions and cash are checked against the bot's own fills.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from datetime import timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from fake_broker import EURUSD
from order_rig import EUR_ETF, OPEN, STOCK

from obliskiq.capital.flows import CashLedger
from obliskiq.domain.capital import AdjustmentKind, Deposit, Withdrawal
from obliskiq.domain.orders import (
    UNMANAGED,
    ExecutionMode,
    IntentState,
    PretradeClearance,
    ReconcileStatus,
    Sleeve,
)
from obliskiq.execution.book_holdings import out_of_step
from obliskiq.execution.boundary import OrderAlertKind
from obliskiq.execution.pretrade import PretradeRefusal, Reason
from obliskiq.ibkr.orders import PlacementStatus
from obliskiq.store import capital as capital_repo
from obliskiq.store import orders as repo


@pytest.fixture
def rig(order_rig: Any) -> Any:
    order_rig.ready()
    order_rig.make_execution()
    return order_rig


def kinds(run: Any) -> list[str]:
    return [finding.kind for finding in run.findings]


async def placed(rig: Any, **kwargs: Any) -> Any:
    stored = await rig.staged(**kwargs)
    clearance = await rig.gate.clear(stored.intent)
    assert isinstance(clearance, PretradeClearance), clearance
    result = await rig.boundary.place(stored.intent.intent_id, clearance)
    assert result.status is PlacementStatus.PLACED
    return stored, result.order_id


async def test_a_broker_that_agrees_with_the_store_is_green(rig: Any) -> None:
    await placed(rig)
    run = await rig.reconciler.run()
    assert run.status is ReconcileStatus.GREEN, run.findings
    again = await rig.reconciler.run()
    assert again.status is ReconcileStatus.GREEN, again.findings
    assert (await rig.store(repo.latest_reconciliation)) == again
    assert rig.alerts == []


async def test_an_order_inside_the_grace_period_is_not_drift_and_one_past_it_is(
    rig: Any,
) -> None:
    rig.broker.listing_delay = 50  # taken, but not listed for a long while
    await placed(rig)
    inside = await rig.reconciler.run()
    assert inside.status is ReconcileStatus.GREEN
    rig.clock.advance(rig.settings.execution.reconcile.grace_seconds + 1)
    past = await rig.reconciler.run()
    assert past.status is ReconcileStatus.DRIFT
    assert "order_missing" in kinds(past)
    assert rig.alerts[-1].kind is OrderAlertKind.RECONCILIATION_DRIFT
    assert rig.alerts[-1].case == ""


async def test_drift_freezes_new_risk_until_a_green_run(rig: Any) -> None:
    rig.broker.add_order(side="BUY", conid=EUR_ETF)  # an order the bot did not place
    run = await rig.reconciler.run()
    assert run.status is ReconcileStatus.DRIFT
    assert "foreign_order" in kinds(run)
    buy = await rig.staged()
    refused = await rig.gate.clear(buy.intent)
    assert isinstance(refused, PretradeRefusal)
    assert Reason.RECONCILIATION_FROZEN.value in refused.codes
    for order in rig.broker.live():
        order.status = "Cancelled"
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN
    assert isinstance(await rig.gate.clear(buy.intent), PretradeClearance)


@pytest.mark.parametrize("what", ["positions", "ledger", "snapshot"])
async def test_partial_or_missing_broker_data_is_never_green(rig: Any, what: str) -> None:
    if what == "snapshot":
        rig.broker.snapshot = False
    else:
        rig.broker.unavailable.add(what)
    run = await rig.reconciler.run()
    assert run.status is ReconcileStatus.INCOMPLETE
    assert kinds(run) == ["broker_unreadable"]
    assert rig.alerts[-1].kind is OrderAlertKind.RECONCILIATION_DRIFT
    assert "incomplete" in rig.alerts[-1].detail
    assert rig.alerts[-1].case == "incomplete"


async def test_a_position_that_moved_without_a_fill_is_drift_and_a_recent_fill_settles(
    rig: Any,
) -> None:
    await rig.hold(STOCK, "10")
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN
    rig.broker.hold(STOCK, "7")  # three shares left with no fill the bot knows
    run = await rig.reconciler.run()
    assert "position_mismatch" in kinds(run)
    assert run.status is ReconcileStatus.DRIFT
    rig.broker.hold(STOCK, "10")
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN
    # A fill IBKR reports before its position: settling inside the grace period, drift after.
    rig.clock.advance(1)
    _, order_id = await placed(rig, quantity="5")
    rig.broker.stale_positions = True
    rig.broker.fill(order_id)
    settling = await rig.reconciler.run()
    assert settling.status is ReconcileStatus.GREEN
    assert "position_settling" in kinds(settling)
    rig.clock.advance(rig.settings.execution.reconcile.grace_seconds + 1)
    assert "position_mismatch" in kinds(await rig.reconciler.run())


async def test_cash_follows_the_bots_fills_and_a_gap_beyond_tolerance_is_drift(rig: Any) -> None:
    rig.broker.settle_cash = True
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN
    rig.clock.advance(1)
    _, order_id = await placed(rig, quantity="10")
    rig.broker.fill(order_id, price="100")
    rig.clock.advance(rig.settings.execution.reconcile.grace_seconds + 1)
    run = await rig.reconciler.run()
    assert run.status is ReconcileStatus.GREEN, run.findings  # 1,001 dollars out, as the fill says
    usd, rate = rig.broker.cash["USD"]
    rig.broker.cash["USD"] = (usd + Decimal(50), rate)  # a dividend nobody announced
    income = await rig.reconciler.run()
    # More cash than expected is unexplained too: new buys wait until it is classified.
    assert income.status is ReconcileStatus.DRIFT
    assert "cash_unexplained" in kinds(income)
    assert rig.alerts[-1].case == "cash"
    (event,) = await rig.store(capital_repo.cash_events, pending_only=True)
    assert (event.currency, event.amount) == ("USD", Decimal(50))
    assert f"E{event.event_id}" in income.findings[0].detail
    assert (await rig.reconciler.run()).status is ReconcileStatus.DRIFT  # until classified
    ledger = CashLedger(rig.worker, base_currency="EUR", now=rig.clock)
    pending = await ledger.pending_event(event.event_id)
    dividend = ledger.classification(
        pending, AdjustmentKind.DIVIDEND, actor="owner", in_book=False, note=None
    )
    await ledger.classify(pending, dividend, actor="owner")
    rig.clock.advance(1)
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN
    assert (await rig.reconciler.run()).findings == ()  # the anchor holds it now
    rig.broker.cash["USD"] = (usd, rate)  # a fee nobody explained
    drift = await rig.reconciler.run()
    assert drift.status is ReconcileStatus.DRIFT
    assert "cash_unexplained" in kinds(drift)
    assert (await rig.reconciler.run()).status is ReconcileStatus.DRIFT  # until accepted
    accepted = await rig.reconciler.accept(actor="owner", reason="IBKR's monthly fee")
    assert accepted.status is ReconcileStatus.GREEN
    assert kinds(accepted) == ["accepted"]
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN


async def test_a_conversion_moves_both_currencies_as_expected(rig: Any) -> None:
    rig.broker.quote(EURUSD, bid="1.1649", ask="1.1651", last="1.165", sigma="8%")
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN
    rig.clock.advance(1)
    from order_rig import terms

    from obliskiq.domain.orders import IntentRole, OrderSide

    stored = await rig.intent(
        terms(side=OrderSide.SELL, cash="1000", limit="1.162", conversion=True, conid=EURUSD),
        role=IntentRole.CONVERSION,
        reason="funding",
    )
    clearance = await rig.gate.clear(stored.intent)
    assert isinstance(clearance, PretradeClearance), clearance
    result = await rig.boundary.place(stored.intent.intent_id, clearance)
    rig.broker.fill(result.order_id, price="1.1645")
    rig.clock.advance(rig.settings.execution.reconcile.grace_seconds + 1)
    run = await rig.reconciler.run()
    assert run.status is ReconcileStatus.GREEN, run.findings


async def test_a_negative_balance_the_bot_cannot_convert_is_the_owners_to_accept(rig: Any) -> None:
    """Taiwan's dollars, left short on paper by trades by hand: no pair converts into them."""
    rig.broker.cash["TWD"] = (Decimal(-12355), Decimal("0.03"))
    run = await rig.reconciler.run()
    assert run.status is ReconcileStatus.DRIFT
    assert "negative_cash" in kinds(run)
    await rig.reconciler.accept(actor="owner", reason="left by trades by hand")
    for cash in (-12355, -12400):  # 45 dollars, 1.35 euros, are within the tolerance of 5
        rig.clock.advance(300)
        rig.broker.cash["TWD"] = (Decimal(cash), Decimal("0.03"))
        run = await rig.reconciler.run()
        assert (run.status, kinds(run)) == (ReconcileStatus.GREEN, ["negative_cash_accepted"])
    rig.clock.advance(300)
    rig.broker.cash["TWD"] = (Decimal(-12700), Decimal("0.03"))
    grown = await rig.reconciler.run()
    assert grown.status is ReconcileStatus.DRIFT
    assert "negative_cash" in kinds(grown)
    rig.broker.cash["TWD"] = (Decimal(-12400), None)  # no rate: no tolerance, and none is needed
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN


async def test_a_negative_balance_the_bot_could_convert_stays_drift_once_accepted(rig: Any) -> None:
    rig.broker.cash["GBP"] = (Decimal(-10), Decimal("1.19"))
    await rig.reconciler.accept(actor="owner", reason="test")
    rig.clock.advance(300)
    run = await rig.reconciler.run()
    assert run.status is ReconcileStatus.DRIFT
    assert "negative_cash" in kinds(run)


async def test_a_negative_balance_is_always_drift(rig: Any) -> None:
    rig.broker.cash["USD"] = (Decimal(-5), Decimal("0.86"))
    run = await rig.reconciler.run()
    assert "negative_cash" in kinds(run)
    assert run.status is ReconcileStatus.DRIFT


async def test_a_fill_of_an_instrument_nobody_describes_cannot_be_explained(rig: Any) -> None:
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN
    rig.clock.advance(1)
    stray = rig.broker.add_order(side="BUY", conid=999, coid=None)
    rig.broker.fill(stray.order_id)
    rig.clock.advance(rig.settings.execution.reconcile.grace_seconds + 1)
    run = await rig.reconciler.run()
    assert {"cash_unpriced", "foreign_fill"} <= set(
        kinds(run)
    )  # its own fill explains the position
    accepted = await rig.reconciler.accept(actor="owner", reason="my own trade", not_the_bots=True)
    assert accepted.status is ReconcileStatus.GREEN
    assert kinds(accepted) == ["accepted", "not_the_bots"]
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN
    # What the promotion gate reads: the findings of a drift and of an accept, with the contract.
    found = await rig.store(
        repo.account_checks, since=run.at, as_of=rig.clock.now + timedelta(days=1)
    )
    assert [check.status.value for check in found] == ["drift", "green", "green"]
    assert {f.conid for f in found[0].findings if f.kind == "foreign_fill"} == {999}
    assert [len(check.findings) for check in found[1:]] == [2, 0]


async def test_an_unlisted_order_with_a_final_status_settles_and_accept_needs_the_broker(
    rig: Any,
) -> None:
    stored, order_id = await placed(rig)
    rig.broker.orders[order_id].status = "Cancelled"
    rig.broker.orders[order_id].hidden_reads = 10  # no longer listed
    rig.clock.advance(rig.settings.execution.reconcile.grace_seconds + 1)
    run = await rig.reconciler.run()
    assert run.status is ReconcileStatus.GREEN, run.findings
    state = (await rig.book.get(stored.intent.intent_id)).intent.state
    assert state is IntentState.CANCELLED  # read by its id, and settled
    rig.broker.unavailable.add("ledger")
    refused = await rig.reconciler.accept(actor="owner", reason="test")
    assert refused.status is ReconcileStatus.INCOMPLETE


async def test_holdings_are_registered_to_their_sleeve_or_unmanaged(rig: Any) -> None:
    rig.broker.hold(EUR_ETF, "5", "EUR")  # held before the bot: unmanaged
    stored, order_id = await placed(rig, quantity="3")  # the bot's first fill of STOCK
    rig.broker.fill(order_id)
    await rig.store(repo.upsert_fills, list(await rig.client.trades()))
    run = await rig.reconciler.run()
    assert "holding_registered" in kinds(run)
    owner = await rig.store(repo.holding_assignment, EUR_ETF)
    assert owner.owner == UNMANAGED
    mine = await rig.store(repo.holding_assignment, STOCK)
    assert mine.owner is Sleeve.CORE
    assert stored.intent.sleeve is Sleeve.CORE


async def test_fills_the_store_never_recorded_are_drift(rig: Any) -> None:
    stored, order_id = await placed(rig, quantity="10")
    rig.broker.fill(order_id, "4")
    rig.broker.trades.clear()  # older than the trades IBKR still serves
    rig.clock.advance(rig.settings.execution.reconcile.grace_seconds + 1)
    run = await rig.reconciler.run()
    assert "fills_unreconciled" in kinds(run)
    state = (await rig.book.get(stored.intent.intent_id)).intent.state
    assert state is IntentState.PARTIALLY_FILLED


async def test_shadow_fills_and_flat_rows_are_not_reconciled(rig: Any) -> None:
    from obliskiq.domain.orders import Fill, OrderSide

    rig.broker.hold(EUR_ETF, "0", "EUR")  # a row IBKR still lists at zero
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN
    rig.clock.advance(1)
    shadow = Fill(
        execution_id="shadow-1",
        coid=None,
        conid=STOCK,
        side=OrderSide.BUY,
        quantity=Decimal(5),
        price=Decimal(100),
        commission=None,
        executed_at=rig.clock(),
        simulated=True,
    )
    await rig.store(repo.upsert_fills, [shadow])
    rig.clock.advance(1)
    run = await rig.reconciler.run()
    assert run.status is ReconcileStatus.GREEN, run.findings
    assert await rig.store(repo.holding_assignment, EUR_ETF) is None


async def test_an_unlisted_order_whose_status_cannot_be_read_is_drift(rig: Any) -> None:
    _, order_id = await placed(rig)
    rig.broker.orders[order_id].hidden_reads = 10
    rig.broker.status_unavailable = True
    rig.clock.advance(rig.settings.execution.reconcile.grace_seconds + 1)
    run = await rig.reconciler.run()
    assert "order_missing" in kinds(run)


async def test_a_position_that_moved_beside_a_recent_order_is_settling(rig: Any) -> None:
    await rig.hold(STOCK, "10")
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN
    rig.clock.advance(rig.settings.execution.reconcile.grace_seconds + 1)
    await placed(rig, quantity="3")  # an order of the instrument moved just now
    rig.broker.hold(STOCK, "13")  # its fill not reported yet
    run = await rig.reconciler.run()
    assert run.status is ReconcileStatus.GREEN, run.findings
    assert "position_settling" in kinds(run)


# ── the owner's recorded flows explain cash (Session 7) ──


async def _flow(rig: Any, flow: Any) -> Any:
    return await rig.store(capital_repo.record_flow, flow)


async def test_an_announced_deposit_explains_the_cash_it_brings_once(rig: Any) -> None:
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN
    deposit = await _flow(
        rig,
        Deposit(
            amount=Decimal(1000),
            currency="EUR",
            on=rig.clock().date(),
            recorded_at=rig.clock(),
            recorded_by="owner",
        ),
    )
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN  # not arrived: no gap
    eur, rate = rig.broker.cash["EUR"]
    rig.broker.cash["EUR"] = (eur + Decimal("1000.40"), rate)  # within the tolerance
    rig.clock.advance(1)
    arrived = await rig.reconciler.run()
    assert arrived.status is ReconcileStatus.GREEN
    assert "cash_flow_arrived" in kinds(arrived)
    assert "deposit F1" in arrived.findings[0].detail
    matched = await rig.store(capital_repo.get_flow, deposit.flow_id)
    assert matched.matched_at is not None
    rig.clock.advance(1)
    assert (await rig.reconciler.run()).findings == ()  # counted once, in the anchor now


async def test_a_recorded_withdrawal_explains_the_cash_that_left(rig: Any) -> None:
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN
    await _flow(
        rig,
        Withdrawal(
            amount=Decimal(300),
            currency="USD",
            on=rig.clock().date(),
            recorded_at=rig.clock(),
            recorded_by="owner",
        ),
    )
    usd, rate = rig.broker.cash["USD"]
    rig.broker.cash["USD"] = (usd - Decimal(300), rate)
    rig.clock.advance(1)
    run = await rig.reconciler.run()
    assert run.status is ReconcileStatus.GREEN
    assert "cash_flow_arrived" in kinds(run)


async def test_a_deposit_of_another_amount_does_not_explain_the_cash(rig: Any) -> None:
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN
    await _flow(
        rig,
        Deposit(
            amount=Decimal(500),
            currency="EUR",
            on=rig.clock().date(),
            recorded_at=rig.clock(),
            recorded_by="owner",
        ),
    )
    eur, rate = rig.broker.cash["EUR"]
    rig.broker.cash["EUR"] = (eur + Decimal(800), rate)
    rig.clock.advance(1)
    run = await rig.reconciler.run()
    assert run.status is ReconcileStatus.DRIFT
    assert "cash_unexplained" in kinds(run)
    (event,) = await rig.store(capital_repo.cash_events, pending_only=True)
    assert (event.currency, event.amount) == ("EUR", Decimal(800))


async def test_a_simulated_entry_never_claims_shares_the_broker_holds(rig: Any) -> None:
    from decimal import Decimal

    from obliskiq.domain.orders import ExecutionMode, Fill, OrderSide

    rig.broker.hold(STOCK, "5")  # the owner's own shares
    stored = await rig.intent(mode=ExecutionMode.SHADOW)
    shadow = Fill(
        execution_id="shadow-1",
        coid=stored.coid,
        conid=STOCK,
        side=OrderSide.BUY,
        quantity=Decimal(5),
        price=Decimal(100),
        commission=None,
        executed_at=rig.clock(),
        simulated=True,
    )
    await rig.store(repo.upsert_fills, [shadow])
    await rig.reconciler.register(STOCK)
    owner = await rig.store(repo.holding_assignment, STOCK)
    assert owner.owner == UNMANAGED  # D204


# ── an order's two sides, shown at different moments (DECISIONS D219) ──


async def test_a_first_buy_whose_position_is_not_shown_yet_settles_and_anchors_once_it_is(
    rig: Any,
) -> None:
    rig.broker.settle_cash = True
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN
    anchor = await rig.store(repo.reconciliation_anchor)
    rig.clock.advance(1)
    _, order_id = await placed(rig, quantity="5")
    rig.broker.fill(order_id)
    shown_later = rig.broker.positions.pop(STOCK)
    rig.clock.advance(1)
    settling = await rig.reconciler.run()
    assert settling.status is ReconcileStatus.GREEN
    assert "position_settling" in kinds(settling)
    # An anchor taken without the shares would call them a drift once they appear.
    assert await rig.store(repo.reconciliation_anchor) == anchor
    rig.broker.positions[STOCK] = shown_later
    rig.clock.advance(rig.settings.execution.reconcile.grace_seconds + 1)
    shown = await rig.reconciler.run()
    assert shown.status is ReconcileStatus.GREEN, shown.findings
    assert "position_settling" not in kinds(shown)
    assert await rig.store(repo.reconciliation_anchor) != anchor


async def test_a_first_buy_whose_position_never_appears_is_drift(rig: Any) -> None:
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN
    rig.clock.advance(1)
    _, order_id = await placed(rig, quantity="5")
    rig.broker.stale_positions = True
    rig.broker.fill(order_id)
    assert "position_settling" in kinds(await rig.reconciler.run())
    rig.clock.advance(rig.settings.execution.reconcile.grace_seconds + 1)
    run = await rig.reconciler.run()
    assert run.status is ReconcileStatus.DRIFT
    assert "position_mismatch" in kinds(run)


async def filled_unseen(rig: Any) -> tuple[Any, Any]:
    """A buy of five shares filled minutes before a green run that anchors, while neither the
    trades, the positions, the cash nor the order showed it: what IBKR lists later (its trade, its
    position)."""
    rig.broker.settle_cash = True
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN
    rig.clock.advance(1)
    _, order_id = await placed(rig, quantity="5")
    cash = dict(rig.broker.cash)
    rig.broker.fill(order_id)
    order = rig.broker.orders[order_id]
    shown = (rig.broker.trades.pop(), rig.broker.positions.pop(STOCK), rig.broker.cash, order)
    rig.broker.cash, order.status, order.filled = cash, "Submitted", Decimal(0)
    rig.clock.advance(rig.settings.execution.reconcile.grace_seconds + 1)
    before = await rig.store(repo.reconciliation_anchor)
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN
    after = await rig.store(repo.reconciliation_anchor)
    assert after != before
    assert after.compared_at == rig.clock()
    rig.clock.advance(rig.settings.execution.reconcile.grace_seconds + 1)
    return after, shown


def show(rig: Any, shown: Any, *, position: bool = True) -> None:
    trade, held, cash, order = shown
    if trade not in rig.broker.trades:
        rig.broker.trades.append(trade)
    order.status, order.filled = "Filled", Decimal(5)
    rig.broker.cash = cash
    if position:
        rig.broker.positions[STOCK] = held


async def valued(rig: Any) -> str | None:
    """Why the book could not be valued on the broker's positions of now."""
    said: str | None = await rig.store(
        out_of_step, ExecutionMode.PAPER, await rig.reader.positions(), pairs=frozenset()
    )
    return said


async def test_a_fill_the_broker_lists_after_a_green_run_is_no_mismatch(rig: Any) -> None:
    anchor, shown = await filled_unseen(rig)
    show(rig, shown)
    run = await rig.reconciler.run()
    assert run.status is ReconcileStatus.GREEN, run.findings
    assert kinds(run) == ["holding_registered"]
    (fill,) = await rig.store(repo.fills_for_conid, STOCK, since=OPEN, as_of=rig.clock())
    assert fill.executed_at < anchor.positions.observed_at < fill.recorded_at
    assert await valued(rig) is None
    # The next one starts from the shares: the fill is not counted twice.
    rig.clock.advance(rig.settings.execution.reconcile.grace_seconds + 1)
    later = await rig.reconciler.run()
    assert (later.status, later.findings) == (ReconcileStatus.GREEN, ())
    assert await valued(rig) is None


async def test_a_late_trade_whose_position_never_comes_is_drift_after_the_grace(rig: Any) -> None:
    anchor, shown = await filled_unseen(rig)
    show(rig, shown, position=False)
    run = await rig.reconciler.run()
    assert run.status is ReconcileStatus.GREEN, run.findings
    assert "position_settling" in kinds(run)  # the grace runs from when the trade was listed
    assert await rig.store(repo.reconciliation_anchor) == anchor
    rig.clock.advance(rig.settings.execution.reconcile.grace_seconds + 1)
    run = await rig.reconciler.run()
    assert run.status is ReconcileStatus.DRIFT
    assert "position_mismatch" in kinds(run)
    show(rig, shown)
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN


async def test_a_trade_made_by_hand_and_listed_late_is_still_not_the_bots(rig: Any) -> None:
    _, shown = await filled_unseen(rig)
    shown[0]["order_ref"] = None
    show(rig, shown)
    run = await rig.reconciler.run()
    assert run.status is ReconcileStatus.DRIFT
    assert "foreign_fill" in kinds(run)


async def test_what_the_owner_accepted_may_hold_a_fill_listed_later(rig: Any) -> None:
    """Nothing compared those reads, so a late trade is taken to be in them, as it was."""
    _, shown = await filled_unseen(rig)
    rig.broker.positions[STOCK] = shown[1]  # the shares show before their trade
    rig.broker.cash = shown[2]
    await rig.reconciler.accept(actor="owner", reason="they are mine")
    rig.clock.advance(rig.settings.execution.reconcile.grace_seconds + 1)
    show(rig, shown)
    run = await rig.reconciler.run()
    assert run.status is ReconcileStatus.GREEN, run.findings


async def test_shares_shown_before_their_trade_wait_for_it_and_are_never_unmanaged(
    rig: Any,
) -> None:
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN
    anchor = await rig.store(repo.reconciliation_anchor)
    rig.clock.advance(1)
    _, order_id = await placed(rig, quantity="5")
    rig.broker.fill(order_id)
    trade = rig.broker.trades.pop()
    rig.broker.orders[order_id].status = "Submitted"  # the order's row lags too
    rig.broker.orders[order_id].filled = Decimal(0)
    waiting = await rig.reconciler.run()
    assert "holding_waits" in kinds(waiting)
    assert await rig.store(repo.holding_assignment, STOCK) is None
    assert await rig.store(repo.reconciliation_anchor) == anchor
    rig.broker.trades.append(trade)
    rig.broker.orders[order_id].status = "Filled"
    rig.broker.orders[order_id].filled = Decimal(5)
    rig.clock.advance(1)
    assert "holding_registered" in kinds(await rig.reconciler.run())
    owner = await rig.store(repo.holding_assignment, STOCK)
    assert owner.owner is Sleeve.CORE


async def test_the_owners_shares_beside_an_entry_that_ended_unfilled_are_unmanaged(
    rig: Any,
) -> None:
    stored, order_id = await placed(rig, quantity="5")
    rig.broker.orders[order_id].status = "Cancelled"
    rig.broker.hold(STOCK, "7")  # bought by hand
    assert "holding_waits" in kinds(await rig.reconciler.run())  # it ended a moment ago
    assert (await rig.book.get(stored.intent.intent_id)).intent.state is IntentState.CANCELLED
    rig.clock.advance(rig.settings.execution.reconcile.grace_seconds + 1)
    assert "holding_registered" in kinds(await rig.reconciler.run())
    owner = await rig.store(repo.holding_assignment, STOCK)
    assert owner.owner == UNMANAGED


# ── edges a small change could move unseen (docs/AUDIT.md, Session 20a) ──


async def test_cash_beside_another_difference_is_not_told_as_cash_alone(rig: Any) -> None:
    rig.broker.cash["USD"] = (Decimal(0), Decimal("0.9"))
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN
    rig.broker.cash["USD"] = (Decimal(500), Decimal("0.9"))
    run = await rig.reconciler.run()
    assert kinds(run) == ["cash_unexplained"]
    assert rig.alerts[-1].case == "cash"
    rig.broker.add_order(side="BUY", conid=EUR_ETF)
    run = await rig.reconciler.run()
    assert {"cash_unexplained", "foreign_order"} <= set(kinds(run))
    assert rig.alerts[-1].case == ""


async def test_an_order_whose_answer_was_lost_is_missing_once_the_grace_is_over(rig: Any) -> None:
    stored = await rig.staged()
    clearance = await rig.gate.clear(stored.intent)
    assert isinstance(clearance, PretradeClearance), clearance
    rig.broker.respond_next = httpx.Response(500, json={"error": "internal server error"})
    answer = await rig.boundary.place(stored.intent.intent_id, clearance)
    assert answer.status is PlacementStatus.UNKNOWN
    rig.clock.advance(rig.settings.execution.reconcile.grace_seconds + 1)
    assert "order_missing" in kinds(await rig.reconciler.run())


async def test_another_hands_part_filled_order_and_a_conversion_owe_no_fills(rig: Any) -> None:
    """Only the bot's own orders in shares are held against the fills on record: a conversion is
    checked by the cash it moved, and IBKR may state its size in either currency."""
    rig.broker.add_order(side="BUY", conid=EUR_ETF).filled = Decimal(3)
    rig.broker.add_order(
        side="SELL", conid=EURUSD, coid="a-conversion", sec_type="CASH", quantity="1000"
    ).filled = Decimal(400)
    assert "fills_unreconciled" not in kinds(await rig.reconciler.run())


async def test_a_trade_by_hand_in_the_very_second_of_a_run_is_heard_of(rig: Any) -> None:
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN
    rig.broker.trade_clock = rig.clock
    rig.broker.fill(rig.broker.add_order(side="BUY", quantity="2").order_id)
    await rig.store(repo.upsert_fills, await rig.client.trades(), at=rig.clock())
    rig.clock.advance(rig.settings.execution.reconcile.grace_seconds + 1)
    assert "foreign_fill" in kinds(await rig.reconciler.run())


async def test_a_trade_made_long_ago_and_listed_now_is_not_still_settling(rig: Any) -> None:
    """The bot was off when it traded: the grace runs from the trade, not from when it was read."""
    _, order_id = await placed(rig, quantity="5")
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN
    rig.clock.advance(60)
    rig.broker.trade_clock = rig.clock
    rig.broker.stale_positions = True
    rig.broker.fill(order_id)
    rig.clock.advance(rig.settings.execution.reconcile.grace_seconds + 1)
    run = await rig.reconciler.run()
    assert "cash_unexplained" in kinds(run)  # its cash should have moved by now
    assert "cash_settling" not in kinds(run)


async def test_a_loan_from_nothing_is_not_one_the_owner_accepted(rig: Any) -> None:
    rig.broker.cash["ZAR"] = (Decimal(0), Decimal("0.05"))
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN
    rig.broker.cash["ZAR"] = (Decimal("-0.5"), Decimal("0.05"))  # within the tolerance
    assert "negative_cash" in kinds(await rig.reconciler.run())


@pytest.mark.parametrize("rate", [None, "0", "-1"])
async def test_a_rate_that_says_nothing_gives_no_tolerance(rig: Any, rate: str | None) -> None:
    assert rig.reconciler._margin(None if rate is None else Decimal(rate)) == 0


@pytest.mark.parametrize(
    ("moved", "gap"),
    [("0", None), ("-501", None), ("300", "300"), ("-700", "-199"), ("-300", "201")],
    ids=["already in it", "after it", "above both", "below both", "between them"],
)
async def test_cash_around_a_trade_in_the_very_second_of_a_run(
    rig: Any, moved: str, gap: str | None
) -> None:
    """Five shares at 100 and a dollar of cost in the second of the anchor: its cash may hold them
    or not. A difference beyond both is counted from the nearest, one between them from the lower,
    and the owner classifies that figure."""
    rig.broker.cash["USD"] = (Decimal(5000), Decimal("0.9"))
    _, order_id = await placed(rig, quantity="5")
    assert (await rig.reconciler.run()).status is ReconcileStatus.GREEN
    rig.broker.trade_clock = rig.clock
    rig.broker.fill(order_id)
    await rig.store(repo.upsert_fills, await rig.client.trades(), at=rig.clock())
    rig.broker.cash["USD"] = (Decimal(5000) + Decimal(moved), Decimal("0.9"))
    rig.clock.advance(rig.settings.execution.reconcile.grace_seconds + 1)
    run = await rig.reconciler.run()
    events = await rig.store(capital_repo.cash_events)
    assert [event.amount for event in events] == ([] if gap is None else [Decimal(gap)])
    assert ("cash_unexplained" in kinds(run)) is (gap is not None)


async def test_the_cash_of_a_trade_listed_late_settles_from_when_it_was_listed(rig: Any) -> None:
    _, shown = await filled_unseen(rig)
    cash = dict(rig.broker.cash)
    show(rig, shown)
    rig.broker.cash = cash  # the trade and its shares are there, the money not yet
    run = await rig.reconciler.run()
    assert run.status is ReconcileStatus.GREEN, run.findings
    assert "cash_settling" in kinds(run)
