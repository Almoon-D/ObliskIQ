"""The capped book's own cash (``capital.mode: cap``, MASTER_PLAN §5.15).

The book starts at ``capital.cap_base``; the owner's flows that count toward it and its own fills
move its cash. The account usually holds far more, so the account's cash says nothing of what the
book can pay: the pre-trade gate, the currency manager and reconciliation read the book's own
here, and the capital reader (``capital/managed.py``) the same (DECISIONS D211, D220).

**A conversion is the book's only as far as its money is** (DECISIONS D220). One out of the base
currency funds the book's buys and counts whole. One back into it counts up to what the book held
in the currency sold; the rest converted the account's other money. One a connectivity test made
(:data:`TEST_CONVERSION`) is the owner's and counts for nothing. So a recorded conversion never
leaves the book owing a currency it did not spend, whatever was sold with it.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections import deque
from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, date, datetime, time
from decimal import Decimal

from ..config.schema import ObliskConfig
from ..domain.capital import CashFlow, ReservationState
from ..domain.orders import ExecutionMode, IntentRole, OrderSide
from ..store import capital as capital_repo
from ..store import orders as repo
from ..store.db import Store
from ..store.orders import IntentFill
from ..store.worker import StoreWorker
from .account import AccountReader, CashRead, rate_to_base
from .fill_cash import fill_cash, pair_of
from .instruments import InstrumentDirectory

ZERO = Decimal(0)

#: The reason a conversion of the owner's connectivity tests carries (``live_test.py``): how the
#: book tells it from its own.
TEST_CONVERSION = "execution test"


def is_test_conversion(entry: IntentFill) -> bool:
    """Whether a fill is a conversion one of the owner's connectivity tests made: their money,
    never the book's."""
    return entry.role is IntentRole.CONVERSION and entry.reason == TEST_CONVERSION


def is_shadow_family(mode: ExecutionMode) -> bool:
    return mode is ExecutionMode.SHADOW


def book_fills(fills: Sequence[IntentFill], mode: ExecutionMode) -> list[IntentFill]:
    """The fills of the book in ``mode``: shadow's simulated fills, or the broker's real ones.
    The fill says which, not its intent's mode: shadow still places the broker's protective
    stops (DECISIONS D204), and what one sells moved the broker's book (D223)."""
    shadow = is_shadow_family(mode)
    return [f for f in fills if f.fill.simulated == shadow]


def _valued(amounts: Mapping[str, Decimal], rates: Mapping[str, Decimal]) -> Decimal | str:
    total = ZERO
    for currency, amount in sorted(amounts.items()):
        if amount == ZERO:
            continue
        rate = rates.get(currency)
        if rate is None:
            return f"the book's {currency} has no rate to the base currency"
        total += amount * rate
    return total


def _receive(cash: dict[str, Decimal], flow: CashFlow) -> None:
    cash[flow.currency] = cash.get(flow.currency, ZERO) + flow.signed


class CappedBook:
    """Reads the capped book's cash. ``cash`` and ``spendable`` run on the store's thread, so the
    gate reads them inside the transaction that records its clearance."""

    def __init__(self, settings: ObliskConfig, *, directory: InstrumentDirectory) -> None:
        self._cap = settings.capital.cap_base
        self._base = settings.account.base_currency
        self._pairs = tuple(settings.execution.currency.pairs)
        self._raise_days = settings.capital.reservations.raise_days
        self._directory = directory
        #: Whether the bot manages a capped book; otherwise the account's cash is the book's.
        self.applies = settings.capital.mode == "cap"

    def cash(self, store: Store, mode: ExecutionMode, *, as_of: date) -> dict[str, Decimal] | str:
        """The book's cash by currency: the start, the in-book flows and what its fills moved;
        why, when a fill's cash cannot be known."""
        cap = self._cap
        assert cap is not None  # the schema requires a cap_base in mode cap
        cash: dict[str, Decimal] = {self._base: cap}
        flows = deque(
            sorted(
                (f for f in capital_repo.cash_flows(store, as_of=as_of) if f.live and f.in_book),
                key=lambda flow: flow.on,
            )
        )
        for entry in book_fills(repo.intent_fills(store), mode):  # oldest first
            fill = entry.as_traded  # the money moved, whatever a share is today
            while flows and flows[0].on <= fill.executed_at.date():
                _receive(cash, flows.popleft())
            moved = fill_cash(fill, directory=self._directory, pairs=self._pairs, base=self._base)
            if moved is None:
                return f"fill {fill.execution_id} on conid {fill.conid} cannot be priced in cash"
            pair = pair_of(fill.conid, self._pairs)
            if pair is not None:
                sold = pair.quote if fill.side is OrderSide.BUY else pair.base
                moved = self._own_part(entry, moved, sold, cash)
            for currency, amount in moved.items():
                cash[currency] = cash.get(currency, ZERO) + amount
        for flow in flows:
            _receive(cash, flow)
        return cash

    def _own_part(
        self,
        entry: IntentFill,
        moved: dict[str, Decimal],
        sold: str,
        cash: Mapping[str, Decimal],
    ) -> dict[str, Decimal]:
        """What of a conversion's fill, which ``sold`` a currency, moved the book's money, its
        commission in proportion, given the ``cash`` it held then."""
        if is_test_conversion(entry):
            return {}
        if sold == self._base:
            return moved
        spent, held = -moved[sold], max(ZERO, cash.get(sold, ZERO))
        if held >= spent:
            return moved
        return {
            currency: -held if currency == sold else change * held / spent
            for currency, change in moved.items()
        }

    async def own(
        self, worker: StoreWorker, mode: ExecutionMode, cash: CashRead, *, as_of: date
    ) -> dict[str, Decimal] | str:
        """What the account holds of each currency that is the book's: under the cap no more than
        the book holds itself, and nothing where it owes."""
        held = {line.currency: line.cash for line in cash.lines}
        if not self.applies:
            return held
        own = await worker.run(self.cash, mode, as_of=as_of)
        if isinstance(own, str):
            return own
        return {
            currency: min(amount, max(ZERO, own.get(currency, ZERO)))
            for currency, amount in held.items()
        }

    async def usable(
        self, worker: StoreWorker, mode: ExecutionMode, cash: CashRead, *, as_of: date
    ) -> dict[str, Decimal] | str:
        """What the trades of ``mode`` may use of each currency the account holds without a
        conversion: the book's own (:meth:`own`). The shadow book converts nothing (DECISIONS
        D52), so it goes by the account's cash."""
        if is_shadow_family(mode):
            return {line.currency: line.cash for line in cash.lines}
        return await self.own(worker, mode, cash, as_of=as_of)

    def _moved_by(self, conid: int) -> Collection[str]:
        """The currencies a fill of ``conid`` moves; none for a contract nobody describes."""
        pair = pair_of(conid, self._pairs)
        if pair is not None:
            return (pair.base, pair.quote)
        instrument = self._directory.describe(conid)
        return () if instrument is None else (instrument.currency,)

    def idle_since(
        self, store: Store, mode: ExecutionMode, currency: str, *, as_of: datetime
    ) -> datetime | None:
        """Since when the money in ``currency`` has lain still: the last fill or flow that moved
        it, else the first cash read that showed any. ``None``: nothing says."""
        moves = [
            datetime.combine(flow.on, time(), tzinfo=UTC)
            for flow in capital_repo.cash_flows(store, as_of=as_of.date())
            if flow.live and flow.in_book and flow.currency == currency
        ]
        moves += [
            entry.fill.executed_at
            for entry in book_fills(repo.intent_fills(store), mode)
            if entry.fill.executed_at <= as_of
            and not is_test_conversion(entry)
            and currency in self._moved_by(entry.fill.conid)
        ]
        if moves:
            return max(moves)
        return repo.cash_first_held(store, currency, as_of=as_of)

    def _reserved(self, store: Store, *, as_of: date) -> dict[str, Decimal]:
        """The withdrawals being raised on ``as_of``, by currency: until its window opens, a
        withdrawal's money stays invested (``capital/managed.py``)."""
        reserved: dict[str, Decimal] = {}
        for reservation in capital_repo.reservations(store, [ReservationState.OPEN]):
            if reservation.raised_from(self._raise_days) > as_of:
                continue
            reserved[reservation.currency] = (
                reserved.get(reservation.currency, ZERO) + reservation.amount
            )
        return reserved

    def spendable(
        self, store: Store, mode: ExecutionMode, rates: Mapping[str, Decimal], *, as_of: date
    ) -> Decimal | str:
        """The book's cash less the withdrawals being raised, in the base currency; why, when it
        cannot be valued."""
        cash = self.cash(store, mode, as_of=as_of)
        if isinstance(cash, str):
            return cash
        for currency, amount in self._reserved(store, as_of=as_of).items():
            cash[currency] = cash.get(currency, ZERO) - amount
        return _valued(cash, rates)

    async def rates(
        self,
        worker: StoreWorker,
        reader: AccountReader,
        mode: ExecutionMode,
        cash: CashRead,
        *,
        as_of: date,
    ) -> dict[str, Decimal]:
        """The rate to the base currency of every currency the book holds or owes, the ledger's
        else the pair's quote. One without a rate is left out: what needs it says so."""

        def currencies(store: Store) -> Collection[str]:
            held = self.cash(store, mode, as_of=as_of)
            owned = {} if isinstance(held, str) else held
            return {
                *(line.currency for line in cash.lines if line.rate_to_base is not None),
                *(currency for currency, amount in owned.items() if amount != ZERO),
                *self._reserved(store, as_of=as_of),
            }

        found: dict[str, Decimal] = {}
        for currency in sorted(await worker.run(currencies)):
            rate = await rate_to_base(
                currency, cash, base=self._base, pairs=self._pairs, reader=reader
            )
            if rate is not None:
                found[currency] = rate
        return found

    async def value(
        self,
        worker: StoreWorker,
        reader: AccountReader,
        mode: ExecutionMode,
        cash: CashRead,
        *,
        as_of: date,
    ) -> Decimal | str:
        """The book's cash in the base currency, the reservations left in it."""
        rates = await self.rates(worker, reader, mode, cash, as_of=as_of)
        held = await worker.run(self.cash, mode, as_of=as_of)
        return held if isinstance(held, str) else _valued(held, rates)
