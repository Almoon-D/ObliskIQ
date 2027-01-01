"""What each line of a company costs to buy and sell (MASTER_PLAN §5.5; DECISIONS D242).

One company can be bought as a receipt in New York and as a share at home: in two currencies, with
different commissions, duties and board lots, and the receipt at a premium over the share. A line's
cost is a round trip of a position in it by the configured cost model (``engines/thesis/
friction.py``: commission, spread, slippage, transaction tax and the two conversions), in whole
board lots, and the part of its premium that is expected to go (``engines/fx/premium.py``), as a
share of the position. The stock screen ranks a company by its cheapest line, and ``obliskiq
universe lines`` shows them all.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_FLOOR, Decimal
from typing import Final

from ..config.schema import ObliskConfig
from ..domain.enums import AssetClass
from ..engines.fx.outlook import WHOLE, Kept
from ..engines.fx.premium import Premiums
from ..engines.fx.rates import BaseRates
from ..engines.thesis.friction import Listing, RoundTrip, RoundTripPricer
from ..quant.costs import CostBook
from ..store.db import Store

ONE: Final = Decimal(1)


@dataclass(frozen=True, slots=True)
class StockLine:
    """One listing of a company, as it is priced: its board lot, and its close and the average it
    trades a day in its own currency, alone and with the company's other lines."""

    symbol: str
    venue: str
    currency: str
    country: str | None
    lot: int
    close: Decimal
    daily_value: Decimal | None
    company_daily_value: Decimal | None = None
    #: A line in New York, whose premium over the home share is counted.
    receipt: bool = False


@dataclass(frozen=True, slots=True)
class LineCost:
    """A position in one line: the units it buys, its round trip and what the line keeps of its
    price once its premium goes as expected."""

    units: Decimal
    trip: RoundTrip | None
    kept: Kept

    @property
    def share(self) -> Decimal | None:
        """Both costs over the position; ``None`` where one has no price."""
        trip = None if self.trip is None else self.trip.share
        return None if trip is None or self.kept.share is None else trip + ONE - self.kept.share

    @property
    def missing(self) -> str:
        """Why it has no price; empty when it has one."""
        if self.units <= 0:
            return "the position buys less than one board lot"
        if self.trip is None or self.trip.share is None:
            return "no exchange rate is held" if self.trip is None else self.trip.missing
        return self.kept.words if self.kept.share is None else ""


def whole_lots(position: Decimal, price: Decimal, lot: int) -> Decimal:
    """The units ``position`` buys at ``price``, in whole lots of ``lot``."""
    return (position / price / lot).to_integral_value(ROUND_FLOOR) * lot


class LinePricer:
    """Prices a company's lines on one day."""

    def __init__(
        self, store: Store, settings: ObliskConfig, *, as_of: date, costs: CostBook | None = None
    ) -> None:
        self._as_of = as_of
        self.rates = BaseRates(store, settings, as_of=as_of)
        self.premiums = Premiums(store, settings, as_of=as_of, rates=self.rates)
        self._pricer = RoundTripPricer(settings, costs)

    def exchange(self, source: str, target: str) -> Decimal | None:
        """What one unit of ``source`` is worth in ``target`` on the day; ``None`` when a rate is
        not held."""
        if source == target:
            return ONE
        paid, got = self.rates.to_base(source), self.rates.to_base(target)
        return None if paid is None or got is None else paid / got

    def cost(self, line: StockLine, position: Decimal) -> LineCost:
        """A ``position`` in the line's currency, bought and sold."""
        units = whole_lots(position, line.close, line.lot)
        kept = self.premiums.kept(line.symbol) if line.receipt else WHOLE
        if units <= 0:
            return LineCost(units, None, kept)
        listing = Listing(
            venue=line.venue,
            asset_class=AssetClass.STOCK,
            currency=line.currency,
            price=line.close,
            country=line.country,
            daily_value=line.daily_value,
            lot=Decimal(line.lot),
            company_daily_value=line.company_daily_value,
        )
        trip = self._pricer.price(listing, units, on=self._as_of, rate_to_base=self.rates.to_base)
        return LineCost(units, trip, kept)
