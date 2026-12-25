"""The off-hours alarm: a sharp fall seen while the bot is not looking for one, before the opening
and after the close too, stops new buys until the next close (MASTER_PLAN §5.11, DECISIONS D225).
It is off until the owner turns it on (``market_alarm.enabled``), and off it reads nothing and
holds nothing.

**What it watches.** The funds ``market_alarm.indexes`` names, which stand for the market, and
what the book holds; a call through its underlying, and no put, which gains with a fall. Each
while its venue trades: in the regular session and, where the venue has them, before it and after
it. Prices alone: no headline reaches it.

**A sharp fall** is measured from the last completed session's close. An index's is
``index_fall``; a holding's is a multiple of its own daily volatility between two bounds.

**A price says one of three things, and a missing one says nothing.** A fall is proven when even
the ask is that far down; there is none when even the bid is not. Between the two (a wide book),
and wherever the quote is missing, one-sided, crossed, halted, frozen, old or standing still, or
the close it is measured from is not known, the security is ``blind``: that is reported as such,
starts no hold and ends none. So is one that may have split (``decision/share_guard.py``).

**A fall is confirmed by a second look**, minutes later, that proves it again on a quote that has
moved. Until then an index's fall already holds new buys and cancels nothing; only a price that
disproves it, or a new close, takes the suspicion away.

**What a confirmed fall does.** An index's stops every new buy and cancels the ones resting at the
broker; a holding's does so for that holding alone. Nothing is ever sold. **It ends by itself** at
the next close of the venue that fell: from then on there is a new close to measure from, the
loss breakers have read it, and what is decided is decided knowing it. The owner may end it before
(``obliskiq alarm resume``); it does not come back for the same close.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import asyncio
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Final
from zoneinfo import ZoneInfo

from ..calendars.service import Calendars
from ..capital.managed import CapitalReader
from ..config.schema import ObliskConfig
from ..config.schema_market_alarm import MarketAlarmConfig
from ..data.market.backfill import session_bars
from ..domain.calendar import PhaseKind
from ..domain.enums import MarketDataStatus, OptionRight
from ..domain.orders import ExecutionMode
from ..errors import CalendarError
from ..execution.instruments import InstrumentDirectory
from ..ibkr.client import IbkrClient
from ..ibkr.history import DAILY_BAR, days_period
from ..ibkr.models import LastKind, Quote
from ..logging_setup import get_logger
from ..quant.stats import log_returns, stdev
from ..store import market_alarm as repo
from ..store.db import Store
from ..store.market_alarm import (
    BLIND,
    CALM,
    CLOSED,
    FALLING,
    HOLDING,
    INDEX,
    AlarmReading,
    AlarmStatus,
    LastQuote,
    MarketFall,
    Watched,
)
from ..store.share_changes import Changes, changes, open_doubts
from ..store.worker import StoreWorker
from ..util.timeutil import utc_now

log = get_logger("decision.market_alarm")

ONE: Final = Decimal(1)
#: The phases a venue's prices are made in; an auction's are indications.
TRADING_PHASES: Final = frozenset({PhaseKind.PRE_MARKET, PhaseKind.REGULAR, PhaseKind.POST_MARKET})
#: The quotes that are live or a stated delay behind.
MOVING_QUOTES: Final = frozenset({MarketDataStatus.REALTIME, MarketDataStatus.DELAYED})


# ── what it holds ──


@dataclass(frozen=True, slots=True)
class MarketHold:
    """What the alarm holds now: the confirmed falls in force, and the indexes whose fall waits
    for its second look. ``options``: the options on each held underlying."""

    falls: tuple[MarketFall, ...]
    suspected: tuple[AlarmReading, ...]
    options: Mapping[int, tuple[int, ...]]

    @property
    def market(self) -> tuple[MarketFall, ...]:
        """The confirmed falls that stop every buy."""
        return tuple(fall for fall in self.falls if fall.kind == INDEX)

    @property
    def everything(self) -> str | None:
        """Why nothing may be bought now; ``None`` when the market is not falling."""
        if self.market:
            until = max(fall.until for fall in self.market)
            return f"the market alarm holds new buys until {until.isoformat()}: " + "; ".join(
                fall.detail for fall in self.market
            )
        if self.suspected:
            return "the market alarm waits for a second look at " + ", ".join(
                f"{reading.name} (it fell {reading.fall:.1%} or more; now {reading.detail})"
                for reading in self.suspected
            )
        return None

    @property
    def confirmed(self) -> bool:
        """Whether ``everything`` rests on a confirmed fall."""
        return bool(self.market)

    @property
    def securities(self) -> dict[int, str]:
        """Why no more of one security is bought, by conid, its options included."""
        found: dict[int, str] = {}
        for fall in self.falls:
            if fall.kind == INDEX:
                continue
            why = (
                f"the market alarm holds buys of {fall.name} until {fall.until.isoformat()}: "
                f"{fall.detail}"
            )
            found |= dict.fromkeys((fall.conid, *self.options.get(fall.conid, ())), why)
        return found

    def lines(self) -> list[str]:
        held = [] if self.everything is None else [self.everything]
        return [*held, *dict.fromkeys(self.securities.values())]


def market_hold(store: Store, settings: ObliskConfig, *, at: datetime) -> MarketHold | None:
    """What the alarm holds at ``at``; ``None`` while it is off."""
    if not settings.market_alarm.enabled:
        return None
    falls = tuple(repo.in_force(store, at=at))
    options: dict[int, tuple[int, ...]] = {}
    if any(fall.kind == HOLDING for fall in falls):
        for option, (underlying, _) in repo.option_underlyings(store).items():
            options[underlying] = (*options.get(underlying, ()), option)
    return MarketHold(falls, tuple(repo.suspected(store, at=at)), options)


# ── what a price says ──


@dataclass(frozen=True, slots=True)
class Reference:
    """The close a security is measured from and how far below it a fall is sharp."""

    session: date
    close: Decimal
    threshold: Decimal


@dataclass(frozen=True, slots=True)
class Judged:
    """What a quote says against a reference; ``fall``: the least it has fallen, when proven."""

    status: AlarmStatus
    detail: str
    fall: Decimal | None = None


def holding_threshold(settings: ObliskConfig, closes: Sequence[float]) -> Decimal:
    """How far a holding falls for it to be sharp, from its daily ``closes``, the last the one it
    is measured from; the ceiling where they are too few to measure its volatility."""
    rule = settings.market_alarm.holding
    returns = log_returns(list(closes[-(rule.volatility_sessions + 1) :]))
    daily = stdev(returns) if len(returns) >= rule.volatility_sessions else None
    if daily is None:
        return rule.ceiling
    return min(rule.ceiling, max(rule.floor, Decimal(str(daily * rule.volatility_multiple))))


def _price(value: float | None) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def seen(quote: Quote, before: LastQuote | None, at: datetime) -> LastQuote:
    """``quote`` as this look's, keeping the look that first saw it when it has not moved."""
    now = LastQuote(_price(quote.bid), _price(quote.ask), _price(quote.last), at)
    if before is not None and now.same(before):
        return before
    return now


def judge(
    quote: Quote, mine: LastQuote, reference: Reference, at: datetime, config: MarketAlarmConfig
) -> Judged:
    """Whether ``quote`` proves a sharp fall from ``reference``, proves there is none, or neither
    (``blind``)."""

    def blind(why: str) -> Judged:
        return Judged(BLIND, why)

    if quote.last_kind is LastKind.HALTED:
        return blind("its trading is halted")
    if quote.market_data_status not in MOVING_QUOTES:
        status = quote.market_data_status
        return blind(f"its quote is {'unlabelled' if status is None else status.value}")
    if quote.updated_at is None:
        return blind("its quote carries no time")
    if at - quote.updated_at > timedelta(minutes=config.max_quote_age_minutes):
        return blind(f"its quote is of {quote.updated_at.isoformat()}")
    bid, ask = mine.bid, mine.ask
    if bid is None or ask is None or bid <= 0 or ask <= 0 or quote.crossed:
        return blind("its quote has no bid and ask to rely on")
    if at - mine.moved_at >= timedelta(minutes=config.standstill_minutes):
        return blind(f"its quote has stood still since {mine.moved_at.isoformat()}")
    least, most = ONE - ask / reference.close, ONE - bid / reference.close
    against = f"its close of {reference.session.isoformat()} ({reference.close})"
    if least >= reference.threshold:
        return Judged(
            FALLING,
            f"fell {least:.1%} or more from {against}; {reference.threshold:.1%} is sharp",
            least,
        )
    if most < reference.threshold:
        return Judged(CALM, f"is not {reference.threshold:.1%} below {against}")
    return blind(f"its bid {bid} and ask {ask} are too far apart to say whether it fell")


# ── the look ──


@dataclass(frozen=True, slots=True)
class _Item:
    """A security the alarm watches and where its prices are read."""

    conid: int
    name: str
    kind: Watched
    exchange: str | None
    history_exchange: str | None


@dataclass(frozen=True, slots=True)
class _Trading:
    """A venue whose prices move now: the last completed session and the close after it."""

    zone: ZoneInfo
    session: date
    until: datetime


@dataclass(slots=True)
class _Reads:
    """What one look has read so far of the securities whose venue trades."""

    references: dict[int, Reference | str] = field(default_factory=dict)
    quotes: dict[int, Quote] = field(default_factory=dict)
    failure: str = "IBKR served no quote"


@dataclass(frozen=True, slots=True)
class Look:
    """One look: what it read of each security, the indexes first, and the falls it confirmed."""

    at: datetime
    readings: tuple[AlarmReading, ...]
    confirmed: tuple[MarketFall, ...]

    def blind_since(self) -> datetime | None:
        """Since when no index whose venue trades has had a price; ``None`` when one has, or
        none trades."""
        trading = [r for r in self.readings if r.kind == INDEX and r.status != CLOSED]
        if not trading or any(r.blind_since is None for r in trading):
            return None
        return max(r.blind_since for r in trading if r.blind_since is not None)


class MarketAlarm:
    """Looks at the holdings and the indexes and records what it saw."""

    def __init__(
        self,
        settings: ObliskConfig,
        *,
        client: IbkrClient,
        capital: CapitalReader,
        directory: InstrumentDirectory,
        calendars: Calendars,
        worker: StoreWorker,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._settings = settings
        self._config = settings.market_alarm
        self._universe = settings.universe
        self._client = client
        self._capital = capital
        self._directory = directory
        self._calendars = calendars
        self._worker = worker
        self._now = now
        #: The closes read, each good until the next one.
        self._references: dict[int, Reference] = {}
        #: The splits known when they were read.
        self._changed: Changes = {}
        #: The closes refused: when to ask again, and why.
        self._refused: dict[int, tuple[datetime, str]] = {}
        #: The last look's read, which may outlast the look.
        self._reading: asyncio.Task[None] | None = None

    async def look(self, mode: ExecutionMode) -> Look:
        """One look at everything watched in ``mode``'s book. A read that fails, or runs out of
        time, leaves its securities blind; only a failing store raises."""
        at = self._now()
        before = {reading.conid: reading for reading in await self._worker.run(repo.readings)}
        items = await self._items(mode, before.values())
        doubts = await self._worker.run(open_doubts)
        venues = {
            item.conid: Judged(BLIND, doubts[item.conid].detail)
            if item.conid in doubts
            else self._trading(item, at)
            for item in items
        }
        changed = await self._worker.run(changes)
        for conid in [c for c in self._references if changed.get(c) != self._changed.get(c)]:
            del self._references[conid]  # a close read before the split
        self._changed = changed
        trading = [(i, v) for i in items if isinstance(v := venues[i.conid], _Trading)]
        reads = await self._bounded(trading, at)
        readings, falls = [], []
        for item in items:
            reading, fall = self._judged(
                item, venues[item.conid], reads, before.get(item.conid), at
            )
            readings.append(reading)
            if fall is not None:
                falls.append(fall)
        confirmed = await self._worker.run(repo.save_look, readings, falls)
        return Look(at, tuple(readings), tuple(confirmed))

    async def _items(self, mode: ExecutionMode, before: Iterable[AlarmReading]) -> list[_Item]:
        """The indexes, then the holdings; the holdings of the last look when they cannot be
        read now."""
        items: dict[int, _Item] = {}
        for index in self._config.indexes:
            declared = self._universe.pinned(index.conid)
            items[index.conid] = _Item(
                index.conid,
                index.name,
                INDEX,
                None if declared is None else declared.listing_exchange,
                None if declared is None else declared.history_exchange,
            )
        try:
            held = await self._held(mode)
        except Exception as exc:  # what was held at the last look is watched on
            log.warning("the market alarm could not read the holdings", extra={"error": repr(exc)})
            held = [reading.conid for reading in before if reading.kind == HOLDING]
        for conid in held:
            described, declared = self._directory.describe(conid), self._universe.pinned(conid)
            item = _Item(
                conid,
                str(conid) if described is None else described.symbol,
                HOLDING,
                None if described is None else described.listing_exchange,
                None if declared is None else declared.history_exchange,
            )
            items.setdefault(conid, item)
        return list(items.values())

    async def _held(self, mode: ExecutionMode) -> list[int]:
        """The conids the book's holdings are watched through."""
        holdings = await self._capital.holdings(mode)
        options = await self._worker.run(repo.option_underlyings)
        found: list[int] = []
        for conid in sorted(holdings):
            described = self._directory.describe(conid)
            underlying = None if described is None else described.underlying_conid
            underlying, right = options.get(conid, (underlying, None))
            if right is OptionRight.PUT:
                continue
            found.append(conid if underlying is None else underlying)
        return found

    def _trading(self, item: _Item, at: datetime) -> _Trading | Judged:
        """The venue's session now, or why its prices do not move."""
        if item.exchange is None:
            return Judged(BLIND, "nothing describes where it trades")
        try:
            mic = self._calendars.venue_for_ibkr(item.exchange)
            phase = self._calendars.phase_at(mic, at).phase
            if phase not in TRADING_PHASES:
                return Judged(CLOSED, f"{mic} does not trade now ({phase.value})")
            session = self._calendars.last_completed_session(mic, at)
            until = self._calendars.next_close(mic, at)
            zone = ZoneInfo(self._calendars.venue(mic).timezone)
        except CalendarError as exc:
            return Judged(BLIND, f"its venue's hours cannot be read: {exc}")
        if session is None or until is None:
            return Judged(BLIND, f"the calendar of {mic} does not cover the sessions around now")
        return _Trading(zone, session, until)

    async def _bounded(self, trading: Sequence[tuple[_Item, _Trading]], at: datetime) -> _Reads:
        """What could be read within ``timeout_seconds``. A read that takes longer is left to end
        by itself, never cancelled: it may be logging the broker session in again."""
        reads = _Reads()
        if self._reading is not None and not self._reading.done():
            reads.failure = "the last look is still reading"
            return reads
        self._reading = asyncio.create_task(self._read(trading, reads, at))
        done, _ = await asyncio.wait({self._reading}, timeout=self._config.timeout_seconds)
        if not done:
            reads.failure = "the look ran out of time before its price"
        return reads

    async def _read(
        self, trading: Sequence[tuple[_Item, _Trading]], reads: _Reads, at: datetime
    ) -> None:
        """Fill ``reads``; a failure is noted there and never raised."""
        try:
            await self._prices(trading, reads, at)
        except Exception as exc:  # a failed read is no price, never a reason to stop the service
            log.warning("the market alarm could not read prices", extra={"error": repr(exc)})
            reads.failure = f"the prices could not be read ({type(exc).__name__})"

    async def _prices(
        self, trading: Sequence[tuple[_Item, _Trading]], reads: _Reads, at: datetime
    ) -> None:
        """The close each security is measured from (read once a session), then every quote in
        one request. That IBKR serves a bid, an ask and a moving time before the opening and after
        the close is VERIFY-LIVE(quotes outside the regular session); without them it is blind."""
        for item, venue in trading:
            reads.references[item.conid] = await self._reference(item, venue, at)
        measured = [
            item.conid for item, _ in trading if isinstance(reads.references[item.conid], Reference)
        ]
        if measured:
            reads.quotes |= await self._client.marketdata.snapshot(measured)

    async def _reference(self, item: _Item, venue: _Trading, at: datetime) -> Reference | str:
        known = self._references.get(item.conid)
        if known is not None and known.session == venue.session:
            return known
        refused = self._refused.get(item.conid)
        if refused is not None and at < refused[0]:
            return refused[1]
        found = await self._closes(item, venue)
        if isinstance(found, str):
            again = at + timedelta(minutes=self._config.retry_minutes)
            self._refused[item.conid] = (again, found)
            return found
        threshold = (
            self._config.index_fall
            if item.kind == INDEX
            else holding_threshold(self._settings, found)
        )
        reference = Reference(venue.session, Decimal(str(found[-1])), threshold)
        self._references[item.conid] = reference
        return reference

    async def _closes(self, item: _Item, venue: _Trading) -> list[float] | str:
        """The daily closes up to the last completed session's; why, when it is not there."""
        try:
            served = await self._client.history.bars(
                item.conid,
                period=days_period(self._config.history_days),
                bar=DAILY_BAR,
                exchange=item.history_exchange,
            )
        except Exception as exc:  # one refused history leaves one security blind
            return f"its daily closes could not be read ({type(exc).__name__})"
        bars = [
            bar
            for bar in session_bars(item.conid, served.bars, venue.zone)
            if bar.session_date <= venue.session and bar.close > 0
        ]
        if not bars or bars[-1].session_date != venue.session:
            return f"IBKR served no close of {venue.session.isoformat()}"
        return [bar.close for bar in bars]

    def _judged(
        self,
        item: _Item,
        venue: _Trading | Judged,
        reads: _Reads,
        before: AlarmReading | None,
        at: datetime,
    ) -> tuple[AlarmReading, MarketFall | None]:
        """What this look says of ``item`` after what the last one said, and the fall it
        confirms."""
        quote = None if before is None else before.quote
        # A suspicion outlives a closed venue and a missing price, until a price disproves it or
        # there is a new close to measure from.
        carried = before if before is not None and _still(before, venue, at) else None
        suspected_at = None if carried is None else carried.suspected_at
        fall = None if carried is None else carried.fall
        session = None if carried is None else carried.session
        until = None if carried is None else carried.until
        confirmed = None
        if isinstance(venue, Judged):
            judged = venue
        else:
            session, until = venue.session, venue.until
            reference = reads.references.get(item.conid, reads.failure)
            served = reads.quotes.get(item.conid)
            if isinstance(reference, str):
                judged = Judged(BLIND, reference)
            elif served is None:
                judged = Judged(BLIND, reads.failure)
            else:
                quote = seen(served, quote, at)
                judged = judge(served, quote, reference, at, self._config)
                if judged.status == CALM:
                    suspected_at = fall = None
                elif judged.fall is not None:
                    suspected_at, fall = suspected_at or at, judged.fall
                    if self._again(suspected_at, quote, at):
                        confirmed = MarketFall(
                            conid=item.conid,
                            name=item.name,
                            kind=item.kind,
                            session=session,
                            at=at,
                            until=until,
                            fall=fall,
                            detail=f"{item.name} {judged.detail}",
                        )
        since = None
        if judged.status == BLIND:
            since = at if before is None or before.blind_since is None else before.blind_since
        reading = AlarmReading(
            conid=item.conid,
            name=item.name,
            kind=item.kind,
            read_at=at,
            status=judged.status,
            detail=judged.detail,
            session=session,
            until=until,
            suspected_at=suspected_at,
            fall=fall,
            blind_since=since,
            quote=quote,
        )
        return reading, confirmed

    def _again(self, suspected_at: datetime, quote: LastQuote, at: datetime) -> bool:
        """Whether a fall proven now confirms the one first proven at ``suspected_at``: long enough
        after it, on a quote that has moved since."""
        waited = at - suspected_at >= timedelta(minutes=self._config.confirm_after_minutes)
        return waited and quote.moved_at > suspected_at


def _still(before: AlarmReading, venue: _Trading | Judged, at: datetime) -> bool:
    """Whether the close ``before`` was measured from is still the last."""
    if isinstance(venue, Judged):
        return before.until is not None and before.until > at
    return before.session == venue.session
