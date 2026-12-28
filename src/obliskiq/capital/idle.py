"""What money that waits could earn (MASTER_PLAN §5.15, DECISIONS D240).

The yardstick is the base currency's overnight rate less the yearly charge of the cheapest fund
that pays it: the return with no fall to speak of that any waiting money can have. Investing
money that will be needed again pays a purchase and a sale, so it is worth it only when what it
earns meanwhile (:meth:`WaitingYield.earns`) is more than both cost.

A rate missing or older than ``capital.idle.max_rate_age_days`` answers with why instead of a
number; whoever asks then leaves the money where it is.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final

from ..config.schema import ObliskConfig
from ..config.schema_universe import UniverseInstrument
from ..store import repos
from ..store.db import Store

DAYS_A_YEAR: Final = Decimal(365)
#: The rates are stored in percent (the schema checks the series' unit).
PERCENT: Final = Decimal(100)


@dataclass(frozen=True, slots=True)
class WaitingYield:
    """What waiting money in the base currency earns a year in ``fund``: the ``overnight`` rate
    of ``as_of`` less the fund's ``charge``, all fractions."""

    fund: str
    conid: int
    overnight: Decimal
    charge: Decimal
    as_of: date

    @property
    def rate(self) -> Decimal:
        return self.overnight - self.charge

    def earns(self, amount: Decimal, days: int) -> Decimal:
        """What ``amount`` earns in ``days``, before what buying and selling the fund costs."""
        return amount * self.rate * days / DAYS_A_YEAR

    def pays(self, amount: Decimal, days: int, *, round_trip: Decimal) -> bool:
        """Whether ``amount`` earns in ``days`` more than a purchase and a sale cost."""
        return self.earns(amount, days) > round_trip


def _cash_fund(settings: ObliskConfig) -> tuple[UniverseInstrument, Decimal] | None:
    """The cheapest fund of the core's cash role in the base currency, the largest of those that
    charge the same, and its yearly charge."""
    found = [
        (declared, declared.attributes.fee)
        for declared in settings.universe.instruments
        if declared.tradable
        and declared.conid is not None
        and declared.currency == settings.account.base_currency
        and settings.core.cash_role in declared.exposures.core_roles
        and declared.attributes.fee is not None
    ]
    return min(
        found,
        key=lambda pair: (pair[1], -(pair[0].attributes.fund_size_usd or 0), pair[0].symbol),
        default=None,
    )


def waiting_yield(store: Store, settings: ObliskConfig, *, as_of: date) -> WaitingYield | str:
    """What waiting money earns as public on ``as_of``; why, when it cannot be said."""
    base = settings.account.base_currency
    fund = _cash_fund(settings)
    if fund is None:
        return f"no fund of the cash role in {base} states its charge"
    series_id = settings.numerics.implied_vol.solve.risk_free_series.get(base)
    if series_id is None:
        return f"no overnight rate is declared for {base}"
    observations = repos.macro_series(store, series_id, as_of=as_of).observations
    if not observations:
        return f"the store holds no {series_id} as of {as_of.isoformat()}"
    last = observations[-1]
    oldest = settings.capital.idle.max_rate_age_days
    age = (as_of - last.reference_date).days
    if age > oldest:
        return f"the last {series_id} is {age} days old, {oldest} at most"
    declared, charge = fund
    assert declared.conid is not None  # _cash_fund keeps pinned funds only
    overnight = Decimal(repr(last.value)) / PERCENT
    return WaitingYield(declared.symbol, declared.conid, overnight, charge, last.reference_date)
