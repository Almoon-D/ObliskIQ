"""The off-hours alarm (``decision/market_alarm.py``): what proves a sharp fall, what proves there
is none, and everything that proves neither and must look like neither; the second look, the hold
and how it ends.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import asyncio
import sqlite3
from collections.abc import AsyncIterator, Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from alarm_rig import (
    BEAT,
    BEFORE_NEW_YORK,
    CLOSE,
    MONDAY,
    SPY,
    XDWD,
    AlarmRig,
    alarmed,
    build_alarm_rig,
    of,
)
from fake_market import FakeMarket
from order_rig import OPTION, STOCK, build_rig
from pydantic import ValidationError

from obliskiq.calendars.service import Calendars
from obliskiq.config import ObliskConfig
from obliskiq.config.schema_market_alarm import MarketAlarmConfig
from obliskiq.decision.breakers import StoredBrake, stored_report
from obliskiq.decision.market_alarm import (
    Judged,
    Reference,
    holding_threshold,
    judge,
    market_hold,
    seen,
)
from obliskiq.domain.enums import OptionRight
from obliskiq.domain.orders import ExecutionMode
from obliskiq.domain.share_change import ShareChange, ShareDoubt
from obliskiq.ibkr.models import Quote
from obliskiq.store import market_alarm as repo
from obliskiq.store import share_changes as change_repo
from obliskiq.store.market_alarm import (
    BLIND,
    CALM,
    CLOSED,
    FALLING,
    AlarmReading,
    LastQuote,
    MarketFall,
)

PAPER = ExecutionMode.PAPER


@pytest.fixture
async def rig(
    make_session: Callable[..., Any],
    shipped_settings: ObliskConfig,
    rig_calendars: Calendars,
    tmp_path: Path,
) -> AsyncIterator[AlarmRig]:
    with respx.mock(assert_all_called=False) as router:
        market = FakeMarket(router)
        order = await build_rig(
            settings=alarmed(shipped_settings),
            session=make_session(),
            broker=market,
            tmp_path=tmp_path,
            calendars=rig_calendars,
        )
        yield build_alarm_rig(order, market)
        await order.aclose()


async def verdict(rig: AlarmRig) -> Any:
    order = rig.rig
    return await StoredBrake(order.settings, worker=order.worker, now=order.clock).verdict(PAPER)


async def hold(rig: AlarmRig) -> Any:
    return await rig.rig.store(market_hold, rig.rig.settings, at=rig.rig.clock())


# ── what a price says ──

AT = datetime(2026, 10, 13, 8, 30, tzinfo=UTC)
CLOSE_100 = Reference(MONDAY, D(100), D("0.03"))


def said(config: MarketAlarmConfig, *, moved: timedelta = timedelta(0), **kw: Any) -> Judged:
    """What a quote of 96 to 96.1 that has just moved says, changed by ``kw``."""
    fields: dict[str, Any] = dict.fromkeys(Quote.model_fields)
    fields |= {
        "conid": SPY,
        "bid": 96.0,
        "ask": 96.1,
        "last": 96.0,
        "last_kind": "trade",
        "crossed": False,
        "price_magnifier": 1,
        "market_data_status": "realtime",
        "updated_at": AT,
        **kw,
    }
    quote = Quote.model_validate(fields)
    return judge(quote, LastQuote(*_prices(quote), AT - moved), CLOSE_100, AT, config)


def _prices(quote: Quote) -> tuple[D | None, D | None, D | None]:
    now = seen(quote, None, AT)
    return now.bid, now.ask, now.last


@pytest.mark.parametrize(
    ("bid", "ask", "status"),
    [
        (96.9, 97.0, FALLING),  # exactly 3 % down at the ask
        (96.9, 97.01, BLIND),  # the bid is past it, the ask is not
        (97.0, 97.1, BLIND),
        (97.01, 97.1, CALM),
        (104.0, 104.1, CALM),  # a rise is no alarm
        (50.0, 150.0, BLIND),  # a wide book at night
        (1.0, 1.1, FALLING),
    ],
)
def test_a_fall_is_proven_on_the_ask_and_its_absence_on_the_bid(
    shipped_settings: ObliskConfig, bid: float, ask: float, status: str
) -> None:
    found = said(shipped_settings.market_alarm, bid=bid, ask=ask)
    assert found.status == status
    assert (found.fall is not None) == (status == FALLING)


def test_the_fall_reported_is_the_least_it_can_be(shipped_settings: ObliskConfig) -> None:
    found = said(shipped_settings.market_alarm, bid=90.0, ask=95.0)
    assert found.fall == D("0.05")
    assert "fell 5.0% or more from its close of 2026-10-12 (100)" in found.detail


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"market_data_status": "frozen"}, "its quote is frozen"),
        ({"market_data_status": "none"}, "its quote is none"),
        ({"market_data_status": None}, "its quote is unlabelled"),
        ({"last_kind": "halted"}, "its trading is halted"),
        ({"updated_at": None}, "carries no time"),
        ({"updated_at": AT - timedelta(minutes=21)}, "its quote is of 2026-10-13T08:09"),
        ({"bid": None}, "no bid and ask"),
        ({"ask": None}, "no bid and ask"),
        ({"bid": 0.0}, "no bid and ask"),
        ({"crossed": True}, "no bid and ask"),
        ({"moved": timedelta(minutes=30)}, "stood still since 2026-10-13T08:00"),
    ],
)
@pytest.mark.parametrize("price", [96.0, 100.0], ids=["fallen", "calm"])
def test_a_price_that_cannot_be_relied_on_is_neither_calm_nor_a_fall(
    shipped_settings: ObliskConfig, change: dict[str, Any], why: str, price: float
) -> None:
    config = shipped_settings.market_alarm
    asked = {"bid": price, "ask": price + 0.1, **change}
    found = said(config, **asked)
    assert (found.status, found.fall) == (BLIND, None)
    assert why in found.detail


def test_a_delayed_quote_is_a_price(shipped_settings: ObliskConfig) -> None:
    late = AT - timedelta(minutes=16)
    found = said(shipped_settings.market_alarm, market_data_status="delayed", updated_at=late)
    assert found.status == FALLING


def test_a_holdings_threshold_follows_its_own_volatility(shipped_settings: ObliskConfig) -> None:
    config = shipped_settings.market_alarm.holding

    def swings(by: float) -> list[float]:
        return [100 * (1 + by * (n % 2)) for n in range(40)]

    assert holding_threshold(shipped_settings, swings(0.005)) == config.floor
    assert config.floor < holding_threshold(shipped_settings, swings(0.03)) < config.ceiling
    assert holding_threshold(shipped_settings, swings(0.2)) == config.ceiling
    # Too few closes to measure it: the widest threshold, never the narrowest.
    assert holding_threshold(shipped_settings, swings(0.005)[:10]) == config.ceiling


@pytest.mark.parametrize(
    "change",
    [
        {"indexes": [{"conid": 1, "name": "a"}, {"conid": 1, "name": "b"}]},
        {"indexes": []},
        {"standstill_minutes": 4},
        {"history_days": 20},
        {"index_fall": "0"},
        {"holding": {"floor": "0.2", "ceiling": "0.1", "volatility_multiple": 3.0,
                     "volatility_sessions": 20}},
    ],
)  # fmt: skip
def test_a_configuration_that_contradicts_itself_is_refused(
    shipped_settings: ObliskConfig, change: dict[str, Any]
) -> None:
    shipped = shipped_settings.market_alarm.model_dump()
    with pytest.raises(ValidationError):
        MarketAlarmConfig.model_validate(shipped | change)


def test_an_index_no_instrument_pins_is_refused(shipped_settings: ObliskConfig) -> None:
    tree = shipped_settings.model_dump()
    tree["market_alarm"]["indexes"] = [{"conid": 424242, "name": "Nowhere"}]
    with pytest.raises(ValidationError, match="Nowhere names 424242"):
        ObliskConfig.model_validate(tree)


def test_it_ships_off(shipped_settings: ObliskConfig) -> None:
    assert shipped_settings.market_alarm.enabled is False


# ── the look, before the opening ──


async def test_a_quiet_market_holds_nothing(rig: AlarmRig) -> None:
    look = await rig.look()
    assert [(r.name, r.status) for r in look.readings] == [("S&P 500", CALM), ("MSCI World", CALM)]
    assert (look.confirmed, look.blind_since()) == ((), None)
    found = await verdict(rig)
    assert (found.buys, dict(found.securities)) == (None, {})


async def test_a_fall_before_the_opening_stops_every_buy_until_the_close(rig: AlarmRig) -> None:
    await rig.look()
    first = await rig.beat(spy="96")
    assert (of(first, SPY).status, first.confirmed) == (FALLING, ())
    waiting = await verdict(rig)  # new buys already wait; nothing is cancelled for one reading
    assert "waits for a second look at S&P 500" in waiting.buys
    assert waiting.measured is False

    second = await rig.beat(spy="95.5")
    (fall,) = second.confirmed
    assert (fall.name, fall.session, fall.until) == ("S&P 500", MONDAY, CLOSE)
    assert fall.fall == D("0.044")
    held = await verdict(rig)
    assert "holds new buys until 2026-10-13T20:00:00+00:00" in held.buys
    assert held.measured is True

    # A recovery does not end it; the close does, by itself.
    await rig.beat(spy="100")
    assert (await verdict(rig)).buys is not None
    rig.rig.clock.now = CLOSE - timedelta(seconds=1)
    assert (await verdict(rig)).buys is not None
    rig.rig.clock.now = CLOSE
    assert (await verdict(rig)).buys is None


async def test_one_reading_a_later_price_disproves_leaves_no_trace(rig: AlarmRig) -> None:
    await rig.look(spy="96")
    look = await rig.beat(spy="99")
    assert (of(look, SPY).status, of(look, SPY).suspected_at) == (CALM, None)
    assert (await verdict(rig)).buys is None
    again = await rig.beat(spy="96")  # a new first look, not the second of the old one
    assert again.confirmed == ()


async def test_a_quote_that_has_not_moved_confirms_nothing(rig: AlarmRig) -> None:
    await rig.look(spy="96")
    for _ in range(5):
        look = await rig.beat(spy="96")
        assert (of(look, SPY).status, look.confirmed) == (FALLING, ())
    look = await rig.beat(spy="96")  # half an hour the same: no longer a price
    assert (of(look, SPY).status, look.confirmed) == (BLIND, ())
    # What it proved once is not disproved by silence: new buys go on waiting, none is cancelled.
    waiting = await verdict(rig)
    assert "second look" in waiting.buys
    assert waiting.measured is False


async def test_two_looks_too_close_together_are_one(rig: AlarmRig) -> None:
    await rig.look(spy="96")
    rig.rig.clock.advance(30)
    assert (await rig.look(spy="95")).confirmed == ()
    assert (await rig.beat(spy="95.2")).confirmed != ()


async def test_a_missing_price_neither_starts_a_hold_nor_ends_one(rig: AlarmRig) -> None:
    await rig.look()
    del rig.market.quotes[SPY]
    look = await rig.beat()
    assert (of(look, SPY).status, of(look, XDWD).status) == (BLIND, CALM)
    assert look.blind_since() is None  # another index still has a price
    assert (await verdict(rig)).buys is None

    await rig.beat(spy="96")
    del rig.market.quotes[SPY]
    await rig.beat()
    assert "second look" in (await verdict(rig)).buys
    (fall,) = (await rig.beat(spy="95")).confirmed  # proven again, on a quote that moved
    assert fall.conid == SPY
    del rig.market.quotes[SPY]
    await rig.beat()
    assert (await verdict(rig)).measured is True


async def test_a_broker_that_does_not_answer_is_blind_since_it_stopped(rig: AlarmRig) -> None:
    await rig.look()
    rig.market.unavailable.add("snapshot")
    look = await rig.beat()
    since = rig.rig.clock()
    assert {r.status for r in look.readings} == {BLIND}
    assert look.blind_since() == since
    assert (await rig.beat()).blind_since() == since
    rig.market.unavailable.clear()
    assert (await rig.beat(spy="100.2", xdwd="100.2")).blind_since() is None


async def test_a_restart_remembers_the_first_look_and_the_hold(rig: AlarmRig) -> None:
    await rig.look(spy="96")
    rig.restart()
    assert (await rig.beat(spy="95")).confirmed != ()
    rig.restart()
    assert "holds new buys" in (await verdict(rig)).buys


async def test_a_bot_that_was_off_measures_from_the_last_close_not_from_its_last_look(
    rig: AlarmRig,
) -> None:
    await rig.look()
    rig.rig.clock.now += timedelta(days=1)  # off all Tuesday; the market closed 6 % lower
    for conid in (SPY, XDWD):
        rig.market.bars(conid, [100.0] * 40 + [94.0], last=date(2026, 10, 13))
    rig.restart()
    look = await rig.look(spy="94", xdwd="94")
    assert {r.status for r in look.readings} == {CALM}
    assert of(look, SPY).session == date(2026, 10, 13)


async def test_a_new_close_starts_over(rig: AlarmRig) -> None:
    await rig.look(spy="96")
    rig.rig.clock.now = CLOSE + timedelta(minutes=5)  # New York trades on after its close
    rig.closes(SPY, date(2026, 10, 13))
    look = await rig.look(spy="95.8")
    assert of(look, SPY).session == date(2026, 10, 13)
    assert look.confirmed == ()  # the first look at a fall from the new close
    (fall,) = (await rig.beat(spy="95.9")).confirmed
    assert fall.until == datetime(2026, 10, 14, 20, 0, tzinfo=UTC)


async def test_a_venue_that_does_not_trade_is_closed_and_not_asked(rig: AlarmRig) -> None:
    rig.rig.clock.now = datetime(2026, 10, 13, 7, 30, tzinfo=UTC)  # 03:30 in New York
    look = await rig.look(spy="50", xdwd="100")
    assert (of(look, SPY).status, of(look, XDWD).status) == (CLOSED, CALM)
    assert [asked["conid"] for asked in rig.market.asked("history")] == [str(XDWD)]
    rig.rig.clock.now = datetime(2026, 10, 17, 12, 0, tzinfo=UTC)  # a Saturday
    weekend = await rig.look()
    assert {r.status for r in weekend.readings} == {CLOSED}
    assert weekend.blind_since() is None


async def test_a_suspicion_outlives_the_night(rig: AlarmRig) -> None:
    rig.rig.clock.now = datetime(2026, 10, 13, 23, 58, tzinfo=UTC)  # 19:58 in New York
    rig.closes(SPY, date(2026, 10, 13))
    await rig.look(spy="96")
    rig.rig.clock.now = datetime(2026, 10, 14, 6, 0, tzinfo=UTC)
    assert of(await rig.look(), SPY).status == CLOSED
    assert "second look" in (await verdict(rig)).buys
    rig.rig.clock.now = datetime(2026, 10, 14, 8, 5, tzinfo=UTC)
    assert [fall.conid for fall in (await rig.look(spy="95")).confirmed] == [SPY]


# ── the close it is measured from ──


async def test_without_the_last_close_it_is_blind_and_asks_again_later(rig: AlarmRig) -> None:
    rig.closes(SPY, date(2026, 10, 9))  # Friday's is the last served: Monday's is missing
    look = await rig.look(spy="50")
    assert of(look, SPY).status == BLIND
    assert "no close of 2026-10-12" in of(look, SPY).detail
    asked = len(rig.market.asked("history"))
    rig.closes(SPY)
    assert of(await rig.beat(spy="50"), SPY).status == BLIND
    assert len(rig.market.asked("history")) == asked  # not every heartbeat
    rig.rig.clock.advance(30 * 60)
    assert of(await rig.look(spy="50"), SPY).status == FALLING
    assert len(rig.market.asked("history")) == asked + 1
    await rig.beat()
    assert len(rig.market.asked("history")) == asked + 1  # read once a session


async def test_a_refused_history_blinds_one_security_alone(rig: AlarmRig) -> None:
    rig.market.history_refused.add(SPY)
    look = await rig.look()
    assert (of(look, SPY).status, of(look, XDWD).status) == (BLIND, CALM)
    assert "daily closes could not be read" in of(look, SPY).detail


async def test_the_day_in_progress_is_not_its_close(rig: AlarmRig) -> None:
    rig.market.bars(SPY, [100.0] * 40 + [96.0], last=date(2026, 10, 13))
    assert of(await rig.look(spy="96"), SPY).status == FALLING


async def test_a_calendar_that_ends_is_blind(
    rig: AlarmRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rig.rig.calendars, "next_close", lambda _mic, _at: None)
    look = await rig.look(spy="50")
    assert {r.status for r in look.readings} == {BLIND}
    assert "does not cover" in of(look, SPY).detail


async def test_hours_that_cannot_be_read_are_blind_and_not_closed(rig: AlarmRig) -> None:
    await rig.look()
    rig.rig.clock.now += timedelta(days=3650)  # past what the calendars were built for
    look = await rig.look()
    assert {r.status for r in look.readings} == {BLIND}
    assert "hours cannot be read" in of(look, SPY).detail


async def test_a_slow_read_is_left_to_end_and_never_cancelled(
    rig: AlarmRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.rig.settings = alarmed(rig.rig.settings, timeout_seconds=1)
    rig.restart()
    release, ended = asyncio.Event(), []
    prices = rig.alarm._prices

    async def slow(*args: Any) -> None:
        await release.wait()  # such as a login of the broker session
        await prices(*args)
        ended.append(True)

    monkeypatch.setattr(rig.alarm, "_prices", slow)
    look = await rig.look(spy="50")
    assert "ran out of time" in of(look, SPY).detail
    look = await rig.beat(spy="50")
    assert "still reading" in of(look, SPY).detail
    release.set()
    assert rig.alarm._reading is not None
    await rig.alarm._reading
    assert ended == [True]
    assert of(await rig.beat(spy="50"), SPY).status == FALLING


# ── the holdings ──


async def test_a_holdings_fall_holds_that_holding_alone(rig: AlarmRig) -> None:
    rig.hold(STOCK)
    rig.closes(STOCK)
    rig.price(STOCK, "94")
    await rig.look()
    assert (await verdict(rig)).buys is None  # one reading of one holding stops nothing
    rig.price(STOCK, "93.5")
    (fall,) = (await rig.beat()).confirmed
    assert (fall.name, fall.kind) == ("STK1", "holding")
    found = await verdict(rig)
    assert found.buys is None
    assert list(found.securities) == [STOCK]
    assert "holds buys of STK1" in found.securities[STOCK]


async def test_a_holding_that_swings_more_needs_a_deeper_fall(rig: AlarmRig) -> None:
    rig.hold(STOCK)
    rig.closes(STOCK, swing=0.03)  # about 3 % a day: sharp from about 9 %
    rig.price(STOCK, "93")
    assert of(await rig.look(), STOCK).status == CALM
    rig.price(STOCK, "88")
    assert of(await rig.beat(), STOCK).status == FALLING


async def test_a_share_that_may_have_split_is_no_fall_until_it_is_known(rig: AlarmRig) -> None:
    """Ten new shares for one: a tenth of the price, on the close of the old shares."""
    rig.hold(STOCK)
    rig.closes(STOCK)
    rig.price(STOCK, "99")
    assert of(await rig.look(), STOCK).status == CALM  # its close of 100 is read, and kept
    at = rig.rig.clock()
    doubt = ShareDoubt(
        conid=STOCK,
        kind="jump",
        opened_at=at,
        session=MONDAY,
        close=D(100),
        detail="may have split",
    )
    await rig.rig.store(change_repo.open_doubt, doubt)
    rig.price(STOCK, "10")
    for look in (await rig.look(), await rig.beat()):
        found = of(look, STOCK)
        assert (found.status, found.detail, look.confirmed) == (BLIND, "may have split", ())

    # It did: the close it is measured from is read again, on the new shares.
    change = ShareChange(
        conid=STOCK,
        new_shares=10,
        old_shares=1,
        last_session=MONDAY,
        effective_at=at - timedelta(hours=4),
        recorded_at=at,
        price_after=D(10),
        recorded_by="test",
        detail="test",
    )
    await rig.rig.store(change_repo.insert_change, change)
    await rig.rig.store(
        change_repo.close_doubt, STOCK, at=rig.rig.clock(), outcome="it split", kind="jump"
    )
    rig.market.bars(STOCK, [10.0] * 40, last=MONDAY)
    assert of(await rig.beat(), STOCK).status == CALM
    assert (await verdict(rig)).securities == {}
    rig.price(STOCK, "9.3")
    assert of(await rig.beat(), STOCK).status == FALLING  # a fall of the new shares is one


async def option_row(rig: AlarmRig, right: OptionRight) -> None:
    def write(store: Any) -> None:
        store.execute("PRAGMA foreign_keys = OFF")
        store.execute("PRAGMA ignore_check_constraints = ON")
        store.execute(
            "INSERT INTO thesis_options (thesis_id, option_conid, underlying_conid, symbol, "
            'exchange, description, currency, expiry, strike, "right", multiplier, contracts, '
            "close_by, prob_target_at_entry, underlying_entry, twin_size_base) VALUES "
            "(1, ?, ?, 'STK1 C100', 'CBOE', 'x', 'USD', '2027-01-15', 100, ?, 100, 1, "
            "'2027-01-01', 0.5, '100', '1000')",
            (OPTION, STOCK, right.value),
        )

    await rig.rig.store(write)


async def test_a_call_is_watched_through_its_underlying_and_held_with_it(rig: AlarmRig) -> None:
    await option_row(rig, OptionRight.CALL)
    rig.hold(OPTION)
    rig.closes(STOCK)
    rig.price(STOCK, "90")
    assert of(await rig.look(), STOCK).status == FALLING
    rig.price(STOCK, "89")
    await rig.beat()
    assert set((await verdict(rig)).securities) == {STOCK, OPTION}


async def test_a_put_is_not_watched(rig: AlarmRig) -> None:
    await option_row(rig, OptionRight.PUT)
    rig.hold(OPTION)
    assert [r.conid for r in (await rig.look()).readings] == [SPY, XDWD]


async def test_holdings_that_cannot_be_read_are_watched_as_last_seen(rig: AlarmRig) -> None:
    rig.hold(STOCK)
    rig.closes(STOCK)
    rig.price(STOCK, "100")
    await rig.look()
    rig.holdings.fail = True
    rig.price(STOCK, "90")
    assert of(await rig.beat(), STOCK).status == FALLING
    rig.holdings.fail = False
    rig.hold()
    assert STOCK not in [r.conid for r in (await rig.beat()).readings]


async def test_a_holding_nobody_describes_is_blind(rig: AlarmRig) -> None:
    rig.hold(424242)
    reading = of(await rig.look(), 424242)
    assert (reading.name, reading.status) == ("424242", BLIND)


# ── how a hold ends, and off ──


async def test_the_owner_ends_a_hold_and_the_same_fall_does_not_bring_it_back(
    rig: AlarmRig,
) -> None:
    rig.hold(STOCK)
    rig.closes(STOCK)
    rig.price(STOCK, "90")
    await rig.look(spy="96")
    rig.price(STOCK, "89")
    await rig.beat(spy="95")
    at = rig.rig.clock()
    ended = await rig.rig.store(repo.release, at=at, actor="owner", reason="bought the dip")
    assert {fall.conid for fall in ended} == {SPY, STOCK}
    rig.price(STOCK, "85")
    assert (await rig.beat(spy="90")).confirmed == ()
    found = await verdict(rig)
    assert (found.buys, dict(found.securities)) == (None, {})
    assert await rig.rig.store(repo.release, at=at, actor="owner", reason="again") == []


async def test_the_owner_ends_a_fall_that_waits_for_its_second_look(rig: AlarmRig) -> None:
    await rig.look(spy="96")
    at = rig.rig.clock()
    (ended,) = await rig.rig.store(repo.release, at=at, actor="owner", reason="a bad quote")
    assert (ended.conid, ended.fall) == (SPY, D("0.039"))
    assert (await rig.beat(spy="95")).confirmed == ()
    assert (await verdict(rig)).buys is None


async def test_two_indexes_hold_until_the_later_of_their_closes(rig: AlarmRig) -> None:
    await rig.look(spy="96", xdwd="96")
    await rig.beat(spy="95", xdwd="95")
    xetra_closes = datetime(2026, 10, 13, 15, 30, tzinfo=UTC)
    held = await hold(rig)
    assert {fall.until for fall in held.market} == {xetra_closes, CLOSE}
    assert f"until {CLOSE.isoformat()}" in held.everything
    rig.rig.clock.now = xetra_closes
    assert [fall.conid for fall in (await hold(rig)).market] == [SPY]


async def test_turned_off_it_holds_nothing_whatever_it_had_seen(
    rig: AlarmRig, shipped_settings: ObliskConfig
) -> None:
    await rig.look(spy="96")
    await rig.beat(spy="95")
    at = rig.rig.clock()
    report = await rig.rig.store(stored_report, shipped_settings, "broker", at=at)
    assert (report.alarm, report.buys_refused, report.refused(SPY)) == (None, None, None)
    assert await rig.rig.store(market_hold, shipped_settings, at=at) is None


async def test_the_breakers_reason_comes_first_and_a_measured_fall_still_cancels(
    rig: AlarmRig,
) -> None:
    await rig.look(spy="96")
    await rig.beat(spy="95")
    at = rig.rig.clock()
    report = await rig.rig.store(
        stored_report, rig.rig.settings, "broker", at=at, live="nothing could be read"
    )
    assert report.breaker_refusal == report.buys_refused
    assert "cannot be read" in str(report.buys_refused)
    assert report.measured is True  # the alarm's fall was measured
    assert any("market alarm holds new buys" in line for line in report.lines())


# ── what the store keeps ──


def fall(**kw: Any) -> MarketFall:
    fields: dict[str, Any] = {
        "conid": 1,
        "name": "A",
        "kind": "holding",
        "session": MONDAY,
        "at": BEFORE_NEW_YORK,
        "until": CLOSE,
        "fall": D("0.1"),
        "detail": "fell",
    }
    return MarketFall(**(fields | kw))


async def test_a_recorded_fall_does_not_change_and_is_not_deleted(rig: AlarmRig) -> None:
    store = rig.rig.store
    assert await store(repo.save_look, [], [fall()]) == [fall()]
    assert await store(repo.save_look, [], [fall(fall=D("0.2"))]) == []
    for sql in (
        "DELETE FROM market_alarm_falls",
        "UPDATE market_alarm_falls SET fall = '0.5'",
        "UPDATE market_alarm_falls SET until = '2030-01-01T00:00:00Z'",
        "UPDATE market_alarm_falls SET released_at = '2026-10-13T09:00:00Z'",  # by no one
    ):
        with pytest.raises(sqlite3.IntegrityError):
            await store(lambda s, sql=sql: s.execute(sql))
    await store(repo.release, at=BEFORE_NEW_YORK, actor="owner", reason="why")
    with pytest.raises(sqlite3.IntegrityError, match="stays released"):
        await store(
            lambda s: s.execute(
                "UPDATE market_alarm_falls SET released_at = NULL, released_by = NULL, "
                "release_reason = NULL"
            )
        )


async def test_a_reading_is_read_back_as_it_was_written(rig: AlarmRig) -> None:
    quote = LastQuote(D("95.9"), None, D(96), AT - BEAT)
    whole = AlarmReading(
        1, "A", "index", AT, FALLING, "fell", MONDAY, CLOSE, AT, D("0.04"), None, quote
    )
    bare = AlarmReading(2, "B", "holding", AT, CLOSED, "closed")
    await rig.rig.store(repo.save_look, [bare, whole], [])
    assert await rig.rig.store(repo.readings) == [whole, bare]
    assert await rig.rig.store(repo.suspected, at=AT) == [whole]
    assert await rig.rig.store(repo.suspected, at=CLOSE) == []


async def test_a_history_that_breaks_mid_answer_blinds_and_does_not_raise(
    rig: AlarmRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_a: Any, **_kw: Any) -> Any:
        raise httpx.ReadError("cut")

    monkeypatch.setattr(rig.rig.ibkr.marketdata, "snapshot", broken)
    look = await rig.look()
    assert {r.detail for r in look.readings} == {"the prices could not be read (ReadError)"}
