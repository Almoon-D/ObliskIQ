"""The loss brake at execution: what a tripped breaker, or a fall the off-hours alarm confirmed,
does to buys already planned (MASTER_PLAN §5.11, DECISIONS D211, D225).

The book's breakers are measured by every decision cycle (``decision/breakers.py``). A buy planned
before one tripped may still wait to be sent, or rest at the broker, so the verdict is read again
where money moves: the pre-trade gate refuses the buy (sent, repriced or simulated) and the
executor cancels the one already working. The verdict is of the intent's own book, whatever the
mode is now: a hard trip stands the mode down to shadow while the broker still holds the order.

A sell is never held. Neither is a conversion into the base currency: it brings a sale's proceeds
home. A conversion out of it funds a buy and is held as one. A brake that cannot be read refuses
new buys and cancels nothing: it is no measured loss.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Protocol

from ..config.schema_execution import CurrencyPair
from ..domain.orders import ExecutionMode, OrderIntent, OrderSide, Sleeve
from .fx import conversion_leg


@dataclass(frozen=True, slots=True)
class BrakeVerdict:
    """What one book may not buy now, and why. ``buys``: nothing at all; ``entries``: nothing
    for the thesis book (its shares and its options). ``measured`` and ``entries_measured``: the
    reason of each is a measured fall and not a reading that failed. ``securities``: no more of
    these, by conid, each for a measured fall of its own."""

    buys: str | None = None
    entries: str | None = None
    measured: bool = True
    entries_measured: bool = True
    securities: Mapping[int, str] = field(default_factory=dict)

    def cancels(self, intent: OrderIntent) -> bool:
        """Whether a held ``intent`` already at the broker is cancelled, not only kept from it."""
        return (
            (self.buys is not None and self.measured)
            or intent.conid in self.securities
            or (
                self.entries is not None
                and self.entries_measured
                and intent.sleeve is not Sleeve.CORE
            )
        )


class BuyBrake(Protocol):
    """The verdict of the breakers and the alarm on the book that ``mode`` runs; it never raises."""

    async def verdict(self, mode: ExecutionMode) -> BrakeVerdict: ...


def held_by(
    verdict: BrakeVerdict, intent: OrderIntent, *, pairs: Iterable[CurrencyPair], base: str
) -> str | None:
    """Why the brake holds ``intent``; ``None`` when it does not."""
    terms = intent.terms
    if terms.conversion:
        leg = conversion_leg(pairs, terms)
        if leg is not None and leg.target == base:
            return None
    elif terms.side is OrderSide.SELL:
        return None
    if verdict.buys is not None:
        return verdict.buys
    if intent.conid in verdict.securities:
        return verdict.securities[intent.conid]
    return None if intent.sleeve is Sleeve.CORE else verdict.entries
