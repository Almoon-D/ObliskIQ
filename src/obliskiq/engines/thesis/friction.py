"""What an idea's round trip costs, as a share of its position (MASTER_PLAN §5.5; DECISIONS D216).

One pure reading of the cost model (:class:`~obliskiq.quant.costs.CostBook`, the schedules shadow
and paper are charged with) for a listing and a number of whole shares: the commission, the spread
and slippage and the transaction tax of the buy and of the sale, and the conversion of the money
in and back out. The conversion is always priced and always kept apart: a leg pays one unless the
account already holds the currency, and both figures are worth reading.

**The spread** is the quote's own where the caller read one it trusts (:class:`Spread`; DECISIONS
D224), on the buy and on the sale. Without one the friction tier stands: the issuer's market
capitalisation's where something states it, else the traded value's
(``costs.friction.equity.liquid_daily_value_usd``); a share nobody measured is illiquid.

A part without a price leaves the round trip without one: :attr:`RoundTrip.share` is ``None`` and
:attr:`RoundTrip.missing` says why.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from ...config.schema import ObliskConfig
from ...domain.enums import AssetClass
from ...quant.costs import LEGS_IN_A_ROUND_TRIP, CostBook, LegCost, OrderTerms

ZERO = Decimal(0)
ONE = Decimal(1)
#: The currency the cost model's liquidity thresholds are stated in.
USD = "USD"

type Rates = Callable[[str], Decimal | None]


@dataclass(frozen=True, slots=True)
class Spread:
    """The bid-ask spread a round trip is priced with. ``width`` is the whole of it over the mid,
    from a quote that can be trusted; ``None`` when there is none, and the friction tier's
    assumption stands. ``basis`` says which quote, or why none."""

    width: Decimal | None
    basis: str

    @property
    def half(self) -> Decimal | None:
        """What one leg pays to cross from the mid."""
        return None if self.width is None else self.width / 2

    @property
    def words(self) -> str:
        if self.width is None:
            return f"its spread is assumed: {self.basis}"
        return f"its spread is {self.width:.2%}: {self.basis}"


#: The spread of a listing nobody read a quote for.
UNQUOTED = Spread(None, "no quote was read for it")


@dataclass(frozen=True, slots=True)
class Listing:
    """What is traded, as the cost model asks for it: the listing venue's MIC, the price of one
    share and the average daily traded value in its currency, the issuer's country (its
    transaction tax), its market capitalisation, a fund's size (``None``: nothing states it),
    its spread and the lot its units trade in. ``company_daily_value`` is what every line of a
    company listed twice trades a day, in this line's currency: a company's size shows in all of
    them together."""

    venue: str
    asset_class: AssetClass
    currency: str
    price: Decimal
    country: str | None = None
    market_cap_usd: Decimal | None = None
    daily_value: Decimal | None = None
    spread: Spread = UNQUOTED
    lot: Decimal = ONE
    company_daily_value: Decimal | None = None


@dataclass(frozen=True, slots=True)
class RoundTrip:
    """A buy and its sale at one price, in the base currency. A part is ``None`` when it has no
    price; ``conversion`` is the two conversions', and ``converts`` says whether the position
    pays them (``False``: the account already holds the currency)."""

    value: Decimal | None
    commission: Decimal | None
    friction: Decimal | None
    tax: Decimal | None
    conversion: Decimal | None
    converts: bool
    gaps: tuple[str, ...]
    conversion_gap: str | None
    #: What the figures rest on without a live reading (the cost model's labels).
    unverified: tuple[str, ...]
    #: The spread the friction was priced with.
    spread: Spread = UNQUOTED

    def share_when(self, *, converts: bool) -> Decimal | None:
        """The cost over the position's value (0.02 is 2 %), with the conversions or without."""
        parts = [self.commission, self.friction, self.tax]
        if converts:
            parts.append(self.conversion)
        priced = [part for part in parts if part is not None]
        if self.gaps or len(priced) < len(parts) or self.value is None or self.value <= ZERO:
            return None
        return sum(priced, ZERO) / self.value

    @property
    def share(self) -> Decimal | None:
        return self.share_when(converts=self.converts)

    @property
    def missing(self) -> str:
        """Why the round trip has no price; empty when it has one."""
        found = [*self.gaps]
        if self.converts and self.conversion_gap is not None:
            found.append(self.conversion_gap)
        return "; ".join(found)


def _leg_gaps(leg: LegCost) -> list[str]:
    words = {leg.commission.gap: leg.commission.detail, leg.tax.gap: leg.tax.detail}
    return [words.get(gap, f"unpriced: {gap.value}") for gap in leg.gaps]


class RoundTripPricer:
    """Prices a listing's round trip with the configured cost model."""

    def __init__(self, settings: ObliskConfig, costs: CostBook | None = None) -> None:
        self._costs = costs or CostBook.from_config(settings)
        self._base = settings.account.base_currency
        #: The currencies a price needs a rate for, beside the listing's own: the liquidity
        #: threshold's and the one a conversion's commission is charged in.
        self.rates_needed = self._costs.conversion_currencies | {USD}

    def price(
        self,
        listing: Listing,
        quantity: Decimal,
        *,
        on: date,
        rate_to_base: Rates,
        converts: bool = True,
    ) -> RoundTrip:
        """The round trip of ``quantity`` whole shares of ``listing``; ``rate_to_base`` gives what
        one unit of a currency is worth in the base (``None``: not known)."""
        rate = self._rate(listing.currency, rate_to_base)
        if rate is None:
            why = f"no rate converts {listing.currency} into {self._base}"
            return RoundTrip(
                None, None, None, None, None, converts, (why,), None, (), listing.spread
            )
        value = quantity * listing.price
        traded = listing.company_daily_value or listing.daily_value
        legs = [
            self._costs.leg_cost(
                OrderTerms(
                    venue=listing.venue,
                    asset_class=listing.asset_class,
                    currency=listing.currency,
                    quantity=quantity,
                    price=listing.price,
                ),
                side=side,
                on=on,
                issuer_country=listing.country if listing.asset_class is AssetClass.STOCK else None,
                market_cap_usd=listing.market_cap_usd,
                daily_value_usd=self._in_usd(traded, rate, rate_to_base),
                average_daily_value=listing.daily_value,
                half_spread=listing.spread.half,
            )
            for side in ("buy", "sell")
        ]

        def both(parts: list[Decimal | None]) -> Decimal | None:
            priced = [part for part in parts if part is not None]
            return sum(priced, ZERO) * rate if len(priced) == len(parts) else None

        conversion, conversion_gap = self._conversion(listing.currency, value * rate, rate_to_base)
        return RoundTrip(
            value=value * rate,
            commission=both([leg.commission.amount for leg in legs]),
            friction=both([part for leg in legs for part in (leg.spread_cost, leg.slippage_cost)]),
            tax=both([leg.tax.amount for leg in legs]),
            conversion=conversion,
            converts=converts and listing.currency != self._base,
            gaps=tuple(dict.fromkeys(gap for leg in legs for gap in _leg_gaps(leg))),
            conversion_gap=conversion_gap,
            unverified=tuple(dict.fromkeys(label for leg in legs for label in leg.unverified)),
            spread=listing.spread,
        )

    def _rate(self, currency: str, rate_to_base: Rates) -> Decimal | None:
        return ONE if currency == self._base else rate_to_base(currency)

    def _in_usd(
        self, daily_value: Decimal | None, rate: Decimal, rate_to_base: Rates
    ) -> Decimal | None:
        dollars = self._rate(USD, rate_to_base)
        if daily_value is None or dollars is None:
            return None
        return daily_value * rate / dollars

    def _conversion(
        self, currency: str, value_base: Decimal, rate_to_base: Rates
    ) -> tuple[Decimal | None, str | None]:
        if currency == self._base:
            return ZERO, None
        leg = self._costs.conversion_cost(value_base, base=self._base, rate_to_base=rate_to_base)
        if leg.amount_base is None:
            return None, leg.detail
        return leg.amount_base * LEGS_IN_A_ROUND_TRIP, None
