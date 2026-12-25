"""The ideas alone: the theses of a record, their trades in the base currency, and what they made
of their capital from one daily close to the next (MASTER_PLAN §5.5, §5.11).

**One reading of the trades.** H13's looks (``scoreboard/h13_run.py``) and the loss brake
(``decision/breakers.py``) read the same theses and the same fills through :func:`idea_trades`: a
thesis's fills are the satellite's of its instrument, or of the option it is held as, from its
approval to its close.

**The index.** From a close to the next the ideas moved by the change of their profit to date
over what they were worth at the first of the two: their capital as last recorded
(``store/h13.py: book_capital``, the day's first reading) plus their profit since. The index is
those moves chained. What moves their capital and not their profit (a deposit, a withdrawal, a fall
of the reserve, a change of the book's share) leaves it as it was. The profit is before tax:
what the trades paid and brought, costs included, and what is still held at its last close
(``capital/marks.py``). Nothing is stored: every day is worked out from the fills and the closes
each time, so a close collected late, a split or a corrected rate corrects the days behind it.

**What has no close counts nothing**, as in H13's figures by thesis, and the reading names it. A
long option never has one (no history of options is collected): its premium counts as spent until
it is sold. A share without one now is counted at nothing on every day it had none, so the index
now is the least it can be, unless the share had none at the first close either: its own fall is
then in no figure, and the reading says so (``unseen``). A day on which some other share had none
is left out, and the move runs on to the next.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from bisect import bisect_right
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Literal

from ..config.schema import ObliskConfig
from ..domain.orders import ExecutionMode, OrderSide, Sleeve
from ..domain.thesis import Thesis, ThesisState
from ..store import orders as order_repo
from ..store import theses as thesis_repo
from ..store import thesis_options as link_repo
from ..store.db import Store
from ..store.h13 import RECORD_MODES, Record, book_capital
from ..store.share_changes import open_doubts
from ..tax.book import security_key
from .marks import StoreMarks, store_marks

ZERO = Decimal(0)
ONE = Decimal(1)
#: The states of a thesis that was approved: only those can have filled.
_APPROVED = frozenset(
    {ThesisState.APPROVED, ThesisState.ACTIVE, ThesisState.CLOSED, ThesisState.EXPIRED}
)

type Side = Literal["buy", "sell"]
#: A security's value per unit in the base currency on a day; ``None``: no mark that fresh.
type UnitValue = Callable[[str, date], Decimal | None]


@dataclass(frozen=True, slots=True)
class Trade:
    """One fill of an account, in the base currency: ``value`` is the units at the fill price
    (times the contract multiplier) and ``costs`` what was paid beside it."""

    thesis_id: int
    security: str
    side: Side
    on: date
    quantity: Decimal
    value: Decimal
    costs: Decimal

    @property
    def cash(self) -> Decimal:
        """What the trade moved: a buy pays its value and costs, a sale brings its value less
        them."""
        return -(self.value + self.costs) if self.side == "buy" else self.value - self.costs


@dataclass(frozen=True, slots=True)
class IdeaTrades:
    """A record's theses and their trades, oldest first."""

    record: Record
    theses: dict[int, Thesis]
    trades: tuple[Trade, ...]
    #: What each thesis is held as, by thesis: the key of its instrument or of its option.
    securities: dict[int, str]
    #: What one unit of an option stands for, by its key; a security not here is no option.
    multipliers: dict[str, Decimal]
    #: Each thesis's first entry fill, valued or not.
    first_buy: dict[int, date]
    #: Why a fill of a thesis could not be valued: that thesis's trades are then not all here.
    unvalued: dict[int, str]


def idea_trades(store: Store, record: Record, marks: StoreMarks, *, until: date) -> IdeaTrades:
    """The record's theses and their trades to the end of ``until``. A broker's record counts
    what its protective stops sold while the bot stood in shadow, which keeps placing them
    (DECISIONS D204, D223); the thesis's own window says whose sale it was."""
    modes = RECORD_MODES[record]
    shadow = record == "shadow"
    theses = {
        t.thesis_id: t
        for t in thesis_repo.theses(store, as_of=until, states=_APPROVED)
        if t.mode in modes and t.approved_at is not None and t.approved_at.date() <= until
    }
    fills = [
        f.fill
        for f in order_repo.intent_fills(store)
        if f.sleeve is Sleeve.SATELLITE
        and (f.mode in modes or f.mode is ExecutionMode.SHADOW)
        and f.fill.simulated == shadow
        and f.fill.executed_at.date() <= until
    ]
    trades: list[Trade] = []
    securities: dict[int, str] = {}
    multipliers: dict[str, Decimal] = {}
    first_buy: dict[int, date] = {}
    unvalued: dict[int, str] = {}
    for thesis_id, thesis in theses.items():
        option = link_repo.get(store, thesis_id)
        conid = option.option_conid if option is not None else thesis.instrument.conid
        currency = option.currency if option is not None else thesis.instrument.currency
        if conid is None or currency is None:
            continue
        key = security_key(conid)
        securities[thesis_id] = key
        multiplier = ONE
        if option is not None:
            multiplier = multipliers[key] = Decimal(repr(option.multiplier))
        approved, closed = thesis.approved_at, thesis.closed_at
        for fill in fills:
            if fill.conid != conid or approved is None or fill.executed_at < approved:
                continue
            if closed is not None and fill.executed_at > closed:
                continue
            day = fill.executed_at.date()
            if fill.side is OrderSide.BUY:
                first_buy[thesis_id] = min(day, first_buy.get(thesis_id, day))
            rate = marks.rate(currency, day)
            if rate is None:
                unvalued.setdefault(
                    thesis_id,
                    f"no {currency} rate within its age limit for the fill of {day.isoformat()}",
                )
                continue
            trades.append(
                Trade(
                    thesis_id=thesis_id,
                    security=key,
                    side="buy" if fill.side is OrderSide.BUY else "sell",
                    on=day,
                    quantity=fill.quantity,
                    value=fill.quantity * fill.price * multiplier * rate,
                    costs=(fill.commission or ZERO) * rate,
                )
            )
    trades.sort(key=lambda t: (t.on, t.side != "buy", t.thesis_id))
    return IdeaTrades(record, theses, tuple(trades), securities, multipliers, first_buy, unvalued)


# ── the index ──


@dataclass(frozen=True, slots=True)
class IdeaIndex:
    """The ideas' index at each of the closes asked for that could be read, and now."""

    closes: tuple[tuple[date, Decimal], ...]
    now: Decimal
    #: The closes that could not be read: a share held then had no close of its own.
    unread: int = 0
    #: The shares held now without a close, counted at nothing: ``now`` is the least it can be.
    unmarked: tuple[str, ...] = ()
    #: Those of ``unmarked`` that had no close at the first of ``closes`` either.
    unseen: tuple[str, ...] = ()
    #: What the options held now are written on: their premium counts as spent.
    options: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _Standing:
    """The ideas at the end of a day: their profit to date and the shares held without a mark."""

    profit: Decimal
    unmarked: frozenset[str]


class _Ledger:
    """What the trades moved and left held, walked forward one day at a time."""

    def __init__(
        self, ideas: IdeaTrades, trades: Sequence[Trade], marks: StoreMarks, doubted: set[str]
    ) -> None:
        self._multipliers = ideas.multipliers
        self._trades = trades
        self._marks = marks
        self._doubted = doubted
        self._next = 0
        self._cash = ZERO
        self._held: dict[str, Decimal] = {}

    def at(self, day: date, *, now: bool = False) -> _Standing:
        """The standing at ``day``'s end; the days are asked for in order. ``now``: a share that
        may have split has no price of the shares held (``store/share_changes.py``)."""
        while self._next < len(self._trades) and self._trades[self._next].on <= day:
            trade = self._trades[self._next]
            self._next += 1
            self._cash += trade.cash
            moved = trade.quantity if trade.side == "buy" else -trade.quantity
            self._held[trade.security] = self._held.get(trade.security, ZERO) + moved
        value = self._cash
        unmarked = set()
        for security, units in self._held.items():
            if units <= ZERO:
                continue
            price = (
                None if now and security in self._doubted else self._marks.price(int(security), day)
            )
            if price is None:
                unmarked.add(security)
            else:
                value += units * price * self._multipliers.get(security, ONE)
        return _Standing(value, frozenset(unmarked))


def idea_index(
    store: Store, settings: ObliskConfig, record: Record, *, closes: Sequence[date], today: date
) -> IdeaIndex | str:
    """The ideas' index at ``closes`` (days, oldest first) and at ``today``; why, when a fill
    that counts cannot be valued. A day before the ideas' first recorded capital is no close of
    theirs."""
    readings = [r for r in book_capital(store) if r.mode in RECORD_MODES[record] and r.capital > 0]
    capitals = [reading.on for reading in readings]
    days = [day for day in closes if capitals and capitals[0] <= day <= today]
    if not days:
        return IdeaIndex((), ONE)
    marks = store_marks(store, settings, as_of=today)
    ideas = idea_trades(store, record, marks, until=today)
    # A thesis that ended before the first close moved nothing since.
    counted = {
        thesis_id
        for thesis_id, thesis in ideas.theses.items()
        if thesis.closed_at is None or thesis.closed_at.date() > days[0]
    }
    problem = next((why for thesis, why in ideas.unvalued.items() if thesis in counted), None)
    if problem is not None:
        return problem
    trades = [trade for trade in ideas.trades if trade.thesis_id in counted]
    for security in {trade.security for trade in trades}:
        marks.read_from(int(security), days[0])
    doubted = {security_key(conid) for conid in open_doubts(store)}
    today_standing = _Ledger(ideas, trades, marks, doubted).at(today, now=True)
    never = today_standing.unmarked | set(ideas.multipliers)
    ledger = _Ledger(ideas, trades, marks, doubted)
    found: list[tuple[date, Decimal]] = []
    index = ONE
    #: The profit to date at the last close read, and what the ideas were worth then.
    last: tuple[Decimal, Decimal] | None = None

    def moved_to(profit: Decimal) -> Decimal:
        if last is None:
            return index
        return max(ZERO, index * (ONE + (profit - last[0]) / last[1]))

    unread = 0
    at_first: frozenset[str] | None = None
    reading, earlier = None, _Standing(ZERO, frozenset())
    for day in days:
        newest = readings[bisect_right(capitals, day) - 1]
        if newest is not reading:
            reading, earlier = newest, ledger.at(newest.on - timedelta(days=1))
        standing = ledger.at(day)
        if standing.unmarked - never:
            unread += 1
            continue
        index = moved_to(standing.profit)
        found.append((day, index))
        if at_first is None:
            at_first = standing.unmarked
        since = ZERO if earlier.unmarked - never else standing.profit - earlier.profit
        worth = newest.capital + since
        last = (standing.profit, worth if worth > ZERO else newest.capital)
    symbols = {key: ideas.theses[t].instrument.symbol for t, key in ideas.securities.items()}
    options = today_standing.unmarked & set(ideas.multipliers)
    shares = today_standing.unmarked - options
    return IdeaIndex(
        closes=tuple(found),
        now=moved_to(today_standing.profit),
        unread=unread,
        unmarked=tuple(sorted(symbols[key] for key in shares)),
        unseen=tuple(sorted(symbols[key] for key in shares & (at_first or frozenset()))),
        options=tuple(sorted(symbols[key] for key in options)),
    )
