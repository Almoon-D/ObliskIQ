"""What the caps of an order that adds risk leave (``execution.pretrade.caps``, MASTER_PLAN §5.12).

An order may commit a share of the account's NAV, the orders of any 24 hours another, and so many
may be sent. The pre-trade gate refuses what goes beyond (``execution/pretrade.py``); a plan that
buys more than that buys in parts, one order at a time, so it reads the same count
(:func:`cleared_in_a_day`) and asks for no more than the gate would clear (:class:`BuyRoom`).

An order is judged at its limit, which may sit above the price a plan sizes it at by as much as
the collar allows (``execution.collar.max_fraction``), and is judged again on every reprice. So
the room a plan sees leaves that much out (DECISIONS D243).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import ROUND_FLOOR, Decimal
from typing import Final
from uuid import UUID

from ..config.schema import ObliskConfig
from ..domain.orders import ClearanceAction, RiskEffect
from ..store import orders as repo
from ..store.db import Store

ZERO = Decimal(0)
ONE = Decimal(1)

#: The window the daily caps add up: the last 24 hours, not a calendar day.
CAP_WINDOW: Final = timedelta(days=1)


@dataclass(frozen=True, slots=True)
class DayCleared:
    """The orders adding risk cleared in the last 24 hours: each intent's largest commitment in
    the base currency, the intents placed, and the clearances that carry no such amount (the
    day's total cannot be known then)."""

    per_intent: Mapping[UUID, Decimal]
    placed: frozenset[UUID]
    unvalued: tuple[UUID, ...]


def cleared_in_a_day(store: Store, *, now: datetime) -> DayCleared:
    """What was cleared since :data:`CAP_WINDOW` ago and was used or still may be. A conversion
    funds a trade that is counted already."""
    per_intent: dict[UUID, Decimal] = {}
    placed: set[UUID] = set()
    unvalued: list[UUID] = []
    for entry in repo.clearances_issued(store, since=now - CAP_WINDOW, as_of=now):
        clearance = entry.clearance
        if clearance.effect is not RiskEffect.ADDS or clearance.terms.conversion:
            continue
        if entry.used_at is None and clearance.expires_at <= now:
            continue
        amount = clearance.notional_base
        if amount is None:
            unvalued.append(clearance.clearance_id)
            continue
        per_intent[clearance.intent_id] = max(per_intent.get(clearance.intent_id, ZERO), amount)
        if clearance.action is ClearanceAction.PLACE:
            placed.add(clearance.intent_id)
    return DayCleared(per_intent, frozenset(placed), tuple(unvalued))


@dataclass(frozen=True, slots=True)
class BuyRoom:
    """What one buy may commit, what is left of the day for all of them, and how many more orders
    it has, in the base currency at the price a plan sizes them at."""

    order: Decimal
    day: Decimal
    orders: int

    def units(self, unit: Decimal) -> Decimal:
        """The most whole units worth ``unit`` each that one order may buy now."""
        if self.orders <= 0:
            return ZERO
        most = max(ZERO, min(self.order, self.day)) / unit
        return most.to_integral_value(rounding=ROUND_FLOOR)

    def less(self, notional: Decimal) -> BuyRoom:
        """The room once an order of ``notional`` is planned."""
        return replace(self, day=self.day - notional, orders=self.orders - 1)


def order_room(settings: ObliskConfig, nav: Decimal) -> Decimal:
    """What one order may be sized at, its limit's collar left out."""
    caps = settings.execution.pretrade.caps
    return nav * caps.max_order_fraction_of_nav / _at_limit(settings)


def buy_room(
    settings: ObliskConfig,
    nav: Decimal,
    cleared: DayCleared,
    waiting: Mapping[UUID, Decimal],
) -> BuyRoom:
    """The room for more buys on an account worth ``nav``. ``waiting``: what the open buys commit
    by intent; one not cleared yet will take its part of the day."""
    caps = settings.execution.pretrade.caps
    ahead = {key: amount for key, amount in waiting.items() if key not in cleared.per_intent}
    spent = sum(cleared.per_intent.values(), ZERO) + sum(ahead.values(), ZERO)
    left = ZERO if cleared.unvalued else nav * caps.max_daily_fraction_of_nav - spent
    return BuyRoom(
        order=order_room(settings, nav),
        day=max(ZERO, left) / _at_limit(settings),
        orders=caps.max_orders_per_day - len(cleared.placed | ahead.keys()),
    )


def _at_limit(settings: ObliskConfig) -> Decimal:
    """How far above its sizing price an order's limit may sit, as a factor."""
    return ONE + Decimal(str(settings.execution.collar.max_fraction))
