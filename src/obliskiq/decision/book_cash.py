"""What a book may spend now, and what already works on its instruments.

The core's rebalancer and the thesis book's read the same cash (:class:`CashRoom`): the smaller of
the account's cash and the managed book's own, less the withdrawals being raised
(``CapitalView.due``), the part of a deposit not yet released for deployment
(``capital/deploy.py``), every open buy's commitment and ``execution.pretrade.cash_floor``. Each
then keeps to its own budget.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from ..capital.deploy import held_back
from ..capital.managed import CapitalReader, CapitalView
from ..config.schema import ObliskConfig
from ..domain.orders import TERMINAL_STATES, ExecutionMode, IntentState, OrderIntent, OrderSide
from ..execution.account import CashRead
from ..execution.capped_book import CappedBook
from ..execution.caps import BuyRoom, buy_room, cleared_in_a_day
from ..execution.instruments import InstrumentDirectory
from ..store import capital as capital_repo
from ..store import orders as repo
from ..store.worker import StoreWorker

ZERO = Decimal(0)
ONE = Decimal(1)


@dataclass(frozen=True, slots=True)
class CashRoom:
    """The book's cash and what each claim on it takes, in the base currency."""

    account: Decimal
    book: Decimal
    due: Decimal
    held_back: Decimal
    #: What each open buy still commits, by intent.
    waiting: Mapping[UUID, Decimal]
    floor: Decimal

    @property
    def committed(self) -> Decimal:
        """What the open buys still commit."""
        return sum(self.waiting.values(), ZERO)

    @property
    def spendable(self) -> Decimal:
        """What the book may spend now."""
        own = self.book - self.due - self.held_back
        return max(ZERO, min(self.account, own) - self.committed - self.floor)


@dataclass(frozen=True, slots=True)
class EntryRoom:
    """What an idea's entry may take of the ``cash`` ideas may spend, in the base currency.

    One in a foreign currency is paid by a conversion, which may sell up to ``allowance`` more
    than the entry costs and leaves the currency its working balance (``buffer``), as every
    currency in ``foreign`` keeps its own (``execution/currency.py``): none of it can pay for the
    entry, so the money is raised with it on top."""

    cash: Decimal
    base: str
    buffer: Decimal
    allowance: Decimal
    #: The book's free cash in each foreign currency, in the base currency.
    foreign: Mapping[str, Decimal]

    def takes(self, currency: str | None, size: Decimal) -> Decimal:
        """What an entry of ``size`` takes of the cash, its conversion's allowance included."""
        return size if currency == self.base else size * (ONE + self.allowance)

    def free(self, currency: str | None, spent: Decimal) -> Decimal:
        """The cash left for an entry in ``currency`` after ``spent``; below zero, what is missing
        before it can pay for anything."""
        balances = sum(
            (
                min(self.buffer, max(ZERO, held))
                for other, held in self.foreign.items()
                if other not in (self.base, currency)
            ),
            ZERO,
        )
        return self.cash - spent - balances - (ZERO if currency == self.base else self.buffer)

    def short(self, currency: str | None, size: Decimal, spent: Decimal) -> Decimal:
        """What must be raised for an entry of ``size``; zero or below, nothing."""
        return self.takes(currency, size) - self.free(currency, spent)

    def largest(self, currency: str | None, spent: Decimal) -> Decimal:
        """The largest entry the cash pays now."""
        free = max(ZERO, self.free(currency, spent))
        return free if currency == self.base else free / (ONE + self.allowance)


class BookCash:
    """Reads the working intents and the cash a book may spend."""

    def __init__(
        self,
        settings: ObliskConfig,
        *,
        capital: CapitalReader,
        directory: InstrumentDirectory,
        worker: StoreWorker,
        now: Callable[[], datetime],
    ) -> None:
        self._settings = settings
        self._capital = capital
        self._directory = directory
        self._worker = worker
        self._now = now
        self._base = settings.account.base_currency
        self._floor = settings.execution.pretrade.cash_floor
        self._book = CappedBook(settings, directory=directory)

    async def pending(self, mode: ExecutionMode) -> tuple[list[OrderIntent], list[OrderIntent]]:
        """The intents of this mode's book that still work on an instrument (a cancelled one
        waiting to be retried at the next window included), and every open buy of it."""
        now = self._now()
        busy: list[OrderIntent] = []
        buys: list[OrderIntent] = []
        open_states = [state for state in IntentState if state not in TERMINAL_STATES]
        for stored in await self._worker.run(repo.intents_in_states, open_states):
            intent = stored.intent
            if not mode.shares_book(intent.mode):
                continue
            busy.append(intent)
            if intent.side is OrderSide.BUY and not intent.terms.conversion:
                buys.append(intent)
        for stored in await self._worker.run(repo.intents_in_states, [IntentState.CANCELLED]):
            intent = stored.intent
            if (
                mode.shares_book(intent.mode)
                and intent.expires_at > now
                and not intent.terms.conversion
            ):
                busy.append(intent)
        return busy, buys

    async def _open_buys(
        self, buys: Sequence[OrderIntent]
    ) -> list[tuple[UUID, str, Decimal]] | None:
        """What each open buy still commits at its limit, with its currency (``None``: one
        cannot be valued)."""
        found: list[tuple[UUID, str, Decimal]] = []
        for intent in buys:
            instrument = self._directory.describe(intent.conid)
            quantity = intent.terms.quantity
            if instrument is None or quantity is None:
                return None
            fills = await self._worker.run(repo.fills_for_intent, intent.intent_id)
            left = max(ZERO, quantity - sum((fill.quantity for fill in fills), ZERO))
            amount = left * intent.terms.price.limit * instrument.multiplier
            found.append((intent.intent_id, instrument.currency, amount))
        return found

    async def _committed(
        self, buys: Sequence[OrderIntent], cash: CashRead
    ) -> dict[UUID, Decimal] | None:
        """What each open buy still commits, in the base currency (``None``: one is unvalued)."""
        found: dict[UUID, Decimal] = {}
        open_buys = await self._open_buys(buys)
        for intent_id, currency, amount in open_buys or ():
            rate = await self._capital.valuer.rate(currency, cash)
            if rate is None:
                return None
            found[intent_id] = amount * rate
        return None if open_buys is None else found

    async def free_currency(
        self, mode: ExecutionMode, buys: Sequence[OrderIntent], cash: CashRead
    ) -> dict[str, Decimal]:
        """Each currency's cash less what the open buys in it commit: what a trade may use
        without a conversion, as the currency manager counts it (``execution/currency.py``),
        so a capped book's own cash and not the account's. Empty while an open buy or the
        book's cash cannot be valued: then nothing is known to be free."""
        open_buys = await self._open_buys(buys)
        held = await self._book.usable(self._worker, mode, cash, as_of=self._now().date())
        if open_buys is None or isinstance(held, str):
            return {}
        free = dict(held)
        for _, currency, amount in open_buys:
            free[currency] = free.get(currency, ZERO) - amount
        return free

    async def _held_back(self, cash: CashRead) -> Decimal | None:
        """The part of the deposits not released for deployment yet, in the base currency."""
        flows = await self._worker.run(capital_repo.cash_flows)
        held = held_back(flows, self._settings.capital, today=self._now().date())
        return await self._capital.valuer.cash_value(held, cash)

    async def room(self, mode: ExecutionMode, view: CapitalView, cash: CashRead) -> CashRoom | str:
        """The book's cash and the claims on it now, or why they cannot be said."""
        _, buys = await self.pending(mode)
        committed = await self._committed(buys, cash)
        if committed is None:
            return "an open buy cannot be valued in the base currency"
        account_cash = ZERO
        for line in cash.lines:
            rate = await self._capital.valuer.rate(line.currency, cash)
            if rate is None:
                return f"the {line.currency} cash cannot be valued in {self._base}"
            account_cash += line.cash * rate
        held_back_now = await self._held_back(cash)
        if held_back_now is None:
            return f"a deposit cannot be valued in {self._base}"
        return CashRoom(
            account=account_cash,
            book=view.book_cash,
            due=view.due,
            held_back=held_back_now,
            waiting=committed,
            floor=self._floor,
        )

    async def caps(self, room: CashRoom, nav: Decimal) -> BuyRoom:
        """What the order caps leave for more buys now, the open ones counted."""
        cleared = await self._worker.run(cleared_in_a_day, now=self._now())
        return buy_room(self._settings, nav, cleared, room.waiting)
