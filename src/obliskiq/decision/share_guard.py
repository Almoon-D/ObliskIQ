"""The split guard: nothing is decided on a price of other shares than the ones the bot has
written down (MASTER_PLAN §5.15, DECISIONS D233).

After ten new shares for one, a share bought at 100 is quoted at 10: an idea reads that its level
was lost, the book that it lost nine tenths, and after a reverse split an idea reads a profit
nobody made. So before anything is decided or sent, every heartbeat and every cycle, this looks at
the shares the bot holds and those of its open ideas (and the alarm's indexes, while it is on):

1. A price within ``look_move`` of the last close held is of the same shares. Nothing else is read.
2. Otherwise IBKR's daily history is read again. Where it restates the closes held, the shares
   changed, and everything goes on the new ones (``data/market/share_changes.py``).
3. Where it does not, a price that jumped by ``doubt_move`` or more since the last close and has
   not traded its way there may be a split IBKR has still to restate. The share is left alone: no
   exit, no entry, no new stop, and no reading of the book that holds it. A fall that is real has
   the stop the broker already holds, and is acted on at that session's close.

**A doubt ends by itself** once the history is restated, the price comes back, or the session it
opened in closes with the history as it was: then the price was real. Only a history restated by
no split the bot knows waits for the owner (``obliskiq splits settle``).

What it cannot read it does not judge: without a price nothing changes, and without a history the
last close held stands in for the newest one. VERIFY-LIVE(the quote and the daily history on the
morning of a split).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Final
from zoneinfo import ZoneInfo

from ..calendars.service import Calendars
from ..config.schema import ObliskConfig
from ..data.market.backfill import session_bars
from ..data.market.share_changes import lags, learn, restatement, watched
from ..domain.enums import AssetClass
from ..domain.instrument import TradedInstrument
from ..domain.market import Bar
from ..domain.share_change import JUMP, ShareDoubt
from ..errors import CalendarError
from ..execution.account import quote_read
from ..execution.instruments import UniverseDirectory, describe_pinned
from ..ibkr.client import IbkrClient
from ..ibkr.history import DAILY_BAR, days_period
from ..logging_setup import get_logger
from ..store import repos
from ..store import share_changes as change_repo
from ..store.worker import StoreWorker
from ..util.timeutil import utc_now

log = get_logger("decision.share_guard")

ONE: Final = Decimal(1)
#: Who a split learned of here is recorded by.
GUARD: Final = "the split guard"


def jumped(price: Decimal, close: Decimal, move: Decimal) -> bool:
    """Whether ``price`` is ``move`` or more below ``close``, or as many times above it."""
    return price <= close * (ONE - move) or close <= price * (ONE - move)


def traded_there(bar: Bar | None, close: Decimal, move: Decimal) -> bool:
    """Whether the open session's ``bar`` has traded within ``move`` of ``close``: its price
    walked from there, as no split does."""
    if bar is None or bar.high is None or bar.low is None:
        return False
    high, low = Decimal(str(bar.high)), Decimal(str(bar.low))
    return high > close * (ONE - move) and low * (ONE - move) < close


@dataclass(frozen=True, slots=True)
class _Share:
    """A share looked at, its venue's clock and the last session that closed there."""

    conid: int
    zone: ZoneInfo
    session: date


class ShareGuard:
    """Looks at the shares that matter and records what it learns of them."""

    def __init__(
        self,
        settings: ObliskConfig,
        *,
        client: IbkrClient,
        directory: UniverseDirectory,
        calendars: Calendars,
        worker: StoreWorker,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._settings = settings
        self._config = settings.share_changes
        self._window = timedelta(days=settings.share_changes.history_days)
        self._client = client
        self._directory = directory
        self._calendars = calendars
        self._worker = worker
        self._now = now

    async def look(self) -> None:
        """One look at every share. A share that cannot be judged stays as it was; only a failing
        store, or no quotes at all, raises."""
        at = self._now()
        await describe_pinned(self._directory, self._worker)
        shares = [s for s in map(self._share, await self._conids(at)) if s is not None]
        if not shares:
            return
        quotes = await self._client.marketdata.snapshot(
            [share.conid for share in shares], underlying=True
        )
        for share in shares:
            served = quotes.get(share.conid)
            if served is None:
                continue
            price = quote_read(served, option=False, read_at=at).evidence.reference()
            if price is None:
                continue
            try:
                await self._judge(share, price, at)
            except Exception:  # one share never keeps the others from being looked at
                log.exception("a share could not be judged", extra={"conid": share.conid})

    async def _conids(self, at: datetime) -> list[int]:
        found = set(await self._worker.run(watched, at=at))
        if self._settings.market_alarm.enabled:
            found |= {index.conid for index in self._settings.market_alarm.indexes}
        return sorted(found)

    def _share(self, conid: int) -> _Share | None:
        """``None`` for what is no share, and where the venue's sessions are not known: nothing
        is traded there either."""
        described: TradedInstrument | None = self._directory.describe(conid)
        if described is None or described.asset_class is AssetClass.OPTION:
            return None
        try:
            mic = self._calendars.venue_for_ibkr(described.listing_exchange)
            session = self._calendars.last_completed_session(mic, self._now())
            zone = ZoneInfo(self._calendars.venue(mic).timezone)
        except CalendarError:
            return None
        return None if session is None else _Share(conid, zone, session)

    async def _judge(self, share: _Share, price: Decimal, at: datetime) -> None:
        held = await self._worker.run(
            repos.bar_series,
            share.conid,
            as_of=share.session,
            since=share.session - self._window,
        )
        if not held:
            return
        if not jumped(price, _close(held[-1]), self._config.look_move):
            await self._agrees(share, price, held[-1], at)
            return
        served = await self._served(share)
        found = restatement(held, served, self._settings)
        if found is not None:
            changes = await self._worker.run(change_repo.changes_of, share.conid)
            if not lags(found, changes, self._settings, at=at):
                await self._worker.run(
                    learn,
                    share.conid,
                    found,
                    served,
                    zone=share.zone,
                    at=at,
                    by=GUARD,
                    whole=False,
                )
                return
            served = []
        closed = [bar for bar in served if bar.session_date <= share.session] or held
        newest = closed[-1]
        today = next((bar for bar in served if bar.session_date > newest.session_date), None)
        close, move = _close(newest), self._config.doubt_move
        if not jumped(price, close, move) or traded_there(today, close, move):
            await self._agrees(share, price, newest, at)
            return
        await self._worker.run(
            change_repo.open_doubt,
            ShareDoubt(
                conid=share.conid,
                kind=JUMP,
                opened_at=at,
                session=newest.session_date,
                close=close,
                detail=(
                    f"its price went from {close} at the close of "
                    f"{newest.session_date.isoformat()} to {price} without trading between them: "
                    "it may have split, so nothing is decided on it until IBKR's history says so "
                    "or the session closes"
                ),
            ),
        )

    async def _agrees(self, share: _Share, price: Decimal, bar: Bar, at: datetime) -> None:
        """End a doubt that ends by itself: the price is one of the shares the bot knows."""
        await self._worker.run(
            change_repo.close_doubt,
            share.conid,
            at=at,
            outcome=(
                f"its shares did not change: at {price}, after a close of {bar.close:.6g} on "
                f"{bar.session_date.isoformat()}"
            ),
            kind=JUMP,
        )

    async def _served(self, share: _Share) -> Sequence[Bar]:
        """The daily bars IBKR serves now, the open session's with them; none when it refuses."""
        declared = self._settings.universe.pinned(share.conid)
        try:
            history = await self._client.history.bars(
                share.conid,
                period=days_period(self._config.history_days),
                bar=DAILY_BAR,
                exchange=None if declared is None else declared.history_exchange,
            )
        except Exception as exc:  # the last close held stands in for it
            log.warning(
                "a history could not be read again",
                extra={"conid": share.conid, "error": repr(exc)},
            )
            return []
        return session_bars(share.conid, history.bars, share.zone)


def _close(bar: Bar) -> Decimal:
    return Decimal(str(bar.close))
