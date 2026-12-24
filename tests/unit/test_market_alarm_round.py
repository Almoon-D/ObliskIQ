"""The off-hours alarm's round (``orchestration/market_alarm.py``): what the owner hears of it, once
and in one message, and that nothing it meets stops the job it runs in.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import respx
from alarm_rig import BEAT, BEFORE_NEW_YORK, SPY, XDWD, AlarmRig, alarmed, build_alarm_rig
from fake_market import FakeMarket
from order_rig import EUR_ETF, STOCK, build_rig
from service_rig import RecordingNotifier

from obliskiq.calendars.service import Calendars
from obliskiq.config import ObliskConfig
from obliskiq.domain.orders import ExecutionMode
from obliskiq.orchestration.market_alarm import AlarmRound
from obliskiq.reporting import brief
from obliskiq.reporting.alerts import AlertBook
from obliskiq.reporting.reporter import Reporter
from obliskiq.store import market_alarm as repo
from obliskiq.store.market_alarm import HOLDING, INDEX, MarketFall

MADRID = ZoneInfo("Europe/Madrid")


@dataclass
class Told:
    alarm: AlarmRig
    round: AlarmRound
    reporter: Reporter
    notifier: RecordingNotifier

    async def beat(self, *, blind_to: str | None = "heartbeat", **prices: str) -> None:
        """A heartbeat's round and its end, ``prices`` quoting the indexes first."""
        self.alarm.rig.clock.now += BEAT
        await self.alarm.rig.session.clock.sleep(BEAT.total_seconds())
        for name, bid in prices.items():
            self.alarm.price({"spy": SPY, "xdwd": XDWD}[name], bid)
        await self.round.run(blind_to=blind_to)
        await self.reporter.end_round("heartbeat")

    def falls(self) -> list[tuple[str, str]]:
        return [m for m in self.notifier.sent if m[0].startswith("ObliskIQ market alarm")]


@pytest.fixture
async def told(
    make_session: Callable[..., Any],
    shipped_settings: ObliskConfig,
    rig_calendars: Calendars,
    tmp_path: Path,
) -> AsyncIterator[Told]:
    settings = alarmed(shipped_settings)
    with respx.mock(assert_all_called=False) as router:
        market = FakeMarket(router)
        rig = await build_rig(
            settings=settings,
            session=make_session(),
            broker=market,
            tmp_path=tmp_path,
            calendars=rig_calendars,
        )
        alarm = build_alarm_rig(rig, market)
        notifier = RecordingNotifier()
        reporter = Reporter(
            notifier, AlertBook(tmp_path / "alerts.json"), language="es", zone=MADRID
        )

        async def mode() -> ExecutionMode:
            return ExecutionMode.PAPER

        made = AlarmRound(
            settings,
            alarm=alarm.alarm,
            mode=mode,
            worker=rig.worker,
            reporter=reporter,
            now=rig.clock,
        )
        yield Told(alarm, made, reporter, notifier)
        await rig.aclose()


async def test_a_quiet_day_says_nothing(told: Told) -> None:
    for step in range(5):
        await told.beat(spy=f"100.{step}", xdwd=f"100.{step}")
    assert told.notifier.sent == []


async def test_a_confirmed_index_fall_is_told_once_in_plain_spanish(told: Told) -> None:
    await told.beat(spy="96")
    assert told.falls() == []  # one reading is not told
    await told.beat(spy="95.5")
    await told.beat(spy="94")
    ((subject, body),) = told.falls()
    assert subject == "ObliskIQ market alarm: new buys stopped"
    assert "S&P 500 fell 4.4% or more" in body
    assert "Held until 2026-10-13T20:00:00+00:00" in body
    (heard,) = told.notifier.heard("ObliskIQ market alarm")
    assert heard is not None
    assert heard.subject == "🚨 Caída fuerte de la bolsa: compras paradas"
    assert "S&P 500: ha caído un 4,4 % o más desde su último cierre." in heard.body
    assert "hasta el 13/10/2026 a las 22:00" in heard.body  # New York's close, on Madrid's clock
    assert "La alarma no vende nada" in heard.body


async def test_holdings_that_fall_together_make_one_message_and_later_ones_wait(
    told: Told,
) -> None:
    alarm = told.alarm
    alarm.hold(STOCK)
    alarm.closes(STOCK)
    alarm.closes(EUR_ETF)
    alarm.price(STOCK, "90")
    await told.beat()
    alarm.price(STOCK, "89")
    alarm.hold(STOCK, EUR_ETF)
    alarm.price(EUR_ETF, "90")
    await told.beat()
    assert len(told.falls()) == 1
    alarm.price(EUR_ETF, "89")
    await told.beat()
    assert len(told.falls()) == 1  # held at once, told when the gap has passed
    assert {fall.conid for fall in await alarm.rig.store(repo.in_force, at=alarm.rig.clock())} == {
        STOCK,
        EUR_ETF,
    }
    alarm.rig.clock.now += timedelta(minutes=60)
    await told.beat()
    assert [subject for subject, _ in told.falls()] == ["ObliskIQ market alarm: a holding fell"] * 2
    assert "EXV1" in told.falls()[1][1]
    assert "STK1" not in told.falls()[1][1]


async def test_an_index_fall_does_not_wait_for_the_gap(told: Told) -> None:
    alarm = told.alarm
    alarm.hold(STOCK)
    alarm.closes(STOCK)
    alarm.price(STOCK, "90")
    await told.beat()
    alarm.price(STOCK, "89")
    await told.beat(spy="96")
    await told.beat(spy="95")
    assert [subject for subject, _ in told.falls()] == [
        "ObliskIQ market alarm: a holding fell",
        "ObliskIQ market alarm: new buys stopped",
    ]


async def test_a_message_that_does_not_arrive_is_sent_again(told: Told) -> None:
    told.notifier.fail = True
    await told.beat(spy="96")
    await told.beat(spy="95")
    assert told.falls() == []
    told.notifier.fail = False
    await told.beat()
    await told.beat()
    assert len(told.falls()) == 1


async def test_an_alarm_without_prices_says_so_once_until_they_come_back(told: Told) -> None:
    told.alarm.market.quotes.clear()
    for _ in range(24):  # two hours but one heartbeat
        await told.beat()
    assert told.notifier.sent == []
    for _ in range(6):
        await told.beat()
    (alert,) = told.notifier.alerts("market_alarm.blind")
    assert "no index has had a reliable price since 2026-10-13T08:35:00+00:00" in alert
    (heard,) = told.notifier.heard("ObliskIQ alert: market_alarm.blind")
    assert heard is not None
    assert "la alarma no la verá" in heard.body
    await told.beat(spy="100", xdwd="100")
    told.alarm.market.quotes.clear()
    for _ in range(26):
        await told.beat()
    assert len(told.notifier.alerts("market_alarm.blind")) == 2  # a new silence is a new alert


async def test_a_cycles_round_leaves_the_condition_to_the_heartbeat(told: Told) -> None:
    told.alarm.market.quotes.clear()
    for _ in range(30):
        await told.beat(blind_to=None)
    assert told.notifier.sent == []


async def test_a_look_that_breaks_stops_nothing(
    told: Told, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(_mode: Any) -> Any:
        raise RuntimeError("bug")

    monkeypatch.setattr(told.alarm.alarm, "look", broken)
    await told.beat()
    assert told.notifier.sent == []


# ── the owner's words ──


def fall(name: str, kind: str = HOLDING, by: str = "0.08", hours: int = 12) -> MarketFall:
    at = BEFORE_NEW_YORK
    until = at + timedelta(hours=hours)
    return MarketFall(len(name), name, kind, at.date(), at, until, D(by), "it fell")


def test_the_market_message_names_the_indexes_first_and_the_last_end() -> None:
    falls = [fall("NVDA"), fall("S&P 500", INDEX), fall("MSCI World", INDEX, hours=7)]
    said = brief.market_falls(falls, zone=MADRID)
    lines = said.body.splitlines()
    assert [line.partition(":")[0] for line in lines[:3]] == ["• S&P 500", "• MSCI World", "• NVDA"]
    assert "hasta el 13/10/2026 a las 22:30" in said.body


@pytest.mark.parametrize("kind", [INDEX, HOLDING])
@pytest.mark.parametrize("count", [1, 3, 12])
def test_whatever_falls_the_message_stays_short(kind: str, count: int) -> None:
    falls = [fall(f"NAME{n}", kind) for n in range(count)]
    said = brief.market_falls(falls, zone=MADRID)
    assert len(said.body) <= 720
    assert len(said.subject) <= 80
    assert "La alarma no vende nada" in said.body
    if count > 5:
        assert "NAME11" not in said.body


def test_a_holdings_message_says_it_may_be_no_bad_news() -> None:
    said = brief.market_falls([fall("NVDA")], zone=MADRID)
    assert said.subject == "⚠️ Caída fuerte de NVDA"
    assert "NVDA: ha caído un 8 % o más desde su último cierre." in said.body
    assert "dividendo" in said.body
    assert "Vender es decisión tuya" in said.body
