"""The split guard (``decision/share_guard.py``): what it takes for a split, what it leaves alone
until it knows, and what is a price like any other.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest
import respx
from alarm_rig import alarmed
from fake_market import FakeMarket
from order_rig import OPTION, STOCK, US_ETF, Rig, build_rig
from service_rig import RecordingNotifier
from thesis_rig import instrument, thesis

from obliskiq.calendars.service import Calendars
from obliskiq.config import ObliskConfig
from obliskiq.decision.share_guard import ShareGuard, jumped, traded_there
from obliskiq.domain.enums import AssetClass, InstrumentRole
from obliskiq.domain.instrument import Instrument
from obliskiq.domain.market import Bar
from obliskiq.domain.share_change import JUMP, UNEXPLAINED, ShareChange, ShareDoubt
from obliskiq.domain.thesis import ThesisState
from obliskiq.errors import CalendarError
from obliskiq.orchestration.share_guard import ShareRound
from obliskiq.reporting.alerts import AlertBook
from obliskiq.reporting.reporter import Reporter
from obliskiq.store import repos
from obliskiq.store import share_changes as repo
from obliskiq.store import theses as thesis_repo

#: Tuesday 13 October 2026: 04:30 in New York before the opening, and 10:30 in its session.
BEFORE_OPEN = datetime(2026, 10, 13, 8, 30, tzinfo=UTC)
IN_SESSION = datetime(2026, 10, 13, 14, 30, tzinfo=UTC)
MONDAY, TUESDAY = date(2026, 10, 12), date(2026, 10, 13)
CLOSES = [98.0, 99.0, 101.0, 97.0, 100.0]


@dataclass
class GuardRig:
    rig: Rig
    market: FakeMarket
    guard: ShareGuard
    reporter: Reporter | None = None

    async def closes(self, conid: int, closes: list[float], last: date = MONDAY) -> None:
        """What the store holds, and what IBKR serves until a test changes it."""
        await self.rig.store(
            repos.upsert_instrument,
            Instrument(
                conid=conid,
                symbol=f"C{conid}",
                listing_exchange="NYSE",
                currency="USD",
                asset_class=AssetClass.STOCK,
                domicile=None,
                ucits=None,
                kid_status=None,
                share_class=None,
                lot_size=None,
                option_exchange=None,
                history_exchange=None,
                roles=frozenset({InstrumentRole.DATA}),
                superseded_by=None,
                created_at=IN_SESSION - timedelta(days=90),
                superseded_at=None,
            ),
        )
        self.market.bars(conid, closes, last=last)
        held = [
            Bar(conid=conid, session_date=day, open=o, high=h, low=low, close=c, volume=v,
                source="t")
            for day, o, h, low, c, v in self.market.history[conid]
        ]  # fmt: skip
        await self.rig.store(repos.upsert_bars, held)

    async def idea(self, conid: int = STOCK) -> int:
        pinned = instrument(symbol="STK1", conid=conid, listing_exchange="NYSE", currency="USD")
        idea = thesis(instrument=pinned, target=D(150), invalidation=D(90), created_at=BEFORE_OPEN)
        stored = await self.rig.store(thesis_repo.insert_thesis, idea, actor="test")
        return int(stored.thesis_id)

    async def look(self, price: str | None, conid: int = STOCK) -> None:
        if price is None:
            self.market.quotes.pop(conid, None)
        else:
            self.market.quote(conid, bid=price, ask=price, last=price)
        await self.guard.look()

    async def doubt(self, conid: int = STOCK) -> ShareDoubt | None:
        found: dict[int, ShareDoubt] = await self.rig.store(repo.open_doubts)
        return found.get(conid)

    async def terms(self, conid: int = STOCK) -> list[str]:
        return [change.terms for change in await self.rig.store(repo.changes_of, conid)]

    def today(self, open_: float, high: float, low: float, close: float) -> None:
        """The open session's bar, beside the ones served."""
        self.market.history[STOCK].append((TUESDAY, open_, high, low, close, 500.0))


@pytest.fixture
async def rig(
    make_session: Callable[..., Any],
    shipped_settings: ObliskConfig,
    rig_calendars: Calendars,
    tmp_path: Path,
) -> AsyncIterator[GuardRig]:
    with respx.mock(assert_all_called=False) as router:
        market = FakeMarket(router)
        order = await build_rig(
            settings=shipped_settings,
            session=make_session(),
            broker=market,
            tmp_path=tmp_path,
            calendars=rig_calendars,
        )
        order.clock.now = IN_SESSION
        found = GuardRig(order, market, guard_of(order))
        await found.closes(STOCK, CLOSES)
        await found.idea()
        yield found
        await order.aclose()


def guard_of(order: Rig, settings: ObliskConfig | None = None, calendars: Any = None) -> ShareGuard:
    return ShareGuard(
        settings or order.settings,
        client=order.ibkr,
        directory=order.directory,  # type: ignore[arg-type]
        calendars=calendars or order.calendars,
        worker=order.worker,
        now=order.clock,
    )


# ── what it measures ──


def test_a_jump_is_as_far_up_as_it_is_down() -> None:
    move = D("0.18")
    assert jumped(D(80), D(100), move)  # five for four
    assert jumped(D(125), D(100), move)  # four for five
    assert not jumped(D(83), D(100), move)
    assert not jumped(D(120), D(100), move)


def test_a_price_that_walked_there_traded_on_the_way() -> None:
    def bar(high: float | None, low: float | None) -> Bar:
        return Bar(conid=1, session_date=TUESDAY, open=None, high=high, low=low, close=1.0,
                   volume=None, source="t")  # fmt: skip

    move = D("0.18")
    assert traded_there(bar(99, 60), D(100), move)
    assert not traded_there(bar(10.5, 9.5), D(100), move)
    assert traded_there(bar(160, 104), D(100), move)
    assert not traded_there(bar(1010, 990), D(100), move)
    assert not traded_there(bar(None, 60), D(100), move)
    assert not traded_there(None, D(100), move)


# ── a split ──


@pytest.mark.parametrize(
    ("factor", "price", "terms"),
    [
        (0.1, "10", "10 new for 1 old"),
        (8.0, "800", "1 new for 8 old"),
        (0.8, "80", "5 new for 4 old"),
        (1 / 1.1, "90.9", "11 new for 10 old"),
    ],
)
async def test_a_restated_history_is_a_split(
    rig: GuardRig, factor: float, price: str, terms: str
) -> None:
    rig.market.bars(STOCK, [close * factor for close in CLOSES], last=MONDAY)
    await rig.look(price)
    assert await rig.terms() == [terms]
    assert await rig.doubt() is None
    held = await rig.rig.store(repos.bar_series, STOCK, as_of=MONDAY)
    assert held[-1].close == pytest.approx(100 * factor)
    asked = len(rig.market.asked("history"))
    await rig.look(price)  # the price agrees now: nothing else is read
    assert await rig.terms() == [terms]
    assert len(rig.market.asked("history")) == asked


async def test_a_price_near_the_last_close_reads_no_history(rig: GuardRig) -> None:
    await rig.look("96")
    assert rig.market.asked("history") == []
    assert (await rig.doubt(), await rig.terms()) == (None, [])


async def test_a_jump_ibkr_has_not_restated_waits_for_its_history(rig: GuardRig) -> None:
    rig.rig.clock.now = BEFORE_OPEN
    await rig.look("10")
    doubt = await rig.doubt()
    assert doubt is not None
    assert (doubt.kind, doubt.session, doubt.close) == (JUMP, MONDAY, D("100.0"))
    assert "may have split" in doubt.detail
    # Its first session opens on the new shares: still no way from 100 to 10.
    rig.rig.clock.now = IN_SESSION
    rig.today(10.1, 10.4, 9.7, 10.0)
    await rig.look("10")
    assert await rig.doubt() == doubt
    # IBKR restates it.
    rig.market.bars(STOCK, [close / 10 for close in CLOSES], last=MONDAY)
    await rig.look("10")
    assert await rig.doubt() is None
    assert await rig.terms() == ["10 new for 1 old"]


async def test_a_reverse_jump_waits_too(rig: GuardRig) -> None:
    await rig.look("1000")
    assert await rig.doubt() is not None


async def test_a_real_gap_waits_until_that_session_closes(rig: GuardRig) -> None:
    rig.today(70, 72, 66, 68)
    await rig.look("68")
    assert await rig.doubt() is not None
    rig.rig.clock.now = datetime(2026, 10, 13, 20, 5, tzinfo=UTC)  # after New York's close
    await rig.look("68")
    assert await rig.doubt() is None
    assert await rig.terms() == []


async def test_a_doubt_ends_when_the_price_comes_back(rig: GuardRig) -> None:
    await rig.look("60")
    assert await rig.doubt() is not None
    await rig.look("99")
    assert await rig.doubt() is None


async def test_a_fall_that_traded_its_way_down_is_a_fall(rig: GuardRig) -> None:
    rig.today(98, 98.5, 70, 71)
    await rig.look("71")
    assert (await rig.doubt(), await rig.terms()) == (None, [])


async def test_a_move_short_of_a_split_is_a_move(rig: GuardRig) -> None:
    await rig.look("85")
    assert (await rig.doubt(), await rig.terms()) == (None, [])
    assert len(rig.market.asked("history")) == 1


# ── what it cannot tell ──


async def test_no_split_the_bot_knows_waits_for_the_owner(rig: GuardRig) -> None:
    await rig.look("60")
    rig.market.bars(STOCK, [close * 0.63 for close in CLOSES], last=MONDAY)
    await rig.look("60")
    doubt = await rig.doubt()
    assert doubt is not None
    assert doubt.kind == UNEXPLAINED
    await rig.look("63")  # the price agrees with the closes now, and that ends nothing
    assert await rig.doubt() == doubt


async def test_without_a_history_a_jump_still_waits(rig: GuardRig) -> None:
    rig.market.history_refused.add(STOCK)
    await rig.look("85")
    assert await rig.doubt() is None
    await rig.look("10")
    assert await rig.doubt() is not None
    rig.market.history_refused.clear()
    rig.market.bars(STOCK, [close / 10 for close in CLOSES], last=MONDAY)
    await rig.look("10")
    assert await rig.terms() == ["10 new for 1 old"]


async def test_without_a_price_nothing_changes(rig: GuardRig) -> None:
    await rig.look(None)
    assert await rig.doubt() is None
    await rig.look("10")
    doubt = await rig.doubt()
    assert doubt is not None
    await rig.look(None)
    rig.market.quotes[STOCK] = {"conid": STOCK, "31": "C100"}  # the previous close is no price
    await rig.guard.look()
    assert await rig.doubt() == doubt


async def test_the_old_history_served_again_changes_nothing(rig: GuardRig) -> None:
    """After the split IBKR's servers answer with the old closes once more: the price is of the
    new shares, so nothing is asked; and where it jumps too, it is no second split."""
    rig.market.bars(STOCK, [close / 10 for close in CLOSES], last=MONDAY)
    await rig.look("10")
    rig.market.bars(STOCK, CLOSES, last=MONDAY)
    await rig.look("10")
    await rig.look("100")
    assert await rig.terms() == ["10 new for 1 old"]
    held = await rig.rig.store(repos.bar_series, STOCK, as_of=MONDAY)
    assert held[-1].close == pytest.approx(10)
    assert (await rig.doubt()) is not None


async def test_one_share_that_fails_does_not_keep_the_others_waiting(
    rig: GuardRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    await rig.closes(US_ETF, CLOSES)
    await rig.idea(US_ETF)
    judge = rig.guard._judge

    async def fails_on_the_first(share: Any, price: D, at: datetime) -> None:
        if share.conid == STOCK:
            raise ValueError("unreadable")
        await judge(share, price, at)

    monkeypatch.setattr(rig.guard, "_judge", fails_on_the_first)
    rig.market.quote(US_ETF, bid="10", ask="10", last="10")
    await rig.look("10")
    assert await rig.doubt() is None
    assert await rig.doubt(US_ETF) is not None


# ── what it looks at ──


async def test_only_shares_that_matter_are_looked_at(
    rig: GuardRig, shipped_settings: ObliskConfig
) -> None:
    await rig.closes(US_ETF, CLOSES)
    await rig.closes(OPTION, CLOSES)
    await rig.idea(OPTION)
    for conid in (US_ETF, OPTION):
        rig.market.quote(conid, bid="10", ask="10", last="10")
    await rig.look("100")
    # An option's price jumps every day; and nobody holds the fund.
    assert await rig.rig.store(repo.open_doubts) == {}
    # The alarm's index is measured from its close, held or not.
    rig.guard = guard_of(rig.rig, alarmed(shipped_settings))
    await rig.look("100")
    assert list(await rig.rig.store(repo.open_doubts)) == [US_ETF]


async def test_what_has_no_bar_no_name_or_no_calendar_is_left_as_it_is(
    rig: GuardRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    await rig.idea(US_ETF)  # no bar of it is held
    await rig.idea(999)  # nothing describes it
    rig.market.quote(US_ETF, bid="10", ask="10", last="10")
    await rig.look("100")
    assert await rig.rig.store(repo.open_doubts) == {}

    def unknown(*_: Any) -> None:
        raise CalendarError("no calendar")

    monkeypatch.setattr(type(rig.rig.calendars), "last_completed_session", unknown)
    await rig.look("10")
    assert await rig.rig.store(repo.open_doubts) == {}


async def test_with_nothing_to_look_at_it_asks_ibkr_nothing(
    rig: GuardRig,
) -> None:
    await rig.rig.store(
        thesis_repo.move, 1, ThesisState.WITHDRAWN, at=IN_SESSION, actor="t", detail="x"
    )
    asked = len(rig.market.requests)
    await rig.look("10")
    assert len(rig.market.requests) == asked
    assert await rig.rig.store(repo.open_doubts) == {}


# ── what the owner hears ──


@pytest.fixture
def notifier() -> RecordingNotifier:
    return RecordingNotifier()


def round_of(rig: GuardRig, notifier: RecordingNotifier, tmp_path: Path) -> ShareRound:
    reporter = Reporter(notifier, AlertBook(tmp_path / "alerts.json"), language="es")
    made = ShareRound(
        rig.rig.settings, guard=rig.guard, worker=rig.rig.worker, reporter=reporter,
        now=rig.rig.clock,
    )  # fmt: skip
    rig.reporter = reporter
    return made


async def beat(rig: GuardRig, made: ShareRound) -> None:
    await made.run(tell="heartbeat")
    assert rig.reporter is not None
    await rig.reporter.end_round("heartbeat")


async def test_the_owner_hears_once_and_only_of_what_matters(
    rig: GuardRig, notifier: RecordingNotifier, tmp_path: Path
) -> None:
    at = rig.rig.clock()
    for conid, days in ((STOCK, 0), (US_ETF, 0), (STOCK, 60)):  # an idea's, nobody's, an old one
        then = at - timedelta(days=days)
        change = ShareChange(
            conid=conid, new_shares=10 if days == 0 else 2, old_shares=1, last_session=then.date(),
            effective_at=then, recorded_at=then, price_after=D(10), recorded_by="t", detail="t",
        )  # fmt: skip
        await rig.rig.store(repo.insert_change, change)
    for conid in (STOCK, US_ETF):
        doubt = ShareDoubt(
            conid=conid, kind=UNEXPLAINED, opened_at=at, session=MONDAY, close=D(100), detail="d"
        )
        await rig.rig.store(repo.open_doubt, doubt)
    made = round_of(rig, notifier, tmp_path)
    await made.run()  # a cycle's look tells nothing: the heartbeat does
    assert notifier.sent == []
    await beat(rig, made)
    await beat(rig, made)
    (split,) = notifier.heard("ObliskIQ alert: shares.split")
    assert split is not None
    assert split.subject.endswith("Una acción se ha dividido (split)")
    assert "10 acciones por cada 1 de antes" in split.body
    (asked,) = notifier.heard("ObliskIQ alert: shares.doubt")
    assert asked is not None
    assert asked.subject.endswith("IBKR ha rehecho los precios pasados de un valor")


async def test_what_cannot_be_told_stops_nothing(
    rig: GuardRig, notifier: RecordingNotifier, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    made = round_of(rig, notifier, tmp_path)

    async def fails(*_: Any, **__: Any) -> None:
        raise OSError("the store is busy")

    monkeypatch.setattr(made, "_tell", fails)
    await made.run(tell="heartbeat")
    assert "the splits could not be told" in caplog.text
