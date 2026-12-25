"""A change of a security's shares: a split, or a reverse split (MASTER_PLAN §5.15).

Ten new shares for each old one leave a holding worth the same: ten times the shares at a tenth of
the price. Whatever was written before the change (a fill, an idea's price level, a stop) is of the
old shares, and beside a price of the new ones it reads as a crash or a surge that nobody had.
:class:`ShareChange` says how to read it: :meth:`~ShareChange.shares` for a quantity,
:meth:`~ShareChange.price` for a price. What was written is never edited.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Iterable
from datetime import date, datetime
from decimal import ROUND_FLOOR, Decimal
from math import gcd
from typing import Final, Literal, Self

from pydantic import PositiveInt, model_validator

from .base import Conid, DomainModel, NonEmptyText, UtcDatetime
from .orders import Fill, PositiveAmount

#: How finely a price level is kept once restated: finer than any tick.
PRICE_PLACES: Final = Decimal("0.000001")
#: How finely a quantity is kept once restated: thirds of a share add up to whole shares again.
SHARE_PLACES: Final = Decimal("0.000001")

#: Why a share is left alone: its price jumped and nothing says yet whether its shares changed, or
#: its history was restated by a figure that is no split.
type DoubtKind = Literal["jump", "unexplained"]
JUMP: Final[DoubtKind] = "jump"
UNEXPLAINED: Final[DoubtKind] = "unexplained"


class ShareChange(DomainModel):
    """``new_shares`` for every ``old_shares`` of ``conid``.

    ``last_session`` is the last session traded on the old shares and ``effective_at`` the end of
    that day in its venue: a fill before it is of the old shares. ``recorded_at`` is when the bot
    learned of it and put the stored bars on the new shares: a level, a stop or an account reading
    written before it is of the old ones. ``price_after`` is the last old session's close on the
    new shares, what a fraction of a new share is valued at."""

    change_id: PositiveInt | None = None
    conid: Conid
    new_shares: PositiveInt
    old_shares: PositiveInt
    last_session: date
    effective_at: UtcDatetime
    recorded_at: UtcDatetime
    price_after: PositiveAmount
    recorded_by: NonEmptyText
    detail: NonEmptyText

    @model_validator(mode="after")
    def _a_change(self) -> Self:
        if self.new_shares == self.old_shares:
            raise ValueError("as many new shares as old ones is no change")
        if gcd(self.new_shares, self.old_shares) != 1:
            raise ValueError("a change of shares is stated in its lowest terms")
        return self

    def shares(self, quantity: Decimal) -> Decimal:
        """A quantity of old shares in new ones."""
        return quantity * self.new_shares / self.old_shares

    def price(self, price: Decimal) -> Decimal:
        """A price of an old share as one of a new share."""
        return _kept(price * self.old_shares / self.new_shares)

    @property
    def terms(self) -> str:
        return f"{self.new_shares} new for {self.old_shares} old"


class ShareDoubt(DomainModel):
    """A share nothing is decided on until it is known whether its shares changed. ``session`` and
    ``close`` are the newest close held before it, on the old shares."""

    doubt_id: PositiveInt | None = None
    conid: Conid
    kind: Literal["jump", "unexplained"]
    opened_at: UtcDatetime
    session: date
    close: PositiveAmount
    detail: NonEmptyText


def _kept(price: Decimal) -> Decimal:
    """``price`` as it is when it is short, else to :data:`PRICE_PLACES`."""
    rounded = price.quantize(PRICE_PLACES)
    return price if price == rounded or rounded <= 0 else rounded


def price_since(price: Decimal, written_at: datetime, changes: Iterable[ShareChange]) -> Decimal:
    """A price written at ``written_at`` on today's shares, given its security's ``changes``."""
    for change in changes:
        if written_at < change.recorded_at:
            price = change.price(price)
    return price


def shares_since(
    quantity: Decimal, written_at: datetime, changes: Iterable[ShareChange]
) -> Decimal:
    """A quantity written at ``written_at`` on today's shares, given its security's ``changes``."""
    for change in changes:
        if written_at < change.recorded_at:
            quantity = change.shares(quantity)
    return quantity


def fill_since(fill: Fill, changes: Iterable[ShareChange]) -> Fill:
    """``fill`` on today's shares, given its security's ``changes``: it moved the same money."""
    for change in changes:
        if fill.executed_at < change.effective_at:
            quantity = change.shares(fill.quantity)
            price = fill.quantity * fill.price / quantity
            fill = fill.model_copy(update={"quantity": quantity, "price": price})
    return fill


def written_before(at: datetime, changes: Iterable[ShareChange]) -> ShareChange | None:
    """The first of a security's ``changes`` recorded after ``at``: what was written then is of
    the old shares."""
    return next((change for change in changes if at < change.recorded_at), None)


def whole(quantity: Decimal) -> Decimal:
    """The whole shares in ``quantity``, a rounded third of a share aside."""
    return quantity.quantize(SHARE_PLACES).to_integral_value(rounding=ROUND_FLOOR)
