"""The off-hours alarm inside the service: a fall before New York opens, seen by the heartbeats,
stops a cycle's buys and cancels the ones that wait, is told once, and ends at the close.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import AsyncIterator, Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import respx
from alarm_rig import SPY, XDWD, alarmed
from fake_market import FakeMarket
from order_rig import build_rig
from service_rig import SERVICE_VENUES, ServiceRig, build_service_rig, skeleton_market

from obliskiq.calendars.service import Calendars
from obliskiq.config import ObliskConfig
from obliskiq.domain.orders import IntentState, OrderSide
from obliskiq.store import orders as repo

#: Monday 26 October 2026, 11:00 in London and 07:00 in New York: SPY trades before its opening.
MORNING = datetime(2026, 10, 26, 11, 0, tzinfo=UTC)
MONDAY = MORNING.date()
#: New York's close that Monday (still on summer time).
CLOSE = datetime(2026, 10, 26, 20, 0, tzinfo=UTC)


@pytest.fixture
async def service(
    make_session: Callable[..., Any],
    shipped_settings: ObliskConfig,
    tmp_path: Path,
    repo_root: Path,
) -> AsyncIterator[Callable[..., Any]]:
    with respx.mock(assert_all_called=False) as router:
        market = FakeMarket(router)
        opened: list[Any] = []

        async def build(settings: ObliskConfig) -> ServiceRig:
            calendars = Calendars.from_settings(
                settings, reference=date(2026, 10, 9), venues={*SERVICE_VENUES, "XNYS", "XETR"}
            )
            rig = await build_rig(
                settings=settings,
                session=make_session(),
                broker=market,
                tmp_path=tmp_path,
                calendars=calendars,
            )
            opened.append(rig)
            skeleton_market(market)
            for conid in (SPY, XDWD):
                market.bars(conid, [100.0] * 40, last=date(2026, 10, 23))
            s = build_service_rig(rig, settings, calendars, repo_root)
            s.clock.wall.now = MORNING
            indexes(s, spy="100")
            await rig.reconciled()
            return s

        yield build
        for rig in opened:
            await rig.aclose()


def indexes(s: ServiceRig, *, spy: str, xdwd: str = "100") -> None:
    stamp = int(s.clock.now().timestamp() * 1000)
    for conid, bid in ((SPY, spy), (XDWD, xdwd)):
        ask = str(Decimal(bid) + Decimal("0.1"))
        s.broker.quote(conid, bid=bid, ask=ask, last=bid, updated_ms=stamp)


async def beat(s: ServiceRig, *, spy: str) -> None:
    s.clock.wall.now += timedelta(minutes=5)
    indexes(s, spy=spy)
    await s.service.jobs.heartbeat()


async def buys(s: ServiceRig, *states: IntentState) -> list[Any]:
    every = await s.rig.store(repo.intents_in_states, list(states or IntentState))
    return [i.intent for i in every if i.intent.terms.side is OrderSide.BUY]


OPEN_BUYS = (IntentState.PROPOSED, IntentState.APPROVED, IntentState.STAGED, IntentState.SUBMITTED)


async def test_a_fall_before_the_opening_stops_the_cycles_buys_and_ends_by_itself(
    service: Any, shipped_settings: ObliskConfig
) -> None:
    s = await service(alarmed(shipped_settings))
    await beat(s, spy="96")
    await beat(s, spy="95.5")
    (heard,) = s.notifier.heard("ObliskIQ market alarm")
    assert heard is not None
    assert "compras paradas" in heard.subject
    result = await s.service.jobs.cycle("test", MONDAY)
    assert result.plan is not None
    assert result.plan.trades == []
    assert "the market alarm holds new buys" in result.plan.render()
    assert await buys(s) == []
    # It is the alarm at work: neither a tripped breaker nor a degraded cycle.
    assert s.notifier.alerts("breaker.frozen") == []
    assert result.status == "ok"

    s.clock.wall.now = CLOSE + timedelta(hours=15)  # Tuesday morning in Europe
    for conid in (SPY, XDWD):
        s.broker.bars(conid, [100.0] * 40 + [95.0], last=MONDAY)  # type: ignore[attr-defined]
    indexes(s, spy="95", xdwd="95")
    await s.rig.heartbeat_reconciled()
    result = await s.service.jobs.cycle("test", MONDAY + timedelta(days=1))
    assert result.plan is not None
    assert result.plan.trades
    assert len(s.notifier.heard("ObliskIQ market alarm")) == 1


async def test_a_fall_cancels_the_buys_a_cycle_had_already_made(
    service: Any, shipped_settings: ObliskConfig
) -> None:
    s = await service(alarmed(shipped_settings))
    result = await s.service.jobs.cycle("test", MONDAY)
    assert result.plan is not None
    assert result.plan.trades
    assert await buys(s, IntentState.SUBMITTED)
    await beat(s, spy="96")
    before = await buys(s, IntentState.SUBMITTED, IntentState.FILLED)
    await beat(s, spy="95")
    assert await buys(s, IntentState.SUBMITTED) == []
    after = await buys(s, IntentState.CANCELLED, IntentState.FILLED)
    assert {i.intent_id for i in before} <= {i.intent_id for i in after}


async def test_a_dry_run_does_not_look(service: Any, shipped_settings: ObliskConfig) -> None:
    s = await service(alarmed(shipped_settings))
    await s.service.jobs.cycle("test", MONDAY, dry_run=True)
    assert s.broker.asked("history") == []  # type: ignore[attr-defined]


async def test_as_shipped_it_reads_nothing_and_stops_nothing(
    service: Any, shipped_settings: ObliskConfig
) -> None:
    s = await service(shipped_settings)
    for _ in range(3):
        await beat(s, spy="50")
    result = await s.service.jobs.cycle("test", MONDAY)
    assert result.plan is not None
    assert result.plan.trades
    assert s.broker.asked("history") == []  # type: ignore[attr-defined]
    assert s.notifier.heard("ObliskIQ market alarm") == []
