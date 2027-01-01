"""The owner's cash-flow ledger: deposits, dated withdrawals and their reservations, and the
classification of a broker cash change nothing explains (MASTER_PLAN §5.15).

* **A deposit** ("I added 1,237.57 € to your cash") raises managed capital — in mode ``cap`` at
  once, in the book; in mode ``whole_account`` through the NAV once the money lands — and is
  deployed toward the targets, optionally in tranches (``capital/deploy.py``).
* **A reservation** ("in 15 days I need 1,000 €") makes investable capital drop at once; the
  reservation planner raises the cash before the due date.
* **A withdrawal** closes a reservation when the owner takes the money.
* **A classification** explains a pending cash event (a dividend, interest, a fee, a deposit the
  owner did not announce): reconciliation then counts it and lifts the freeze on new buys. Of a
  dividend or of interest the owner may also say the day it was paid, the income before tax and the
  tax its source kept (:meth:`CashLedger.terms`), which the tax record counts (``tax/entries.py``).

Records are kept, never deleted: a flow the broker has not shown may be cancelled, one it shows
reclassified (cancelled and replaced by the same amount under another kind), an open reservation
cancelled, each audited. Ids are shown with a letter: ``R`` a reservation, ``F`` a
flow, ``E`` a cash event.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from ..domain.capital import (
    Adjustment,
    AdjustmentKind,
    CashEvent,
    CashEventState,
    CashFlow,
    Deposit,
    ReservationState,
    Withdrawal,
    WithdrawalReservation,
)
from ..domain.tax import IncomeTerms
from ..errors import ObliskError, StoreError
from ..store import capital as repo
from ..store import tax_entries as entry_repo
from ..store.db import Store
from ..store.worker import StoreWorker
from ..util.timeutil import utc_now

ZERO = Decimal(0)

type RecordKind = Literal["reservation", "flow", "event"]
type Classification = AdjustmentKind | Literal["deposit", "withdrawal"]

#: What may carry the terms of an income: its day, its amount before tax and the tax kept of it.
_INCOME = (AdjustmentKind.DIVIDEND, AdjustmentKind.INTEREST)

#: The letter before each kind of record's number.
PREFIXES: dict[str, RecordKind] = {"R": "reservation", "F": "flow", "E": "event"}


class LedgerRefusal(ObliskError):
    """An owner's ledger command that cannot be carried out, and why."""


def parse_record_id(text: str) -> tuple[RecordKind, int]:
    """``R3`` → (reservation, 3); a bare number is refused, since the kinds share numbers."""
    cleaned = text.strip().upper()
    kind = PREFIXES.get(cleaned[:1])
    number = cleaned[1:]
    if kind is None or not number.isdigit() or int(number) < 1:
        raise LedgerRefusal(
            f"{text!r} is not a record id: write R<number> for a reservation, F<number> for a "
            "flow or E<number> for a cash event, as `obliskiq cash list` shows them"
        )
    return kind, int(number)


def record_label(kind: RecordKind, number: int | None) -> str:
    letter = next(key for key, value in PREFIXES.items() if value == kind)
    return f"{letter}{number}"


@dataclass(frozen=True, slots=True)
class LedgerSnapshot:
    """What `obliskiq cash list` shows."""

    reservations: tuple[WithdrawalReservation, ...]
    flows: tuple[CashFlow, ...]
    events: tuple[CashEvent, ...]


def _positive(amount: Decimal, what: str) -> Decimal:
    if not amount.is_finite() or amount <= ZERO:
        raise LedgerRefusal(f"{what} must be a positive amount, got {amount}")
    return amount


def _classification_of(flow: CashFlow) -> Classification:
    if isinstance(flow, Adjustment):
        return flow.category
    return "deposit" if isinstance(flow, Deposit) else "withdrawal"


def _explaining(
    signed: Decimal,
    kind: Classification,
    common: dict[str, Any],
    *,
    label: str,
    event_id: int | None,
) -> CashFlow:
    """The flow of ``kind`` for a signed cash change: a deposit or a withdrawal takes the sign it
    must have, an adjustment keeps the amount as it is."""
    if kind == "deposit":
        if signed <= ZERO:
            raise LedgerRefusal(f"{label} is money out; it is not a deposit")
        return Deposit.model_validate(common | {"amount": signed})
    if kind == "withdrawal":
        if signed >= ZERO:
            raise LedgerRefusal(f"{label} is money in; it is not a withdrawal")
        return Withdrawal.model_validate(common | {"amount": -signed})
    return Adjustment.model_validate(
        common | {"category": AdjustmentKind(kind), "amount": signed, "event_id": event_id}
    )


class CashLedger:
    """Records the owner's flows and reservations, each checked before it is written."""

    def __init__(
        self, worker: StoreWorker, *, base_currency: str, now: Callable[[], datetime] = utc_now
    ) -> None:
        self._worker = worker
        self._base = base_currency
        self._now = now

    # ── building records (nothing is written) ──

    def deposit(
        self,
        amount: Decimal,
        *,
        currency: str | None,
        on: date | None,
        actor: str,
        note: str | None,
    ) -> Deposit:
        at = self._now()
        day = at.date() if on is None else on
        if day > at.date():
            raise LedgerRefusal("a deposit is recorded once it is made, not before")
        try:
            return Deposit(
                amount=_positive(amount, "a deposit"),
                currency=currency or self._base,
                on=day,
                recorded_at=at,
                recorded_by=actor,
                note=note,
            )
        except ValueError as exc:
            raise LedgerRefusal(str(exc)) from None

    def reservation(
        self, amount: Decimal, *, currency: str | None, by: date, reason: str | None, actor: str
    ) -> WithdrawalReservation:
        at = self._now()
        if by < at.date():
            raise LedgerRefusal(f"a withdrawal due on {by.isoformat()} is already past")
        try:
            return WithdrawalReservation(
                amount=_positive(amount, "a withdrawal"),
                currency=currency or self._base,
                due_date=by,
                reason=reason or "withdrawal",
                created_at=at,
                created_by=actor,
                updated_at=at,
            )
        except ValueError as exc:
            raise LedgerRefusal(str(exc)) from None

    # ── writing ──

    async def record_deposit(self, deposit: Deposit) -> Deposit:
        made = await self._worker.run(repo.record_flow, deposit)
        assert isinstance(made, Deposit)
        return made

    async def record_reservation(self, reservation: WithdrawalReservation) -> WithdrawalReservation:
        return await self._worker.run(repo.record_reservation, reservation)

    async def open_reservation(self, reservation_id: int) -> WithdrawalReservation:
        reservation = await self._worker.run(repo.get_reservation, reservation_id)
        if reservation is None:
            raise LedgerRefusal(f"there is no reservation R{reservation_id}")
        if reservation.state is not ReservationState.OPEN:
            raise LedgerRefusal(f"reservation R{reservation_id} is {reservation.state.value}")
        return reservation

    def withdrawal_for(self, reservation: WithdrawalReservation, *, actor: str) -> Withdrawal:
        """The withdrawal that ends ``reservation`` today (nothing is written)."""
        at = self._now()
        return Withdrawal(
            amount=reservation.amount,
            currency=reservation.currency,
            on=at.date(),
            recorded_at=at,
            recorded_by=actor,
            reservation_id=reservation.reservation_id,
            note=reservation.reason,
        )

    async def record_withdrawal(self, withdrawal: Withdrawal) -> Withdrawal:
        """Record the withdrawal and close its reservation, together."""
        reservation_id = withdrawal.reservation_id
        if reservation_id is None:
            raise LedgerRefusal("a withdrawal ends a reservation")
        at = self._now()

        def write(store: Store) -> CashFlow:
            with store.transaction():
                repo.change_reservation(
                    store,
                    reservation_id,
                    at=at,
                    actor=withdrawal.recorded_by,
                    detail=f"withdrawn: {withdrawal.amount} {withdrawal.currency}",
                    state=ReservationState.WITHDRAWN,
                )
                return repo.record_flow(store, withdrawal)

        try:
            made = await self._worker.run(write)
        except StoreError as exc:
            raise LedgerRefusal(str(exc)) from None
        assert isinstance(made, Withdrawal)
        return made

    async def cancel(self, kind: RecordKind, number: int, *, actor: str) -> str:
        """Cancel an open reservation or a flow the broker has not shown; what was done."""
        at = self._now()
        try:
            if kind == "reservation":
                await self.open_reservation(number)
                await self._worker.run(
                    lambda store: repo.change_reservation(
                        store,
                        number,
                        at=at,
                        actor=actor,
                        detail="cancelled by the owner",
                        state=ReservationState.CANCELLED,
                    )
                )
                return f"reservation R{number} cancelled: investable capital is restored"
            if kind == "flow":
                await self._worker.run(repo.cancel_flow, number, at=at)
                return f"flow F{number} cancelled"
        except StoreError as exc:
            raise LedgerRefusal(str(exc)) from None
        raise LedgerRefusal("a cash event is not cancelled; classify it (`obliskiq cash classify`)")

    async def pending_event(self, event_id: int) -> CashEvent:
        event = await self._worker.run(repo.get_cash_event, event_id)
        if event is None:
            raise LedgerRefusal(f"there is no cash event E{event_id}")
        if event.state is not CashEventState.PENDING:
            raise LedgerRefusal(f"cash event E{event_id} is already classified")
        return event

    def classification(
        self, event: CashEvent, kind: Classification, *, actor: str, in_book: bool, note: str | None
    ) -> CashFlow:
        """The flow that explains ``event`` (nothing is written): an adjustment of its amount, or
        a deposit or withdrawal the broker already shows."""
        at = self._now()
        common: dict[str, Any] = {
            "currency": event.currency,
            "on": at.date(),
            "recorded_at": at,
            "recorded_by": actor,
            "matched_at": at,
            "in_book": in_book,
            "note": note,
        }
        return _explaining(
            event.amount, kind, common, label=f"E{event.event_id}", event_id=event.event_id
        )

    async def matched_flow(self, flow_id: int) -> CashFlow:
        """A live flow the broker's cash shows, which `reclassify` may replace."""
        flow = await self._worker.run(repo.get_flow, flow_id)
        if flow is None:
            raise LedgerRefusal(f"there is no flow F{flow_id}")
        if not flow.live:
            raise LedgerRefusal(f"flow F{flow_id} is cancelled")
        if flow.matched_at is None:
            raise LedgerRefusal(
                f"flow F{flow_id} is not shown by the broker's cash: cancel it "
                "(`cash cancel`) and record it again"
            )
        if isinstance(flow, Withdrawal) and flow.reservation_id is not None:
            raise LedgerRefusal(f"flow F{flow_id} closed reservation R{flow.reservation_id}")
        return flow

    def reclassification(
        self,
        flow: CashFlow,
        kind: Classification,
        *,
        actor: str,
        in_book: bool | None,
        note: str | None,
        restated: bool = False,
    ) -> CashFlow:
        """The flow that replaces ``flow`` under another classification or book, or the same with
        other terms (``restated``); nothing is written. It keeps the amount, currency, day and
        broker match and is recorded now. ``in_book`` ``None`` keeps the flow's book."""
        book = flow.in_book if in_book is None else in_book
        if _classification_of(flow) == kind and book == flow.in_book and not restated:
            where = "in" if book else "outside"
            raise LedgerRefusal(f"flow F{flow.flow_id} is already a {kind} {where} the book")
        replaces = f"replaces F{flow.flow_id} ({_classification_of(flow)})"
        common: dict[str, Any] = {
            "currency": flow.currency,
            "on": flow.on,
            "recorded_at": self._now(),
            "recorded_by": actor,
            "matched_at": flow.matched_at,
            "in_book": book,
            "note": replaces if note is None else f"{replaces}: {note}",
        }
        event_id = flow.event_id if isinstance(flow, Adjustment) else None
        return _explaining(flow.signed, kind, common, label=f"F{flow.flow_id}", event_id=event_id)

    def terms(
        self,
        flow: CashFlow,
        *,
        on: date | None,
        gross: Decimal | None,
        withheld: Decimal | None,
        country: str | None,
        seen: date,
        known: IncomeTerms | None = None,
    ) -> IncomeTerms | None:
        """What the owner says of the income ``flow`` shows; ``None`` when they said nothing. What
        they leave out is as in ``known``, what they said before, else worked out from the amount
        the cash showed on ``seen``: that amount is what arrived after the tax, or the whole income
        when the tax left the account on its own."""
        said = any(one is not None for one in (on, gross, withheld, country))
        income = isinstance(flow, Adjustment) and flow.category in _INCOME and flow.signed > ZERO
        if not income:
            if said:
                raise LedgerRefusal(
                    "a day, an amount before tax and a tax withheld are said of a dividend or of "
                    "interest received"
                )
            return None
        if not said:
            return known
        arrived = flow.signed
        if gross is None and withheld is None and known is not None:
            gross, withheld = known.gross, known.withheld
        if gross is None:
            gross = arrived + (withheld or ZERO)
        elif withheld is None:
            withheld = gross - arrived
        kept = withheld or ZERO
        source = country or (None if known is None else known.source_country)
        if kept < ZERO or arrived not in (gross - kept, gross):
            raise LedgerRefusal(
                f"{gross} before tax less {kept} withheld is not the {arrived} {flow.currency} the "
                "cash showed, and neither is the whole of it"
            )
        if kept > ZERO and source is None:
            raise LedgerRefusal("say which country kept the tax (--country, two letters: US)")
        if on is not None and on > self._now().date():
            raise LedgerRefusal("income is recorded once it is paid, not before")
        try:
            return IncomeTerms(
                received_on=on or (seen if known is None else known.received_on),
                gross=gross,
                withheld=kept,
                source_country=source,
            )
        except ValueError as exc:
            raise LedgerRefusal(str(exc)) from None

    async def known_terms(self, flow: CashFlow) -> IncomeTerms | None:
        """What the owner said before of the income ``flow`` shows."""
        said = await self._worker.run(entry_repo.income_terms)
        return None if flow.flow_id is None else said.get(flow.flow_id)

    async def seen_on(self, flow: CashFlow) -> date:
        """The day the broker's cash first showed ``flow``, else its own day."""
        event_id = flow.event_id if isinstance(flow, Adjustment) else None
        event = None if event_id is None else await self._worker.run(repo.get_cash_event, event_id)
        return flow.on if event is None else event.detected_at.date()

    async def _write(
        self, record: Callable[[Store], CashFlow], terms: IncomeTerms | None
    ) -> CashFlow:
        """Record a flow with its terms, together."""

        def write(store: Store) -> CashFlow:
            with store.transaction():
                made = record(store)
                if terms is not None:
                    assert made.flow_id is not None  # the store has just given it one
                    entry_repo.record_terms(store, made.flow_id, terms)
                return made

        try:
            return await self._worker.run(write)
        except StoreError as exc:
            raise LedgerRefusal(str(exc)) from None

    async def reclassify(
        self, flow: CashFlow, replacement: CashFlow, terms: IncomeTerms | None = None
    ) -> CashFlow:
        """Cancel ``flow`` and record ``replacement``, together."""
        flow_id = flow.flow_id
        if flow_id is None:  # a stored flow always has one
            raise LedgerRefusal("the flow has no id")
        at = self._now()
        return await self._write(
            lambda store: repo.reclassify_flow(store, flow_id, replacement, at=at), terms
        )

    async def classify(
        self, event: CashEvent, flow: CashFlow, *, actor: str, terms: IncomeTerms | None = None
    ) -> CashFlow:
        event_id = event.event_id
        if event_id is None:  # a stored event always has one
            raise LedgerRefusal("the cash event has no id")
        at = self._now()
        return await self._write(
            lambda store: repo.classify_event(store, event_id, flow, at=at, actor=actor), terms
        )

    async def snapshot(self) -> LedgerSnapshot:
        return LedgerSnapshot(
            reservations=tuple(await self._worker.run(repo.reservations)),
            flows=tuple(await self._worker.run(repo.cash_flows)),
            events=tuple(await self._worker.run(repo.cash_events)),
        )
