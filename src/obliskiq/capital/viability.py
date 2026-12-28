"""What an account of a given size could buy for an idea, and what the trade would cost it
(MASTER_PLAN §5.5, §5.15, §5.19; DECISIONS D216).

:func:`viability` answers for a capital, a mode and an allocation: per conviction, the idea's size,
the whole shares it buys at a price, what their round trip costs, and what the thesis book's own
gate says of it. Nothing here is a second set of rules: the capital is split by
``capital/allocation.py``, sized by ``engines/thesis/book.py``, judged by
``engines/thesis/gate.py`` and priced by ``engines/thesis/friction.py``.

Three readers share it, so they cannot disagree: ``obliskiq capital viability``, the entry
criterion of live-small (``scoreboard/promotion.py``) and the note a shadow or paper idea keeps of
what real money would have done (``decision/rebalance_thesis.py``).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final

from ..config.schema import ObliskConfig
from ..config.schema_runtime import ViabilityExample
from ..domain.enums import AssetClass
from ..domain.orders import ExecutionMode
from ..domain.thesis import Conviction
from ..engines.thesis.book import position_size, whole_units
from ..engines.thesis.friction import (
    UNQUOTED,
    Listing,
    Rates,
    RoundTrip,
    RoundTripPricer,
    Spread,
)
from ..engines.thesis.gate import Finding, Reason, ThesisGate
from .allocation import LIVE_MODES, LiveShares, allocation_in

ZERO = Decimal(0)
ONE = Decimal(1)
#: The largest account :func:`smallest_capital` tries, in the base currency: past it a listing
#: is too dear at any size, because its costs grow with the position.
LARGEST_TRIED: Final = 2**30


@dataclass(frozen=True, slots=True)
class IdeaSize:
    """One idea in one listing at one size of account. ``refusal`` is the gate's word when each
    leg converts its money (``None``: it would open), ``refusal_held`` when the currency is
    already held; ``trip`` is ``None`` when the size buys no whole share."""

    conviction: Conviction
    size: Decimal
    quantity: Decimal
    trip: RoundTrip | None
    refusal: Finding | None
    refusal_held: Finding | None


class Viability:
    """Sizes, judges and prices an idea as the thesis book would, on a day's rates."""

    def __init__(self, settings: ObliskConfig, *, rate_to_base: Rates, on: date) -> None:
        self._settings = settings
        self._gate = ThesisGate(settings.thesis)
        self._pricer = RoundTripPricer(settings)
        self._base = settings.account.base_currency
        self._minimum = settings.trading.min_trade.absolute_base or ZERO
        self._rate_to_base = rate_to_base
        self._on = on

    def rate(self, currency: str) -> Decimal | None:
        return ONE if currency == self._base else self._rate_to_base(currency)

    def idea(
        self,
        capital: Decimal,
        conviction: Conviction,
        listing: Listing,
        *,
        real_money: bool,
        name: str,
        entry_size: Decimal = ONE,
    ) -> IdeaSize:
        """An idea of ``conviction`` in ``listing`` for a book of ``capital``, entered at
        ``entry_size`` of its size (below one while the loss brake is on)."""
        size = entry_size * position_size(max(ZERO, capital), conviction, self._settings.thesis)
        rate = self.rate(listing.currency)
        if size <= ZERO:
            none = Finding(Reason.NO_CAPITAL, "the book has no capital in this mode")
            return IdeaSize(conviction, size, ZERO, None, none, none)
        if rate is None:
            blind = Finding(Reason.NO_QUOTE, f"{listing.currency} has no rate to the base")
            return IdeaSize(conviction, size, ZERO, None, blind, blind)

        def trip(quantity: Decimal, *, converts: bool = True) -> RoundTrip:
            return self._pricer.price(
                listing,
                quantity,
                on=self._on,
                rate_to_base=self._rate_to_base,
                converts=converts,
            )

        def refusal(*, converts: bool) -> Finding | None:
            judged = self._gate.worth(
                name,
                size,
                price=listing.price,
                rate=rate,
                minimum=self._minimum,
                real_money=real_money,
                trip=lambda quantity: trip(quantity, converts=converts),
                lot=listing.lot,
            )
            return judged.findings[0] if judged.findings else None

        quantity = whole_units(size, listing.price * rate, listing.lot)
        return IdeaSize(
            conviction,
            size,
            quantity,
            trip(quantity) if quantity >= ONE else None,
            refusal(converts=True),
            refusal(converts=False),
        )

    def ideas(
        self,
        investable: Decimal,
        mode: ExecutionMode,
        shares: LiveShares,
        listing: Listing,
        *,
        name: str,
    ) -> tuple[IdeaSize, ...]:
        """An idea of each conviction in ``listing``, for an account of ``investable`` in
        ``mode`` whose live allocation is ``shares``."""
        book = allocation_in(self._settings, investable, mode, shares).thesis_book
        return tuple(
            self.idea(book, conviction, listing, real_money=mode in LIVE_MODES, name=name)
            for conviction in Conviction
        )

    def smallest_capital(
        self, shares: LiveShares, listing: Listing, *, held: bool = False
    ) -> int | None:
        """The smallest live account, in whole units of the base currency, at which a normal idea
        in ``listing`` opens; ``None`` when none does. ``held``: the currency is already held, so
        no leg converts."""

        def opens(investable: int) -> bool:
            book = allocation_in(
                self._settings, Decimal(investable), ExecutionMode.LIVE, shares
            ).thesis_book
            found = self.idea(book, Conviction.NORMAL, listing, real_money=True, name="")
            return (found.refusal_held if held else found.refusal) is None

        high = 1
        while not opens(high):
            high *= 2
            if high > LARGEST_TRIED:
                return None
        low = high // 2
        while high - low > 1:
            middle = (low + high) // 2
            low, high = (low, middle) if opens(middle) else (middle, high)
        return high


@dataclass(frozen=True, slots=True)
class FirstIdea:
    """Whether the capital named for the live account opens one normal idea; ``opens`` is
    ``None`` when that could not be measured."""

    opens: bool | None
    detail: str


def analyst_settings(settings: ObliskConfig) -> ObliskConfig:
    """``settings`` with the round trip a normal idea may cost before the analyst's ideas enter
    real money (``thesis.analyst_max_round_trip_cost``) in place of a single trade's limit."""
    ceiling = settings.thesis.analyst_max_round_trip_cost
    thesis = settings.thesis.model_copy(update={"max_round_trip_cost": ceiling})
    return settings.model_copy(update={"thesis": thesis})


def named_capital(settings: ObliskConfig) -> Decimal | None:
    """The capital the owner names for the live account (``capital.cap_base``)."""
    return settings.capital.cap_base if settings.capital.mode == "cap" else None


def first_idea(
    settings: ObliskConfig, shares: LiveShares, viability: Viability, *, named: Decimal | None
) -> FirstIdea:
    """The entry criterion of live-small (MASTER_PLAN §5.19): a live account of ``named`` opens a
    normal idea in at least one of the configured examples, its money converted each way."""
    if named is None:
        return FirstIdea(None, "no capital is named for the live account (capital.mode is not cap)")
    base = settings.account.base_currency
    examples = settings.capital.viability.examples
    found = {
        example.name: viability.ideas(
            named, ExecutionMode.LIVE_SMALL, shares, example_listing(example), name=example.name
        )[0]
        for example in examples
    }
    normal = next(iter(found.values())).size
    for name, idea in found.items():
        cost = None if idea.trip is None else idea.trip.share
        if idea.refusal is None and cost is not None:
            return FirstIdea(
                True,
                f"{named} {base} opens a normal idea of {idea.size:.2f} in {name}, its round trip "
                f"at {cost:.2%} of the position",
            )
    unmeasured = {Reason.NO_QUOTE, Reason.COST_UNPRICED}
    refusals = [idea.refusal for idea in found.values() if idea.refusal is not None]
    if all(refusal.code in unmeasured for refusal in refusals):
        return FirstIdea(None, f"no example has a price: {refusals[0].reason}")
    least = {
        held: min(
            (
                size
                for example in examples
                if (size := viability.smallest_capital(shares, example_listing(example), held=held))
                is not None
            ),
            default=None,
        )
        for held in (False, True)
    }
    words = (
        "no size of account does"
        if least[False] is None
        else f"the smallest account that does holds {least[False]} {base}"
        + ("" if least[True] is None else f" ({least[True]} with its currency already held)")
    )
    return FirstIdea(
        False,
        f"{named} {base} makes a normal idea {normal:.2f}, which opens in none of the examples of "
        f"`obliskiq capital viability`; {words}",
    )


def example_listing(example: ViabilityExample) -> Listing:
    """A configured example (``capital.viability.examples``) as the cost model asks for it."""
    return Listing(
        venue=example.venue,
        asset_class=AssetClass.STOCK,
        currency=example.currency,
        price=example.price,
        country=example.country,
        market_cap_usd=example.market_cap_usd,
        spread=UNQUOTED if example.spread is None else Spread(example.spread, "an example"),
    )
