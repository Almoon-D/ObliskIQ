"""The reserve bought in parts on an account about the size of its book: one order, or 24 hours of
them, may commit only a share of the account (``execution/caps.py``, DECISIONS D243).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from service_rig import EMIM, IBGM, IWDA, ServiceRig

from obliskiq.capital.idle import IdleReason
from obliskiq.config import ObliskConfig
from obliskiq.decision.rebalance_core import RebalancePlan
from obliskiq.domain.orders import IntentState
from obliskiq.store import orders as repo

D = Decimal
#: Monday 26 October 2026, 10:00 in Amsterdam, and the New York cycle while Europe still trades.
MORNING = datetime(2026, 10, 26, 9, 0, tzinfo=UTC)
AFTERNOON = datetime(2026, 10, 26, 14, 30, tzinfo=UTC)
ACCOUNT = 2000


async def started(make: Any, settings: ObliskConfig) -> ServiceRig:
    """An account of 2,000 euros, all of it the book's."""
    capital = settings.capital.model_copy(update={"cap_base": D(ACCOUNT)})
    s: ServiceRig = await make(
        settings=settings.model_copy(update={"capital": capital}), paper=True
    )
    s.broker.cash = {"EUR": (D(ACCOUNT), None), "USD": (D(0), D("0.86"))}
    s.broker.nav = D(ACCOUNT)
    s.broker.settle_cash = True
    return s


async def cycle(s: ServiceRig, at: datetime) -> RebalancePlan:
    """One cycle at ``at``, its orders filled before the next."""
    s.clock.wall.now = at
    await s.rig.reconciled()
    result = await s.service.jobs.cycle("test", at.date())
    assert result.plan is not None
    s.rig.clock.advance(1)
    s.fill_working()
    s.rig.clock.advance(60)
    await s.service.jobs.heartbeat()
    return result.plan


def bought(s: ServiceRig, conid: int) -> list[Decimal]:
    return [D(str(b["quantity"])) for b in s.placed() if b["conid"] == conid]


async def test_an_account_the_size_of_its_book_builds_the_reserve_in_parts(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings)
    first = await cycle(s, MORNING)
    # Seven IBGM are 1,242 euros and one order may commit 500: two go now, 355, not none.
    bond = next(d for d in first.decisions if d.conid == IBGM)
    assert (bond.action, bond.quantity) == ("buy", 2), first.render()
    assert "5 wait for the caps of one order and of 24 hours" in bond.reason
    assert first.idle is not None
    assert dict(first.idle.parts)[IdleReason.CAPS] >= D("177.5") * 4
    assert bought(s, IBGM) == [2]
    assert s.broker.positions[IBGM][0] == 2

    # The day's half of the account is spent: nothing more is asked of the gate until tomorrow.
    second = await cycle(s, AFTERNOON)
    assert sum(len(bought(s, c)) for c in (IBGM, IWDA, EMIM)) <= 5
    late = next(d for d in second.decisions if d.conid == IBGM)
    assert late.action == "skip"
    assert "leave too little for it now" in late.reason

    # The next days buy the rest, and no intent was ever refused for its size.
    for day in range(1, 5):
        await cycle(s, MORNING + timedelta(days=day, minutes=5))
        await cycle(s, AFTERNOON + timedelta(days=day, minutes=5))
    last = await cycle(s, MORNING + timedelta(days=7))
    assert last.trades == [], last.render()
    assert sum(bought(s, IBGM)) == 7
    every = [i.intent for i in await s.rig.store(repo.intents_in_states, list(IntentState))]
    assert {i.state for i in every if not i.terms.conversion} == {IntentState.FILLED}
