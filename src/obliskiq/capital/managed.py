"""Managed and investable capital (MASTER_PLAN §5.15).

``capital.mode`` says how much of the account the bot manages:

* ``whole_account``: the account's net liquidation value. The owner's flows reach the account,
  so they reach managed capital through the NAV.
* ``cap``: a book that starts at ``capital.cap_base`` and is kept as its own account: its cash is
  the start, plus the owner's recorded flows that count toward the book, plus the cash the book's
  own fills moved; its value is that cash plus its holdings. It follows flows and returns, never
  beyond what the account holds outside unmanaged holdings. A paper account's balance never moves
  with an owner's flow, so in paper the flows adjust this virtual book only (DECISIONS D106).

**Investable capital** is ``min(managed, NAV - unmanaged) - reserved``, never below zero: the
holdings no sleeve owns are counted but never traded, and every open withdrawal reservation comes
off at once, so no idea is sized on money the owner will take out. A reservation whose window has
not opened yet (``capital.reservations.raise_days`` before it is due) is **waiting**: its money
stays in the reserve, where it earns (``allocation.reserve_budget``, DECISIONS D240).

Anything that cannot be read or valued — the NAV, a currency, an open reservation — manages
nothing (honest degradation): the reader returns why instead of a number.

A holding without a quote now (its contract was replaced, its share is suspended, nobody quotes the
option) does not stop the book. It is valued at the last price known of it, and named
(``CapitalView.aged``): IBKR's own mark of the position, else the last one stored, at most
``scoreboard.max_mark_age_days`` old (``capital/marks.py``). One with no such price leaves the book
without a value, as below.

A holding whose units and recorded fills are of different moments (``execution/book_holdings.py``)
leaves the book's cash with one side of an order and its holdings without the other. The view then
says so (``apart``) and its value is not trusted: no close is taken on it and nothing is sized by
it, while a thesis's own exits, which need no value of the book, go on (DECISIONS D219). So it is
while a holding may have split (``decision/share_guard.py``): its units and its price may be of
different shares (D233).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal

from ..config.schema import ObliskConfig
from ..domain.capital import ReservationState, WithdrawalReservation
from ..domain.orders import UNMANAGED, ExecutionMode, OrderSide, Sleeve
from ..errors import ObliskError
from ..execution.account import AccountReader, CashRead, PositionsRead
from ..execution.book_holdings import out_of_step
from ..execution.capped_book import CappedBook, book_fills, is_shadow_family
from ..execution.instruments import InstrumentDirectory
from ..store import capital as capital_repo
from ..store import orders as repo
from ..store.share_changes import open_doubts
from ..store.worker import StoreWorker
from ..util.timeutil import utc_now
from .marks import last_price
from .valuation import UnitValue, Valuer

ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class BookHolding:
    """Units a sleeve holds and one unit's value (``unit.unit`` ``None``: not valued)."""

    conid: int
    sleeve: Sleeve
    units: Decimal
    unit: UnitValue

    @property
    def value(self) -> Decimal | None:
        return None if self.unit.unit is None else self.units * self.unit.unit

    @property
    def name(self) -> str:
        described = self.unit.instrument
        return f"conid {self.conid}" if described is None else described.symbol


@dataclass(frozen=True, slots=True)
class CapitalView:
    """What the bot manages and may invest now, in the base currency, and how it was decided.

    ``book_cash`` is the cash the book holds: in mode ``cap`` its own cash; in mode
    ``whole_account`` the account's NAV less the book's holdings and the unmanaged ones.
    ``account_bound``: the capped book's own value is above what the account holds outside
    unmanaged holdings, so ``managed`` is the account's and not the book's.
    ``waiting``: the part of ``reserved`` whose window has not opened, which stays invested.
    ``apart``: why the book's cash and holdings are not of the same moment, a holding's units and
    price not of the same shares, or a holding has no price (``None``: none of it); its value is
    then not the book's.
    """

    mode: str
    nav: Decimal
    managed: Decimal
    unmanaged: Decimal
    reserved: Decimal
    investable: Decimal
    book_value: Decimal
    book_cash: Decimal
    holdings: tuple[BookHolding, ...]
    detail: str
    account_bound: bool = False
    apart: str | None = None
    waiting: Decimal = ZERO

    @property
    def due(self) -> Decimal:
        """The reservations whose window is open: the book's cash is theirs first."""
        return self.reserved - self.waiting

    @property
    def unfunded(self) -> Decimal:
        """How much of the reservations being raised the book's cash does not cover yet."""
        return max(ZERO, self.due - max(self.book_cash, ZERO))

    @property
    def aged(self) -> tuple[str, ...]:
        """The holdings without a quote now, each with the price it is valued at instead."""
        return tuple(
            f"{h.name} has no quote now: valued at {h.unit.basis}"
            for h in self.holdings
            if h.unit.basis is not None
        )

    def holding(self, conid: int) -> BookHolding | None:
        return next((h for h in self.holdings if h.conid == conid), None)


def compose(
    settings: ObliskConfig,
    *,
    nav: Decimal,
    book_value: Decimal,
    book_cash: Decimal | None,
    unmanaged: Decimal,
    reserved: Decimal,
    waiting: Decimal = ZERO,
    holdings: Sequence[BookHolding] = (),
) -> CapitalView:
    """Managed and investable capital from the readings. ``book_cash`` is the book's own cash in
    mode ``cap`` (``None`` in mode ``whole_account``, where the account's cash is the book's)."""
    capital = settings.capital
    outside_unmanaged = nav - unmanaged
    bound = False
    if capital.mode == "whole_account" or book_cash is None:
        managed = nav
        cash = nav - book_value - unmanaged
        detail = "the whole account"
    else:
        book = book_value + book_cash
        bound = book > outside_unmanaged
        managed = outside_unmanaged if bound else book
        cash = managed - book_value
        detail = (
            f"the account outside unmanaged holdings, below the book's {book:.2f}"
            if bound
            else f"a book of {book:.2f} (started at {capital.cap_base})"
        )
    investable = max(ZERO, min(managed, outside_unmanaged) - reserved)
    return CapitalView(
        mode=capital.mode,
        nav=nav,
        managed=managed,
        unmanaged=unmanaged,
        reserved=reserved,
        investable=investable,
        book_value=book_value,
        book_cash=cash,
        holdings=tuple(holdings),
        detail=detail,
        account_bound=bound,
        waiting=waiting,
    )


class CapitalReader:
    """The one reader of managed and investable capital: the rebalancer, the reservation planner
    and, later, the decision layer (Session 17), which hands the options sleeve its investable
    capital, use it."""

    def __init__(
        self,
        settings: ObliskConfig,
        *,
        reader: AccountReader,
        directory: InstrumentDirectory,
        worker: StoreWorker,
        valuer: Valuer,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._settings = settings
        self._reader = reader
        self._directory = directory
        self._worker = worker
        self._valuer = valuer
        self._now = now
        self._pairs = tuple(settings.execution.currency.pairs)
        self._raise_days = settings.capital.reservations.raise_days
        self._book = CappedBook(settings, directory=directory)

    @property
    def valuer(self) -> Valuer:
        return self._valuer

    async def cash(self) -> CashRead:
        """A fresh read of the ledger: cash per currency, the rates and the NAV."""
        return await self._reader.cash()

    async def holdings(self, mode: ExecutionMode) -> dict[int, tuple[Sleeve, Decimal]]:
        """Units each sleeve holds by conid: in shadow mode, its simulated fills; otherwise the
        broker's positions the registry assigns to a sleeve."""
        if is_shadow_family(mode):
            fills = book_fills(await self._worker.run(repo.intent_fills), mode)
            held: dict[int, tuple[Sleeve, Decimal]] = {}
            for entry in fills:
                if entry.fill.conid in {pair.conid for pair in self._pairs}:
                    continue
                quantity = entry.fill.quantity
                signed = quantity if entry.fill.side is OrderSide.BUY else -quantity
                sleeve, units = held.get(entry.fill.conid, (entry.sleeve, ZERO))
                held[entry.fill.conid] = (sleeve, units + signed)
            return {conid: pair for conid, pair in held.items() if pair[1] != ZERO}
        owners = await self._worker.run(repo.holding_assignments)
        positions = await self._reader.positions()
        found: dict[int, tuple[Sleeve, Decimal]] = {}
        for assignment in owners:
            if assignment.owner == UNMANAGED:
                continue
            units = positions.quantity(assignment.conid)
            if units != ZERO:
                found[assignment.conid] = (Sleeve(assignment.owner), units)
        return found

    async def unmanaged(self, positions: PositionsRead, cash: CashRead) -> Decimal | str:
        """The value of the holdings no sleeve owns (``unmanaged``, or never registered), at
        IBKR's mark; why, when one cannot be valued."""
        owners = {a.conid: a.owner for a in await self._worker.run(repo.holding_assignments)}
        total = ZERO
        for position in positions.positions:
            if position.quantity == ZERO or owners.get(position.conid, UNMANAGED) != UNMANAGED:
                continue
            if position.market_value is None or position.currency is None:
                return f"the unmanaged holding conid {position.conid} carries no market value"
            rate = await self._valuer.rate(position.currency, cash)
            if rate is None:
                return (
                    f"the unmanaged holding conid {position.conid}'s {position.currency} has no "
                    "rate"
                )
            total += position.market_value * rate
        return total

    async def reserved(self, cash: CashRead) -> tuple[Decimal, Decimal] | str:
        """The open reservations in the base currency, and the part of them still waiting for its
        window."""
        total = waiting = ZERO
        today = self._now().date()
        for reservation in await self.open_reservations():
            rate = await self._valuer.rate(reservation.currency, cash)
            if rate is None:
                return (
                    f"reservation {reservation.reservation_id}'s {reservation.currency} has no rate"
                )
            total += reservation.amount * rate
            if reservation.raised_from(self._raise_days) > today:
                waiting += reservation.amount * rate
        return total, waiting

    async def open_reservations(self) -> list[WithdrawalReservation]:
        return await self._worker.run(capital_repo.reservations, [ReservationState.OPEN])

    async def virtual_cash(self, mode: ExecutionMode) -> dict[str, Decimal] | str:
        """The book's own cash by currency in mode ``cap``: the start, the in-book flows and the
        cash the book's fills moved."""
        return await self._worker.run(self._book.cash, mode, as_of=self._now().date())

    async def _unit(
        self, conid: int, cash: CashRead, positions: PositionsRead, mode: ExecutionMode
    ) -> UnitValue:
        """One unit of a holding, from its quote; without one, from the last price known of it."""
        found = await self._valuer.unit(conid, cash)
        if found.unit is not None:
            return found
        if not is_shadow_family(mode):
            marked = await self._marked(found, cash, positions)
            if marked is not None:
                return marked
        if found.instrument is None or found.rate is None:
            return found
        last = await self._worker.run(last_price, self._settings, conid, as_of=self._now().date())
        if last is None:
            return found
        return replace(
            found,
            unit=last.price * found.instrument.multiplier * found.rate,
            basis=f"its last stored price, of {last.on}",
        )

    async def _marked(
        self, found: UnitValue, cash: CashRead, positions: PositionsRead
    ) -> UnitValue | None:
        """``found`` at IBKR's own mark of the position; ``None`` without one (0 is IBKR's way of
        having none), and in a currency IBKR quotes some shares of in a fraction, where the mark's
        unit is not known (``ibkr.price_units``). VERIFY-LIVE(the unit of a position's mark)."""
        held = next((p for p in positions.positions if p.conid == found.conid and p.quantity), None)
        if held is None or held.currency is None or not held.market_value:
            return None
        if held.currency in self._settings.ibkr.price_units.fractions:
            return None
        rate = await self._valuer.rate(held.currency, cash)
        unit = held.market_value / held.quantity
        if rate is None or unit <= ZERO:
            return None
        return replace(found, unit=unit * rate, rate=rate, basis="IBKR's mark of the position")

    async def read(self, mode: ExecutionMode, *, cash: CashRead | None = None) -> CapitalView | str:
        """Managed and investable capital now; why, when it cannot be read."""
        try:
            cash = cash if cash is not None else await self._reader.cash()
            positions = await self._reader.positions()
            held = await self.holdings(mode)
        except ObliskError as exc:
            return f"the account cannot be read: {exc}"
        nav = cash.nav
        if nav is None or not nav.is_finite() or nav <= ZERO:
            return "the account's net liquidation value cannot be read, so nothing is managed"
        holdings = [
            BookHolding(conid, sleeve, units, await self._unit(conid, cash, positions, mode))
            for conid, (sleeve, units) in sorted(held.items())
        ]
        book_value = sum((h.value for h in holdings if h.value is not None), ZERO)
        unmanaged = await self.unmanaged(positions, cash)
        if isinstance(unmanaged, str):
            return unmanaged
        reserved = await self.reserved(cash)
        if isinstance(reserved, str):
            return reserved
        promised, waiting = reserved
        book_cash: Decimal | None = None
        if self._settings.capital.mode == "cap":
            amounts = await self.virtual_cash(mode)
            if isinstance(amounts, str):
                return amounts
            book_cash = await self._valuer.cash_value(amounts, cash)
            if book_cash is None:
                return "the book's cash in a foreign currency cannot be valued"
        view = compose(
            self._settings,
            nav=nav,
            book_value=book_value,
            book_cash=book_cash,
            unmanaged=unmanaged,
            reserved=promised,
            waiting=waiting,
            holdings=holdings,
        )
        unvalued = [h.name for h in holdings if h.value is None]
        if unvalued:
            return replace(view, apart=f"a held position has no price: {', '.join(unvalued)}")
        doubts = await self._worker.run(open_doubts)
        doubted = [doubts[h.conid].detail for h in holdings if h.conid in doubts]
        if doubted:
            return replace(view, apart="; ".join(doubted))
        pairs = frozenset(pair.conid for pair in self._pairs)
        apart = await self._worker.run(out_of_step, mode, positions, pairs=pairs)
        if apart is None:
            return view
        return replace(
            view, apart=f"the book's cash and holdings are not of the same moment: {apart}"
        )
