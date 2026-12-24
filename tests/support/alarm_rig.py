"""The off-hours alarm over the fake market: its two indexes with a close each to fall from, quotes
stamped by the test's clock, and holdings the test names.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from fake_market import FakeMarket
from order_rig import Rig

from obliskiq.config import ObliskConfig
from obliskiq.decision.market_alarm import Look, MarketAlarm
from obliskiq.domain.orders import ExecutionMode, Sleeve
from obliskiq.store import market_alarm as repo
from obliskiq.store.market_alarm import HOLDING, INDEX, AlarmReading, MarketFall

SPY, XDWD = 756733, 163606916
#: Tuesday 13 October 2026, 04:30 in New York and 10:30 on Xetra: both indexes trade.
BEFORE_NEW_YORK = datetime(2026, 10, 13, 8, 30, tzinfo=UTC)
#: The last completed session then, on both venues.
MONDAY = date(2026, 10, 12)
#: New York's close that Tuesday.
CLOSE = datetime(2026, 10, 13, 20, 0, tzinfo=UTC)
BEAT = timedelta(minutes=5)


def alarmed(settings: ObliskConfig, **changes: Any) -> ObliskConfig:
    """``settings`` with the alarm turned on."""
    alarm = settings.market_alarm.model_copy(update={"enabled": True, **changes})
    return settings.model_copy(update={"market_alarm": alarm})


async def confirmed(
    store: Any, conid: int, at: datetime, name: str = "It", *, kind: str | None = None
) -> MarketFall:
    """Record a fall that holds for the next hour: an index's, or a holding's when ``conid`` is
    no index of these tests. ``store`` runs a repository function (``Rig.store``)."""
    kind = kind or (INDEX if conid in (SPY, XDWD) else HOLDING)
    until = at + timedelta(hours=1)
    fall = MarketFall(conid, name, kind, at.date(), at, until, Decimal("0.08"), f"{name} fell 8.0%")
    await store(repo.save_look, [], [fall])
    return fall


@dataclass
class Holdings:
    """What the book holds, as the capital reader answers it; ``fail`` makes the read fail."""

    held: dict[int, tuple[Sleeve, Decimal]] = field(default_factory=dict)
    fail: bool = False

    async def holdings(self, mode: ExecutionMode) -> dict[int, tuple[Sleeve, Decimal]]:
        if self.fail:
            raise OSError("positions")
        return self.held


@dataclass
class AlarmRig:
    rig: Rig
    market: FakeMarket
    holdings: Holdings
    alarm: MarketAlarm

    def restart(self) -> None:
        """The alarm of a new process over the same store."""
        self.alarm = MarketAlarm(
            self.rig.settings,
            client=self.rig.ibkr,
            capital=self.holdings,  # type: ignore[arg-type]
            directory=self.rig.directory,
            calendars=self.rig.calendars,
            worker=self.rig.worker,
            now=self.rig.clock,
        )

    def hold(self, *conids: int) -> None:
        self.holdings.held = {conid: (Sleeve.CORE, Decimal(1)) for conid in conids}

    def closes(self, conid: int, last: date = MONDAY, *, count: int = 40, swing: float = 0) -> None:
        """``count`` daily closes ending at 100 on ``last``, each ``swing`` away from the next."""
        closes = [100 * (1 + swing * (n % 2)) for n in range(count)]
        self.market.bars(conid, closes[::-1], last=last)

    def price(self, conid: int, bid: str, ask: str | None = None, **kw: Any) -> None:
        """A quote stamped now; without ``ask``, ten cents wide."""
        ask = str(Decimal(bid) + Decimal("0.1")) if ask is None else ask
        kw.setdefault("updated_ms", int(self.rig.clock().timestamp() * 1000))
        self.market.quote(conid, bid=bid, ask=ask, last=bid, **kw)

    async def look(self, **prices: str) -> Look:
        """One look; ``spy`` and ``xdwd`` quote the indexes first."""
        for name, bid in prices.items():
            self.price({"spy": SPY, "xdwd": XDWD}[name], bid)
        return await self.alarm.look(ExecutionMode.PAPER)

    async def beat(self, **prices: str) -> Look:
        """A look one heartbeat later, on the broker session's clock too."""
        self.rig.clock.now += BEAT
        await self.rig.session.clock.sleep(BEAT.total_seconds())
        return await self.look(**prices)


def build_alarm_rig(rig: Rig, market: FakeMarket) -> AlarmRig:
    found = AlarmRig(rig, market, Holdings(), None)  # type: ignore[arg-type]
    rig.clock.now = BEFORE_NEW_YORK
    found.restart()
    for conid in (SPY, XDWD):
        found.closes(conid)
        found.price(conid, "100")
    return found


def of(look: Look, conid: int) -> AlarmReading:
    return next(reading for reading in look.readings if reading.conid == conid)
