"""Helpers for the tests of what reads the ideas' record: a thesis approved, its fills, the closes
that value it and the capital its book had (H13's record, the loss brake).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Mapping
from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import uuid7

from core_rig import seed_closes, seed_vehicle
from thesis_rig import EMIM_CONID, instrument, thesis

from obliskiq.domain.analyst import (
    UNSTORED_CALL,
    AnalystCall,
    CallKind,
    DraftOutcome,
    DraftRecord,
)
from obliskiq.domain.orders import (
    ExecutionMode,
    Fill,
    IntentRole,
    IntentState,
    LimitPrice,
    OrderIntent,
    OrderSide,
    OrderTerms,
    Sleeve,
    TimeInForce,
)
from obliskiq.domain.sources import ExtractionStatus
from obliskiq.domain.thesis import ThesisState
from obliskiq.store import analyst as analyst_repo
from obliskiq.store import orders as order_repo
from obliskiq.store import theses as thesis_repo
from obliskiq.store.db import Store
from obliskiq.store.h13 import BookCapital, record_book_capital

D = Decimal


def filled(
    store: Store,
    *,
    thesis_id: int,
    mode: ExecutionMode,
    side: OrderSide,
    at: datetime,
    price: str,
    quantity: str = "10",
    conid: int = EMIM_CONID,
    simulated: bool | None = None,
    commission: str = "1",
) -> None:
    """One fill of a thesis, of an intent of its own."""
    intent_id = uuid7()
    intent = OrderIntent(
        intent_id=intent_id,
        sleeve=Sleeve.SATELLITE,
        thesis_id=f"T{thesis_id}",
        role=IntentRole.ENTRY if side is OrderSide.BUY else IntentRole.EXIT,
        terms=OrderTerms(
            conid=conid,
            side=side,
            quantity=D(quantity),
            price=LimitPrice(limit=D(price)),
            tif=TimeInForce.DAY,
            venue="AEB",
        ),
        reason="test",
        mode=mode,
        approval_required=False,
        created_at=at,
        expires_at=at + timedelta(hours=8),
        state=IntentState.FILLED,
    )
    order_repo.insert_intent(store, intent, coid=str(intent_id), at=at)
    order_repo.upsert_fills(
        store,
        [
            Fill(
                execution_id=f"x-{intent_id}",
                coid=str(intent_id),
                conid=conid,
                side=side,
                quantity=D(quantity),
                price=D(price),
                commission=D(commission),
                executed_at=at,
                simulated=mode is ExecutionMode.SHADOW if simulated is None else simulated,
            )
        ],
    )


def bought(
    store: Store,
    *,
    mode: ExecutionMode,
    at: datetime,
    price: str,
    quantity: str,
    conid: int = EMIM_CONID,
    symbol: str = "EMIM",
    currency: str = "EUR",
) -> int:
    """An idea approved an hour before ``at`` and bought then, without a commission."""
    approved = at - timedelta(hours=1)
    stored = thesis_repo.insert_thesis(
        store,
        thesis(
            created_at=approved,
            enter_by=at.date() + timedelta(days=20),
            horizon=at.date() + timedelta(days=200),
            instrument=instrument(conid=conid, symbol=symbol, currency=currency),
        ),
        actor="owner",
    )
    thesis_repo.approve(
        store,
        stored.thesis_id,
        mode=mode,
        size_base=D(price) * D(quantity),
        at=approved,
        actor="test",
        detail="approved",
    )
    thesis_repo.move(
        store, stored.thesis_id, ThesisState.ACTIVE, at=at, actor="test", detail="bought"
    )
    filled(
        store,
        thesis_id=stored.thesis_id,
        mode=mode,
        side=OrderSide.BUY,
        at=at,
        price=price,
        quantity=quantity,
        conid=conid,
        commission="0",
    )
    return stored.thesis_id


def sold(store: Store, thesis_id: int, *, at: datetime, price: str, quantity: str) -> None:
    """The idea's exit, filled at ``at``, and the idea closed."""
    held = thesis_repo.get_thesis(store, thesis_id)
    assert held is not None
    assert held.mode is not None
    assert held.instrument.conid is not None
    filled(
        store,
        thesis_id=thesis_id,
        mode=held.mode,
        side=OrderSide.SELL,
        at=at,
        price=price,
        quantity=quantity,
        conid=held.instrument.conid,
        commission="0",
    )
    thesis_repo.move(store, thesis_id, ThesisState.CLOSED, at=at, actor="test", detail="target")


def capital(store: Store, mode: ExecutionMode, on: date, value: str, at: datetime) -> None:
    """The ideas' capital the day's first cycle read."""
    record_book_capital(store, BookCapital(mode, on, D(value), at))


def closes_of(
    store: Store, closes: Mapping[date, float], conid: int = EMIM_CONID, symbol: str = "EMIM"
) -> None:
    seed_vehicle(store, conid, symbol)
    seed_closes(store, conid, closes)


def ideas_fell(
    store: Store,
    mode: ExecutionMode,
    at: datetime,
    share: str,
    *,
    days: int = 1,
    conid: int = EMIM_CONID,
    symbol: str = "EMIM",
) -> None:
    """The ideas ``share`` below their only high: all of a capital of 1,000 in one idea bought at
    100 ``days + 1`` days ago, whose close of today is that much lower. The book's own closes are
    the caller's."""
    start = at - timedelta(days=days + 1)
    capital(store, mode, start.date(), "1000", start)
    bought(store, mode=mode, at=start, price="100", quantity="10", conid=conid, symbol=symbol)
    history = {(start + timedelta(days=i)).date(): 100.0 for i in range(days + 1)}
    closes_of(store, history | {at.date(): float(100 * (1 - D(share)))}, conid, symbol)


def written_by(store: Store, thesis_id: int, model: str, at: datetime) -> None:
    """The analyst's call and draft that wrote the idea."""
    made = analyst_repo.record_call(
        store,
        AnalystCall(
            call_id=UNSTORED_CALL,
            kind=CallKind.DRAFTS,
            thesis_id=None,
            as_of=at.date(),
            sheet_hash="a" * 64,
            produced_at=at,
            provider="gemini",
            model_id=model,
            prompt_version=1,
            prompt_hash="b" * 64,
            status=ExtractionStatus.OK,
            attempts=1,
            output="{}",
            error=None,
            input_tokens=1,
            output_tokens=1,
            cost_usd=0.0,
        ),
    )
    analyst_repo.record_drafts(
        store,
        [
            DraftRecord(
                call_id=made.call_id,
                seq=1,
                draft="{}",
                facts="[]",
                outcome=DraftOutcome.ACCEPTED,
                reason=None,
                thesis_id=thesis_id,
            )
        ],
    )
