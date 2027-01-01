"""A contract that no longer exists, through the whole service: the simulated book lets go of it at
its last close and its idea ends, and nothing else does.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from capital_rig import store_close
from service_rig import CURRENCY, EMIM, IBGM, ServiceRig
from thesis_rig import draft

from obliskiq.capital.managed import CapitalView
from obliskiq.config import ObliskConfig
from obliskiq.decision.ended_contracts import EndedContracts
from obliskiq.decision.thesis_intake import ThesisIntake
from obliskiq.domain.orders import ExecutionMode, IntentRole, IntentState
from obliskiq.domain.share_change import ShareDoubt
from obliskiq.domain.thesis import Thesis, ThesisState
from obliskiq.execution.instruments import UniverseDirectory
from obliskiq.orchestration.parts import build_capital
from obliskiq.store import orders as repo
from obliskiq.store import share_changes as change_repo
from obliskiq.store import theses as thesis_repo

D = Decimal
#: SPPW on Xetra (config/universe.yaml).
SPPW = 355720826
CURRENCY[SPPW] = "EUR"
#: Monday 26 October 2026, 10:00 on Xetra; the last close held is Friday's.
MONDAY = datetime(2026, 10, 26, 9, 0, tzinfo=UTC)
FRIDAY = date(2026, 10, 23)
#: Two sessions of Xetra, Monday's and Tuesday's, have closed without one of its closes.
WEDNESDAY = MONDAY + timedelta(days=2)


def quote(s: ServiceRig, last: str) -> None:
    price = D(last)
    s.broker.quote(
        SPPW, bid=str(price - D("0.02")), ask=str(price + D("0.02")), last=last, sigma="15%"
    )


async def work(s: ServiceRig, minutes: int = 30) -> None:
    for _ in range(minutes // 5):
        s.clock.wall.now += timedelta(minutes=5, seconds=1)
        await s.service.jobs.heartbeat()


async def decide(s: ServiceRig) -> Any:
    """A decision cycle, and what it decided on the idea."""
    result = await s.service.jobs.cycle("test", s.clock.now().date())
    assert result.theses is not None
    (decision,) = result.theses.decisions
    return decision


async def idea(s: ServiceRig) -> Thesis:
    found = await s.rig.store(thesis_repo.get_thesis, 1)
    assert found is not None
    return found  # type: ignore[no-any-return]


async def holding(make: Any, shipped_settings: ObliskConfig, *, paper: bool = False) -> ServiceRig:
    """An idea on SPPW bought at about 45, with its target at 60 and its invalidation at 40."""
    book = shipped_settings.thesis.model_copy(update={"capital_share": D("0.10")})
    capital = shipped_settings.capital.model_copy(update={"cap_base": D(100000)})
    settings = shipped_settings.model_copy(update={"thesis": book, "capital": capital})
    s: ServiceRig = await make(settings=settings, paper=paper)
    s.clock.wall.now = MONDAY
    s.broker.trade_clock, s.broker.settle_cash = s.clock.now, True
    for conid in (SPPW, EMIM, IBGM):  # what trades in euros settles in them
        s.broker.hold(conid, "0", "EUR")
    await s.rig.reconciled()
    s.broker.cash = {"EUR": (D(200000), None), "USD": (D(20000), D("0.86"))}
    s.broker.nav = D(250000)
    for back in range(30):
        day = FRIDAY - timedelta(days=back)
        if day.weekday() < 5:
            await s.rig.store(store_close, SPPW, 45.0, day, volume=1e7)
    quote(s, "45")
    intake = ThesisIntake(s.path.settings, worker=s.rig.worker, now=s.clock.now)
    stored = await intake.submit(
        draft(symbol="SPPW", target=D(60), invalidation=D(40)), actor="test"
    )
    assert not isinstance(stored, list), stored
    assert (await decide(s)).action == "enter"
    if paper:
        await work(s, 10)
        s.clock.wall.now += timedelta(seconds=30)
        s.fill_working()
    await work(s)
    assert (await decide(s)).action == "hold"
    return s


async def view(s: ServiceRig) -> CapitalView:
    found = await build_capital(s.path.settings, s.path, now=s.clock.now).capital.read(
        ExecutionMode.SHADOW
    )
    assert isinstance(found, CapitalView), found
    return found


def retire(s: ServiceRig) -> None:
    """What IBKR served of Sysco's old contract: no quote and no contract details."""
    del s.broker.quotes[SPPW]
    s.broker.retired.add(SPPW)


async def test_a_company_replaced_by_another_ends_its_idea_at_its_last_close(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await holding(make, shipped_settings)
    units = (await decide(s)).held
    before = await view(s)
    retire(s)
    # Its first day without a quote it is valued at its last close, and nothing stops for it.
    held = await decide(s)
    assert (held.action, held.held) == ("hold", units)
    aged = await view(s)
    assert (aged.apart, len(aged.aged)) == (None, 1)
    assert abs(aged.managed - before.managed) < 1
    s.clock.wall.now = WEDNESDAY
    await s.rig.heartbeat_reconciled()
    closed = await decide(s)
    assert (closed.action, closed.reason) == ("close", "ended")
    after = await view(s)
    assert after.holding(SPPW) is None
    assert after.apart is None
    assert after.managed == aged.managed  # sold at what it was valued at, at no cost
    ended = await idea(s)
    assert (ended.state, ended.exit_reason) == (ThesisState.CLOSED, "ended")
    (graded,) = await s.rig.store(thesis_repo.grades, as_of=WEDNESDAY.date())
    assert (graded.exit_price, graded.exit_reason, graded.reached) == (D("45.0"), "ended", False)
    (alert,) = s.notifier.alerts("shares.ended")
    assert "IBKR has no such contract any more" in alert
    assert "its last close is of 2026-10-23" in alert
    (told,) = s.notifier.heard("ObliskIQ alert: shares.ended")
    assert told is not None
    assert "ya no existe" in f"{told.subject} {told.body}"
    (sale,) = [
        i.intent
        for i in await s.rig.store(repo.intents_in_states, list(IntentState))
        if i.intent.conid == SPPW and i.intent.role is IntentRole.EXIT
    ]
    assert (sale.state, sale.mode) == (IntentState.FILLED, ExecutionMode.SHADOW)
    assert s.placed() == []  # nothing was sent for it


async def test_an_exit_that_was_working_ends_with_its_contract(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await holding(make, shipped_settings)
    s.clock.wall.now = WEDNESDAY
    await s.rig.heartbeat_reconciled()
    quote(s, "39.5")
    s.broker.day_bar(SPPW, WEDNESDAY.date(), low=39.0, high=45.0)  # type: ignore[attr-defined]
    assert (await decide(s)).reason == "invalidation"
    retire(s)
    assert (await decide(s)).action == "close"
    exits = {
        i.intent.reason: i.intent.state
        for i in await s.rig.store(repo.intents_in_states, list(IntentState))
        if i.intent.conid == SPPW and i.intent.role is IntentRole.EXIT
    }
    assert exits == {"invalidation": IntentState.EXPIRED, "ended": IntentState.FILLED}
    assert (await view(s)).holding(SPPW) is None


@pytest.mark.parametrize("why", ["halted", "asked in vain", "a session ago", "may have split"])
async def test_a_share_that_may_still_trade_is_kept(
    make: Any, shipped_settings: ObliskConfig, why: str
) -> None:
    s = await holding(make, shipped_settings)
    retire(s)
    s.clock.wall.now = WEDNESDAY
    if why == "halted":  # its contract is still there
        s.broker.retired.clear()
    elif why == "asked in vain":
        s.broker.retired.clear()
        s.broker.unavailable.add("info")
    elif why == "a session ago":
        await s.rig.store(store_close, SPPW, 45.0, MONDAY.date())
    else:
        doubt = ShareDoubt(
            conid=SPPW, kind="jump", opened_at=WEDNESDAY, session=FRIDAY, close=D(45), detail="x"
        )
        await s.rig.store(change_repo.open_doubt, doubt)
    await s.rig.heartbeat_reconciled()
    assert (await decide(s)).action == "hold"
    assert (await idea(s)).state is ThesisState.ACTIVE
    assert s.notifier.alerts("shares.ended") == []


async def test_a_share_nothing_describes_is_kept(make: Any, shipped_settings: ObliskConfig) -> None:
    s = await holding(make, shipped_settings)
    retire(s)
    s.clock.wall.now = WEDNESDAY
    await s.rig.heartbeat_reconciled()
    ended = EndedContracts(
        s.path.settings,
        capital=build_capital(s.path.settings, s.path, now=s.clock.now).capital,
        secdef=s.path.client.secdef,
        calendars=s.path.calendars,
        directory=UniverseDirectory([]),
        worker=s.path.worker,
        now=s.clock.now,
    )
    assert await ended.settle(ExecutionMode.SHADOW) == []


async def test_the_brokers_book_is_never_touched(make: Any, shipped_settings: ObliskConfig) -> None:
    s = await holding(make, shipped_settings, paper=True)
    retire(s)
    s.clock.wall.now = WEDNESDAY
    await s.rig.heartbeat_reconciled()
    assert (await decide(s)).action == "hold"
    assert s.notifier.alerts("shares.ended") == []


async def test_a_look_that_fails_stops_no_cycle(
    make: Any, shipped_settings: ObliskConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = await holding(make, shipped_settings)

    async def fails(_: EndedContracts, __: ExecutionMode) -> None:
        raise RuntimeError("the store is gone")

    monkeypatch.setattr(EndedContracts, "settle", fails)
    assert (await decide(s)).action == "hold"
