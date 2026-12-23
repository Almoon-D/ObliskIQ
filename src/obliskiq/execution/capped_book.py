"""The capped book's own cash (``capital.mode: cap``, MASTER_PLAN §5.15).

The book starts at ``capital.cap_base``; the owner's flows that count toward it and its own fills
move its cash. The account usually holds far more, so the account's cash says nothing of what the
book can pay: the pre-trade gate and reconciliation read the book's own here, and the capital
reader (``capital/managed.py``) the same (DECISIONS D211).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Collection, Mapping, Sequence
from datetime import date
from decimal import Decimal

from ..config.schema import ObliskConfig
from ..domain.capital import ReservationState
from ..domain.orders import ExecutionMode
from ..store import capital as capital_repo
from ..store import orders as repo
from ..store.db import Store
from ..store.orders import IntentFill
from ..store.worker import StoreWorker
from .account import AccountReader, CashRead, rate_to_base
from .fill_cash import fill_cash
from .instruments import InstrumentDirectory

ZERO = Decimal(0)


def is_shadow_family(mode: ExecutionMode) -> bool:
    return mode is ExecutionMode.SHADOW


def book_fills(fills: Sequence[IntentFill], mode: ExecutionMode) -> list[IntentFill]:
    """The fills of the book in ``mode``: shadow's simulated fills, or the broker's real ones."""
    shadow = is_shadow_family(mode)
    return [f for f in fills if is_shadow_family(f.mode) == shadow and f.fill.simulated == shadow]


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


class CappedBook:
    """Reads the capped book's cash. ``cash`` and ``spendable`` run on the store's thread, so the
    gate reads them inside the transaction that records its clearance."""

    def __init__(self, settings: ObliskConfig, *, directory: InstrumentDirectory) -> None:
        self._cap = settings.capital.cap_base
        self._base = settings.account.base_currency
        self._pairs = tuple(settings.execution.currency.pairs)
        self._directory = directory
        #: Whether the bot manages a capped book; otherwise the account's cash is the book's.
        self.applies = settings.capital.mode == "cap"

    def cash(self, store: Store, mode: ExecutionMode, *, as_of: date) -> dict[str, Decimal] | str:
        """The book's cash by currency: the start, the in-book flows and what its fills moved;
        why, when a fill's cash cannot be known."""
        cap = self._cap
        assert cap is not None  # the schema requires a cap_base in mode cap
        cash: dict[str, Decimal] = {self._base: cap}
        for flow in capital_repo.cash_flows(store, as_of=as_of):
            if flow.live and flow.in_book:
                cash[flow.currency] = cash.get(flow.currency, ZERO) + flow.signed
        for entry in book_fills(repo.intent_fills(store), mode):
            moved = fill_cash(entry.fill, directory=self._directory, pairs=self._pairs)
            if moved is None:
                fill = entry.fill
                return f"fill {fill.execution_id} on conid {fill.conid} cannot be priced in cash"
            for currency, amount in moved.items():
                cash[currency] = cash.get(currency, ZERO) + amount
        return cash

    def _reserved(self, store: Store) -> dict[str, Decimal]:
        """The withdrawals the owner has asked for, by currency."""
        reserved: dict[str, Decimal] = {}
        for reservation in capital_repo.reservations(store, [ReservationState.OPEN]):
            reserved[reservation.currency] = (
                reserved.get(reservation.currency, ZERO) + reservation.amount
            )
        return reserved

    def spendable(
        self, store: Store, mode: ExecutionMode, rates: Mapping[str, Decimal], *, as_of: date
    ) -> Decimal | str:
        """The book's cash less the open reservations, in the base currency; why, when it cannot
        be valued."""
        cash = self.cash(store, mode, as_of=as_of)
        if isinstance(cash, str):
            return cash
        for currency, amount in self._reserved(store).items():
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
                *self._reserved(store),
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
