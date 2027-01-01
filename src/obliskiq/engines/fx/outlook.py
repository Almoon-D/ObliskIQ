"""What each currency is expected to lose against the base, and what a yield in it leaves there.

A high yield is mostly the price of a falling currency: Turkish bills at 36 % a year beside
inflation of 30 %. Before money is converted into a currency, its loss is forecast from what is
public on the day:

* the **inflation gap**: local prices rising faster than the base's (relative purchasing power);
* the **interest-rate gap**: the policy rate above the base's, which is what the market pays to
  hold the currency and what a hedge would cost (covered interest parity).

Each gap is in log points a year. The forecast is their mean, or the one that can be read
(DECISIONS D239). A gap below ``fx_inflation.outlook.min_gap`` is shown and not **counted**: under
it the forecast has erred as much as "the rate stays where it is"
(``research/explore/currency_outlook``). An expected gain is shown and never counted. The forecast
is an average: single years in high-inflation currencies have lost more than half.

:meth:`CurrencyOutlook.kept` is what the thesis gate reads: the share of its value in the base a
currency is expected to keep until a day, at most one, ``None`` when neither gap can be read.
:meth:`CurrencyOutlook.in_base` turns a local yield into its three alternatives: the expected
yield in the base left open, the yield hedged (a yardstick: the mandate prohibits FX forwards,
and a hedged share class needs its own pre-registered test, D122), and the base's own rate.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Final

from ...config.schema import ObliskConfig
from ...data.macro.catalog import MacroCatalog
from ...grid.frames import MacroReader, as_decimal, cpi_yoy, currency_spec, known_at
from ...store.db import Store

ONE: Final = Decimal(1)


@dataclass(frozen=True, slots=True)
class YearlyRate:
    """A currency's inflation or policy rate, as a decimal a year, or why it cannot be read."""

    value: float | None
    reason: str


@dataclass(frozen=True, slots=True)
class CurrencyRates:
    """What was public about one currency on the day."""

    currency: str
    inflation: YearlyRate
    policy: YearlyRate


@dataclass(frozen=True, slots=True)
class Kept:
    """The share of its value in the base a currency is expected to keep until a day, at most
    one (``None``: nothing says), and why; or of its price a line in New York is
    (``premium.py``)."""

    share: Decimal | None
    words: str


#: What nothing is expected to lose.
WHOLE: Final = Kept(ONE, "")


class Stance(StrEnum):
    """Which way of earning a currency's yield is expected to pay most in the base."""

    OPEN = "left open"
    HEDGED = "hedged"
    BASE = "not at all: the base pays as much"


@dataclass(frozen=True, slots=True)
class BaseYields:
    """A yield in a currency as yields in the base: expected and left open, hedged (``None``
    without both policy rates), and the base's own policy rate (``None``: not read)."""

    unhedged: float | None
    hedged: float | None
    base: float | None

    def best(self, tolerance: float) -> Stance | None:
        """The one that pays most; the base unless one beats it by more than ``tolerance``.
        ``None`` when the open yield or the base's cannot be read: there is nothing to weigh."""
        if self.unhedged is None or self.base is None:
            return None
        hedged = -math.inf if self.hedged is None else self.hedged
        if max(self.unhedged, hedged) - self.base <= tolerance:
            return Stance.BASE
        return Stance.OPEN if self.unhedged >= hedged else Stance.HEDGED


def _log_gap(local: YearlyRate, base: YearlyRate) -> float | None:
    if local.value is None or base.value is None:
        return None
    return math.log1p(local.value) - math.log1p(base.value)


@dataclass(frozen=True, slots=True)
class CurrencyOutlook:
    """One currency's forecast against the base on one day."""

    base: CurrencyRates
    local: CurrencyRates
    min_gap: float
    days_per_year: float

    @property
    def is_base(self) -> bool:
        return self.local.currency == self.base.currency

    @property
    def inflation_gap(self) -> float | None:
        return _log_gap(self.local.inflation, self.base.inflation)

    @property
    def rate_gap(self) -> float | None:
        return _log_gap(self.local.policy, self.base.policy)

    @property
    def gap(self) -> float | None:
        """The forecast, in log points a year: positive is a loss against the base."""
        if self.is_base:
            return 0.0
        found = [gap for gap in (self.inflation_gap, self.rate_gap) if gap is not None]
        return sum(found) / len(found) if found else None

    @property
    def yearly_loss(self) -> float | None:
        """The share of its value in the base expected to go in a year (negative: a gain)."""
        return None if self.gap is None else -math.expm1(-self.gap)

    @property
    def counted(self) -> bool:
        """Whether the forecast is large enough to be held against an idea."""
        return self.gap is not None and self.gap >= self.min_gap

    def kept(self, days: int) -> Kept:
        """What the currency keeps over ``days`` calendar days, as the gate counts it."""
        gap = self.gap
        if gap is None:
            return Kept(None, self.words())
        if not self.counted:
            return Kept(ONE, self.words())
        share = math.exp(-gap * max(days, 0) / self.days_per_year)
        return Kept(Decimal(repr(share)), self.words())

    def in_base(self, local_yield: float) -> BaseYields:
        """What ``local_yield`` a year leaves in the base, by the whole forecast."""
        gap, rate_gap = self.gap, 0.0 if self.is_base else self.rate_gap
        grown = 1.0 + local_yield
        return BaseYields(
            unhedged=None if gap is None else grown * math.exp(-gap) - 1.0,
            hedged=None if rate_gap is None else grown * math.exp(-rate_gap) - 1.0,
            base=self.base.policy.value,
        )

    def words(self) -> str:
        """The forecast and the readings behind it, or what is missing."""
        name, base = self.local.currency, self.base.currency
        loss = self.yearly_loss
        if self.is_base:
            return f"{name} is the base currency"
        pairs = (
            ("inflation", self.local.inflation, self.base.inflation),
            ("policy rate", self.local.policy, self.base.policy),
        )
        if loss is None:
            missing = "; ".join(
                dict.fromkeys(
                    rate.reason for _, *rates in pairs for rate in rates if rate.value is None
                )
            )
            return f"nothing says what {name} may lose against {base}: {missing}"
        read = ", ".join(
            f"{what} {local.value:.1%} against {of_base.value:.1%}"
            for what, local, of_base in pairs
            if local.value is not None and of_base.value is not None
        )
        move = "lose" if loss >= 0 else "gain"
        note = "" if self.counted else ", which is not counted"
        return f"{name} is expected to {move} {abs(loss):.1%} a year against {base} ({read}){note}"


class CurrencyOutlooks:
    """Forecasts currencies against the base on one day, each read once."""

    def __init__(self, store: Store, settings: ObliskConfig, *, as_of: date) -> None:
        self._universe = settings.universe
        self._config = settings.fx_inflation.outlook
        self._days_per_year = settings.numerics.bsm.day_count_basis
        self._as_of = as_of
        self._reader = MacroReader(store, MacroCatalog.from_settings(settings), as_of)
        self._base = self._rates(settings.account.base_currency)
        self._cache: dict[str, CurrencyOutlook] = {}

    def known(self) -> list[str]:
        """Every currency with declared series but the base, by code."""
        regions = {r.currency for r in self._universe.macro_board.regions.values()}
        named = {currency for currency in regions if currency is not None}
        return sorted((named | set(self._config.currencies)) - {self._base.currency})

    def outlook(self, currency: str) -> CurrencyOutlook:
        if currency not in self._cache:
            local = self._base if currency == self._base.currency else self._rates(currency)
            self._cache[currency] = CurrencyOutlook(
                self._base, local, self._config.min_gap, self._days_per_year
            )
        return self._cache[currency]

    # ── the readings ──

    def _rates(self, currency: str) -> CurrencyRates:
        spec = currency_spec(self._universe, currency)
        if spec is not None:
            inflation = cpi_yoy(self._reader, spec, days_per_year=self._days_per_year)
            return CurrencyRates(
                currency,
                self._checked(
                    spec.cpi, inflation.value, inflation.problem or f"{currency} has no CPI"
                ),
                self._yearly(spec.policy, spec.policy_gap or f"{currency} has no policy rate"),
            )
        named = self._config.currencies.get(currency)
        if named is None:
            nothing = YearlyRate(None, f"no inflation or policy rate is declared for {currency}")
            return CurrencyRates(currency, nothing, nothing)
        return CurrencyRates(
            currency,
            self._yearly(named.inflation, f"no inflation is declared for {currency}"),
            self._yearly(named.policy, f"no policy rate is declared for {currency}"),
        )

    def _yearly(self, series_id: str | None, undeclared: str) -> YearlyRate:
        """A percent series' newest reading."""
        if series_id is None:
            return YearlyRate(None, undeclared)
        series = self._reader.series(series_id)
        latest = None if series is None else known_at(series, self._as_of)
        if latest is None:
            return YearlyRate(None, self._reader.absence(series_id))
        value = as_decimal(latest, self._reader.units(series_id) or "")
        return self._checked(series_id, value, "")

    def _checked(self, series_id: str | None, value: float | None, problem: str) -> YearlyRate:
        """``value`` when its reading is recent and a rate a year; otherwise why not."""
        if series_id is None or value is None:
            return YearlyRate(None, problem)
        series = self._reader.series(series_id)
        latest = None if series is None else known_at(series, self._as_of)
        if latest is None:
            return YearlyRate(None, self._reader.absence(series_id))
        age = (self._as_of - latest.reference_date).days
        if age > self._config.max_reading_age_days:
            return YearlyRate(
                None,
                f"{series_id}'s newest reading, of {latest.reference_date}, is more than "
                f"{self._config.max_reading_age_days} days old",
            )
        if not math.isfinite(value) or value <= -1.0:
            return YearlyRate(None, f"{series_id} reads {value}, which is no rate a year")
        return YearlyRate(value, f"{series_id}, {latest.reference_date}")


def ranked(outlooks: Sequence[CurrencyOutlook]) -> list[CurrencyOutlook]:
    """The largest expected loss first; the currencies nothing forecasts last."""
    return sorted(outlooks, key=lambda o: (o.gap is None, -(o.gap or 0.0), o.local.currency))
