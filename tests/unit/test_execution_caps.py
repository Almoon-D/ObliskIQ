"""What the caps of one order and of 24 hours leave for a buy a plan sizes (``execution/caps.py``).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from order_rig import terms

from obliskiq.config import ObliskConfig
from obliskiq.domain.orders import OrderSide, PretradeClearance, RiskEffect
from obliskiq.execution.caps import BuyRoom, DayCleared, buy_room, cleared_in_a_day, order_room

D = Decimal
NAV = D(2100)
NOTHING = DayCleared({}, frozenset(), ())


def cleared(*amounts: str) -> DayCleared:
    spent = {uuid4(): D(amount) for amount in amounts}
    return DayCleared(spent, frozenset(spent), ())


def test_an_order_keeps_what_the_collar_may_add_to_its_price(
    shipped_settings: ObliskConfig,
) -> None:
    # A quarter of 2,100 is 525; at a limit 5 % above, 500 is what may be sized.
    assert order_room(shipped_settings, NAV) == 500
    room = buy_room(shipped_settings, NAV, NOTHING, {})
    assert (room.order, room.day, room.orders) == (500, 1000, 20)
    assert room.units(D("177.5")) == 2
    assert room.units(D(501)) == 0


def test_each_planned_order_takes_its_part_of_the_day(shipped_settings: ObliskConfig) -> None:
    room = buy_room(shipped_settings, NAV, NOTHING, {})
    assert room.less(D(450)).less(D(450)).units(D(50)) == 2
    assert room.less(D(450)).less(D(450)).orders == 18
    assert room.less(D(1200)).units(D(1)) == 0


def test_what_was_cleared_and_what_still_waits_are_both_counted_once(
    shipped_settings: ObliskConfig,
) -> None:
    day = cleared("420")
    (placed,) = day.per_intent
    waiting: dict[UUID, Decimal] = {placed: D(300), uuid4(): D(210)}
    room = buy_room(shipped_settings, NAV, day, waiting)
    assert room.day == (D(1050) - 420 - 210) / D("1.05")
    assert room.orders == 18


def test_a_day_that_cannot_be_added_up_or_has_no_order_left_buys_nothing(
    shipped_settings: ObliskConfig,
) -> None:
    unknown = DayCleared({}, frozenset(), (uuid4(),))
    assert buy_room(shipped_settings, NAV, unknown, {}).units(D(1)) == 0
    assert buy_room(shipped_settings, NAV, cleared("2000"), {}).units(D(1)) == 0
    assert BuyRoom(D(500), D(500), 0).units(D(1)) == 0


@pytest.fixture
async def rig(order_rig: Any) -> Any:
    order_rig.ready()
    order_rig.make_gate()
    return order_rig


async def test_the_day_counts_what_was_sent_or_still_may_be_and_no_sale(rig: Any) -> None:
    bought = await rig.staged()
    used = await rig.gate.clear(bought.intent)
    assert isinstance(used, PretradeClearance)
    sold = await rig.staged(side=OrderSide.SELL)
    await rig.clear(sold.intent, effect=RiskEffect.REDUCES, order_terms=terms(side=OrderSide.SELL))
    day = await rig.store(cleared_in_a_day, now=rig.clock())
    assert dict(day.per_intent) == {bought.intent.intent_id: used.notional_base}
    assert day.placed == {bought.intent.intent_id}
    # Never sent and past its time, it takes nothing; a day later nothing counts.
    later = used.expires_at + timedelta(seconds=1)
    assert (await rig.store(cleared_in_a_day, now=later)).per_intent == {}
    await rig.ledger.spend(used, action=used.action, order_id=None, terms=used.terms)
    assert (await rig.store(cleared_in_a_day, now=later)).placed == {bought.intent.intent_id}
    assert (await rig.store(cleared_in_a_day, now=later + timedelta(days=1))).per_intent == {}


async def test_a_clearance_without_an_amount_is_named(rig: Any) -> None:
    stored = await rig.staged()
    bare = await rig.clear(stored.intent)  # no notional in the base currency
    day = await rig.store(cleared_in_a_day, now=rig.clock())
    assert (day.per_intent, day.unvalued) == ({}, (bare.clearance_id,))
