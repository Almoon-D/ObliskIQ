"""The world on the analyst's sheet: credit, raw materials, currencies, countries, how markets move
together, what options price and the dates ahead (MASTER_PLAN §5.5, §5.7; DECISIONS D251).

The nightly matrix measures all of it; a model that reads ``roll_yield_ZC -0.1388`` learns little
from it. Each section here is a line that says what its lines mean, then one short line of words per
raw material, currency, country, market or option underlying, and one that counts what has no
reading:

* **credit**: what US companies pay to borrow and the part of it beyond expected defaults, with
  their place in their own history; credit against its trend, by economy (the BIS);
* **commodity**: each futures root's price move, its curve, its place in twenty years, its stocks
  against the season, and speculators only at an extreme (``engines/commodity``);
* **currency**: for the account's currency and each one a name on the sheet may be in, its move
  against the account's, inflation, the central bank's rate and its last change, and the forecast
  the thesis gate reads (``engines/fx/outlook.py``);
* **country**: each grid market's shares in its own currency, in the account's and after inflation,
  and what its ten-year bonds yield hedged (``engines/fx/decomposition.py``);
* **correlation**: what each market moves with over the longest window, and what has changed lately
  (``grid/correlations.py``);
* **options**: the move an underlying's options price, against the forecast from its own past
  (``grid/option_surface.py``);
* **calendar**: the decisions, releases and reports dated ahead (``data/events/catalysts.py``).

Nothing is measured here: a stored leaf, a stored series and the engines' own readings are put into
words, each bounded by ``as_of``. What has no reading is left out of its line, never filled.
VERIFY-LIVE(the matrix on the analyst's sheet): built on fixtures and on public data, without a
live option chain.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final

from ..config.schema import ObliskConfig
from ..config.schema_universe import BOARD_ASSET_CLASSES, FuturesRootConfig
from ..data.events.catalysts import EARNINGS, catalyst_calendar
from ..data.macro.catalog import MacroCatalog
from ..domain.macro import MacroObservation
from ..domain.measurement import EntityKind, Measurement, MeasurementStatus
from ..engines.fx.decomposition import FOUR_WAY, RANK_LEG, flags, leg_leaf, market_leaves
from ..engines.fx.outlook import CurrencyOutlook, CurrencyOutlooks
from ..engines.fx.rates import BaseRates
from ..quant.stats import annualised_from_period, percentile_of
from ..store import measurements as measurements_repo
from ..store.db import Store
from .correlations import ASSET_EQUITY, ASSET_FX, Leg, leaves_for, pair_id
from .frames import MacroReader, as_decimal, calendar_days, known_at, market_spec
from .instrument_measures import HAR
from .views import (
    correlation_matrix,
    macro_board,
    surface_session,
    surface_view,
    tenor_leaf,
)

#: The sections, in the sheet's order.
CREDIT: Final = "credit"
COMMODITY: Final = "commodity"
CURRENCY: Final = "currency"
COUNTRY: Final = "country"
CORRELATION: Final = "correlation"
OPTIONS: Final = "options"
CALENDAR: Final = "calendar"
WORLD_SECTIONS: Final = (CREDIT, COMMODITY, CURRENCY, COUNTRY, CORRELATION, OPTIONS, CALENDAR)
#: The kind of board cell that reads futures roots: the commodity section tells it in words.
ROOTS: Final = "roots"
#: Days a series' next print may take after one is out, by its cadence: a reading is stale once
#: that and ``grid.freshness_days.macro`` have gone by since its release.
PERIOD_DAYS: Final = {"daily": 1, "weekly": 7, "monthly": 31, "quarterly": 92}
#: Per cent in one: a percentage-point series as the line shows it, and a skew in points.
POINTS: Final = 100
MONTHS_A_QUARTER: Final = 3
#: The shortest list a "most like … least like" has two ends in.
TWO: Final = 2


@dataclass(frozen=True, slots=True)
class Told:
    """One line of the sheet before it is numbered."""

    day: date
    status: str
    text: str


@dataclass(frozen=True, slots=True)
class VolatilityForecast:
    """An instrument's forecast volatility (an annual rate) and the move usual over the horizon."""

    annual: float
    sessions: int
    usual_move: float


def moved(value: float) -> str:
    return f"{value:+.1%}"


def _rate(value: float) -> str:
    """A yearly rate: a central bank's quarter points keep their digits."""
    return f"{value * POINTS:.4g}%"


def volatility_forecasts(
    store: Store, settings: ObliskConfig, *, as_of: date
) -> dict[int, VolatilityForecast]:
    """The newest forecast volatility of each measured instrument, by conid, at the longest horizon
    of ``grid.har_rv``; none when the newest build is older than the grid's window for bars."""
    session = measurements_repo.measured_session(
        store, EntityKind.INSTRUMENT, as_of=as_of, indicator=HAR
    )
    if session is None or (as_of - session).days > settings.grid.freshness_days.daily_bars:
        return {}
    horizon = max(settings.grid.har_rv.horizons_days)
    root = math.sqrt(horizon / settings.collectors.vol.trading_days_per_year)
    return {
        int(row.entity_id): VolatilityForecast(row.value, horizon, row.value * root)
        for row in measurements_repo.session_measurements(
            store,
            EntityKind.INSTRUMENT,
            as_of=session,
            indicator=HAR,
            leaf=f"har_rv_forecast_{horizon}d",
        )
        if row.value is not None and row.status.has_value
    }


def sheet_currencies(settings: ObliskConfig) -> tuple[str, ...]:
    """The account's currency, then every one a name on the sheet may be in: the grid markets', the
    tradable instruments', the exchanges' of the shares abroad and the home ones of the companies
    bought by their line in New York."""
    universe, stocks = settings.universe, settings.sources.stocks
    base = settings.account.base_currency
    found = {market.currency for market in universe.grid.markets.values()}
    found |= {declared.currency for declared in universe.instruments if declared.tradable}
    found |= {
        settings.venues[settings.ibkr_exchanges[code].venue].currencies[0]
        for code in stocks.abroad.exchanges
    }
    found |= {country.currency for country in stocks.receipts.countries.values()}
    return (base, *sorted(found - {base}))


def _status(rows: Sequence[Measurement]) -> str:
    stale = any(row.status is MeasurementStatus.STALE for row in rows)
    return MeasurementStatus.STALE.value if stale else MeasurementStatus.OK.value


class WorldLines:
    """Tells each section on one day, every read bounded by it."""

    def __init__(self, store: Store, settings: ObliskConfig, *, as_of: date) -> None:
        self._store = store
        self._settings = settings
        self._as_of = as_of
        self._config = settings.llm.analyst.fact_sheet
        self._base = settings.account.base_currency
        self._reader = MacroReader(store, MacroCatalog.from_settings(settings), as_of)
        self._basis = settings.numerics.bsm.day_count_basis
        self._horizons = tuple(settings.grid.macro_board.change_horizons_months)

    def sections(self) -> Mapping[str, Callable[[], list[Told]]]:
        return {
            CREDIT: self.credit,
            COMMODITY: self.commodity,
            CURRENCY: self.currency,
            COUNTRY: self.country,
            CORRELATION: self.correlation,
            OPTIONS: self.options,
            CALENDAR: self.calendar,
        }

    def _nothing(self, text: str) -> list[Told]:
        return [Told(self._as_of, MeasurementStatus.NA.value, text)]

    def _said(self, text: str, day: date | None = None) -> Told:
        return Told(day or self._as_of, MeasurementStatus.OK.value, text)

    def _uncounted(self, day: date, names: Sequence[str], what: str) -> list[Told]:
        if not names:
            return []
        text = f"{what}: {', '.join(names)}"
        return [Told(day, MeasurementStatus.NA.value, text)]

    # ── macro series ──

    def _overdue(self, series_id: str, latest: MacroObservation) -> bool:
        """Whether the series' next print should have come: the reading is old."""
        assert latest.release_date is not None  # the reader keeps released observations only
        spec = self._reader.catalog.spec(series_id)
        period = 0 if spec is None else PERIOD_DAYS.get(spec.frequency, 0)
        allowed = self._settings.grid.freshness_days.macro + period
        return (self._as_of - latest.release_date).days > allowed

    def _months_ago(self, months: int) -> date:
        return self._as_of - timedelta(days=calendar_days(months, days_per_year=self._basis))

    def _series_line(
        self, head: str, named: Mapping[str, str], tell: Callable[[str, str], str | None]
    ) -> Told:
        """One line over several series: what each says, dated by the newest release."""
        parts, releases, late = [], [], False
        for label, series_id in named.items():
            latest = self._reader.latest(series_id)
            said = None if latest is None else tell(label, series_id)
            if latest is None or latest.release_date is None or said is None:
                parts.append(f"{label} n/a")
                continue
            parts.append(said)
            releases.append(latest.release_date)
            late = late or self._overdue(series_id, latest)
        if not releases:
            return self._nothing(f"{head}: no reading released by this day")[0]
        status = MeasurementStatus.STALE if late else MeasurementStatus.OK
        return Told(max(releases), status.value, f"{head}: {'; '.join(parts)}")

    def credit(self) -> list[Told]:
        return [
            self._series_line(
                "US companies' borrowing, in percentage points", self._config.credit_spreads,
                self._spread,
            ),
            self._series_line(
                "credit to companies and households against its own trend, in points of GDP (well "
                "above zero, debt has run ahead of the economy)",
                self._config.credit_gaps,
                self._gap,
            ),
        ]  # fmt: skip

    def _spread(self, label: str, series_id: str) -> str | None:
        series = self._reader.series(series_id)
        if series is None or series.latest is None:
            return None
        latest = series.latest
        rank = percentile_of([o.value for o in series.observations], latest.value)
        before = known_at(series, self._months_ago(min(self._horizons)))
        change = (
            ""
            if before is None
            else f", {latest.value - before.value:+.2f} in {min(self._horizons)} months"
        )
        count = len(series.observations)
        place = "" if rank is None else f", percentile {rank:.2f} of its {count} readings"
        return f"{label} {latest.value:.2f} in {latest.reference_date:%Y-%m}{change}{place}"

    def _gap(self, label: str, series_id: str) -> str | None:
        latest = self._reader.latest(series_id)
        if latest is None:
            return None
        quarter = (latest.reference_date.month - 1) // MONTHS_A_QUARTER + 1
        return f"{label} {latest.value:+.1f} ({latest.reference_date.year}-Q{quarter})"

    # ── raw materials ──

    def commodity(self) -> list[Told]:
        session = measurements_repo.measured_session(
            self._store, EntityKind.COMMODITY_ROOT, as_of=self._as_of
        )
        if session is None:
            return self._nothing("no commodity curve is built")
        leaves: dict[str, dict[str, Measurement]] = {}
        for row in measurements_repo.session_measurements(
            self._store, EntityKind.COMMODITY_ROOT, as_of=session
        ):
            if row.status.has_value:
                leaves.setdefault(row.entity_id, {})[row.leaf] = row
        board = macro_board(self._store, self._settings, as_of=self._as_of)
        moves = {
            name: row
            for (_, asset_class), cell in board.cells.items()
            if BOARD_ASSET_CLASSES[asset_class] == ROOTS
            for name, row in cell.leaves.items()
            if row.status.has_value
        }
        lines, silent = [], []
        for root in self._settings.universe.futures_roots:
            if not root.tracked:
                continue
            told = self._root(root, leaves.get(root.root, {}), moves, session)
            if told is None:
                silent.append(root.description)
            else:
                lines.append(told)
        head = self._said(
            "raw materials by their futures, read and never bought: the next contract cheaper "
            "than the nearest (backwardation) marks tight supply, dearer (contango) marks plenty "
            "and is what a fund of futures loses; a seasonal one also follows the calendar",
            session,
        )
        return [head, *lines, *self._uncounted(session, silent, "no reading")]

    def _root(
        self,
        root: FuturesRootConfig,
        leaves: Mapping[str, Measurement],
        moves: Mapping[str, Measurement],
        session: date,
    ) -> Told | None:
        used: list[Measurement] = []
        parts: list[str] = []

        def take(rows: Mapping[str, Measurement], leaf: str) -> float | None:
            row = rows.get(leaf)
            if row is None or row.value is None:
                return None
            used.append(row)
            return row.value

        changes = [
            f"{moved(value)} over {months} months"
            for months in self._horizons
            if (value := take(moves, f"front_return_{months}m_{root.root}")) is not None
        ]
        if changes:
            parts.append(f"price {', '.join(changes)}")
        front, later = take(leaves, "front_price"), take(leaves, "deferred_price")
        roll = take(leaves, "annualised_roll")
        if front and later is not None and roll is not None:
            shape = (
                "level with the nearest"
                if roll == 0
                else f"{abs(later / front - 1):.1%} {'cheaper' if roll > 0 else 'dearer'}"
            )
            pace = "seasonal" if root.seasonal else f"{abs(roll):.0%} a year"
            parts.append(f"the next contract {shape} ({pace})")
        cycle = take(leaves, "cycle_percentile")
        if cycle is not None:
            years = self._settings.sources.macro.commodity_history.window_years
            parts.append(f"price at percentile {cycle:.2f} of {years} years")
        stocks = take(leaves, "inventory_deviation_sd")
        if stocks is not None:
            parts.append(
                f"stocks {abs(stocks):.1f} standard deviations "
                f"{'above' if stocks >= 0 else 'below'} the usual for the week"
            )
        crowd = take(leaves, "positioning_percentile")
        extreme = self._settings.commodities.cot.extreme_percentile
        if crowd is not None and (crowd >= extreme or crowd <= 1 - extreme):
            parts.append(
                f"speculators unusually {'long' if crowd >= extreme else 'short'} (percentile "
                f"{crowd:.2f})"
            )
        if not parts:
            return None
        return Told(session, _status(used), f"{root.description}: {'; '.join(parts)}")

    # ── currencies ──

    def currency(self) -> list[Told]:
        outlooks = CurrencyOutlooks(self._store, self._settings, as_of=self._as_of)
        floor = -math.expm1(-self._settings.fx_inflation.outlook.min_gap)
        years = self._settings.fx_inflation.depreciation_window_years
        earlier = {
            f"over {months} months": BaseRates(
                self._store, self._settings, as_of=self._months_ago(months)
            )
            for months in self._horizons
        }
        long_ago = BaseRates(
            self._store,
            self._settings,
            as_of=self._as_of - timedelta(days=round(years * self._basis)),
        )
        now = BaseRates(self._store, self._settings, as_of=self._as_of)
        lines, silent = [], []
        for currency in sheet_currencies(self._settings):
            late = False
            parts: list[str] = []
            if currency != self._base:
                moves = self._moves(currency, now, earlier, long_ago, years)
                if moves:
                    parts.append(f"against {self._base} {', '.join(moves)}")
                    observed = now.observed_on(currency)
                    late = (
                        observed is None
                        or (self._as_of - observed).days > self._config.price_stale_after_days
                    )
            parts += self._money(currency, outlooks.outlook(currency))
            if not parts:
                silent.append(currency)
                continue
            status = MeasurementStatus.STALE if late else MeasurementStatus.OK
            whose = ", the account's currency" if currency == self._base else ""
            lines.append(Told(self._as_of, status.value, f"{currency}{whose}: {'; '.join(parts)}"))
        head = self._said(
            f"currencies: the account is kept in {self._base}, so what one gains or loses against "
            "it is added to or taken from an idea in it; an expected loss is the mean of the "
            f"inflation gap and the interest-rate gap, and below {floor:.0%} a year it has been no "
            "better a forecast than no change"
        )
        return [head, *lines, *self._uncounted(self._as_of, silent, "no reading")]

    def _moves(
        self,
        currency: str,
        now: BaseRates,
        earlier: Mapping[str, BaseRates],
        long_ago: BaseRates,
        years: int,
    ) -> list[str]:
        """What one unit of ``currency`` has gained or lost against the account's."""
        today = now.to_base(currency)
        if today is None:
            return []
        found = []
        for span, rates in earlier.items():
            before = rates.to_base(currency)
            if before is not None:
                found.append(f"{moved(float(today / before) - 1)} {span}")
        before = long_ago.to_base(currency)
        yearly = (
            None
            if before is None
            else annualised_from_period(float(today / before) - 1, years=float(years))
        )
        if yearly is not None:
            found.append(f"{moved(yearly)} a year over {years} years")
        return found

    def _money(self, currency: str, outlook: CurrencyOutlook) -> list[str]:
        """A currency's weight against its trading partners, its inflation, its central bank and
        what it is expected to lose."""
        parts = []
        weighted = self._config.trade_weighted.get(currency)
        series = None if weighted is None else self._reader.series(weighted)
        months = max(self._horizons)
        before = None if series is None else known_at(series, self._months_ago(months))
        if series is not None and series.latest is not None and before is not None:
            parts.append(
                f"against its trading partners {moved(series.latest.value / before.value - 1)} "
                f"over {months} months to {series.latest.reference_date:%Y-%m}"
            )
        inflation = outlook.local.inflation.value
        if inflation is not None:
            parts.append(f"inflation {inflation:.1%}")
        bank = self._central_bank(currency)
        policy = outlook.local.policy.value
        if bank is not None:
            parts.append(bank)
        elif policy is not None:
            parts.append(f"short-term rate {_rate(policy)}")
        loss = outlook.yearly_loss
        if currency != self._base and loss is not None:
            parts.append(
                f"expected to {'lose' if loss >= 0 else 'gain'} {abs(loss):.1%} a year"
                f"{', which counts against an idea in it' if outlook.counted else ''}"
            )
        return parts

    def _central_bank(self, currency: str) -> str | None:
        """The bank's own rate and its last change, from its daily series."""
        declared = self._settings.fx_inflation.outlook.currencies.get(currency)
        series_id = self._config.central_bank_rates.get(
            currency, None if declared is None else declared.policy
        )
        series = None if series_id is None else self._reader.series(series_id)
        if series_id is None or series is None or series.latest is None:
            return None
        latest = series.latest
        if self._overdue(series_id, latest):
            return None
        units = self._reader.units(series_id) or ""
        rate = f"central bank's rate {_rate(as_decimal(latest, units))}"
        # A rate is read to the source's last day, which may be before a change of this week.
        old = (self._as_of - latest.reference_date).days > self._config.price_stale_after_days
        read = f" (read to {latest.reference_date.isoformat()})" if old else ""
        since = latest
        for observation in reversed(series.observations):
            if observation.value != latest.value:
                before = _rate(as_decimal(observation, units))
                return f"{rate} since {since.reference_date.isoformat()}, {before} before{read}"
            since = observation
        return f"{rate}, unchanged since at least {since.reference_date.isoformat()}{read}"

    # ── countries ──

    def country(self) -> list[Told]:
        session = measurements_repo.measured_session(
            self._store, EntityKind.MARKET, as_of=self._as_of
        )
        if session is None:
            return self._nothing("no country's return is built")
        ranked, silent = [], []
        longest = max(self._horizons)
        for market, leaves in sorted(market_leaves(self._store, as_of=self._as_of).items()):
            told = self._market(market, leaves, session)
            if told is None:
                silent.append(market)
                continue
            row = leaves.get(leg_leaf(RANK_LEG, longest))
            real = None if row is None or not row.status.has_value else row.value
            ranked.append((real is None, -(real or 0.0), market, told))
        head = self._said(
            f"countries, by what their shares returned in {self._base} after its inflation over "
            f"{longest} months, best first; a high return in a falling currency is no gain here",
            session,
        )
        lines = [told for *_, told in sorted(ranked, key=lambda item: item[:3])]
        return [head, *lines, *self._uncounted(session, silent, "no return read")]

    def _market(self, market: str, leaves: Mapping[str, Measurement], session: date) -> Told | None:
        currency = self._settings.universe.grid.markets[market].currency
        at_home = currency == self._base
        used: list[Measurement] = []

        def take(leaf: str) -> float | None:
            row = leaves.get(leaf)
            if row is None or row.value is None or not row.status.has_value:
                return None
            used.append(row)
            return row.value

        local, _, based, real = FOUR_WAY
        words = {local: f"in {currency}", based: f"in {self._base}", real: "after inflation"}
        legs = (local, real) if at_home else (local, based, real)
        parts = []
        for months in sorted(self._horizons, reverse=True):
            found = [
                f"{moved(value)} {words[leg]}"
                for leg in legs
                if (value := take(leg_leaf(leg, months))) is not None
            ]
            if found:
                parts.append(f"{', '.join(found)} over {months} months")
        if not parts:
            return None
        hedged, excess = take("carry_hedged_equivalent"), take("carry_excess_over_base")
        if hedged is not None and excess is not None:
            how = "yield" if at_home else f"hedged to {self._base} yield"
            parts.append(
                f"its ten-year bonds {how} {hedged:.1%}, {abs(excess) * POINTS:.1f} points "
                f"{'above' if excess >= 0 else 'below'} {self._base}'s short-term rate"
            )
        parts += flags(self._settings, dict(leaves))
        return Told(session, _status(used), f"{market} shares: {'; '.join(parts)}")

    # ── what moves together ──

    def correlation(self) -> list[Told]:
        session = measurements_repo.measured_session(
            self._store, EntityKind.CORRELATION_PAIR, as_of=self._as_of
        )
        if session is None:
            return self._nothing("no correlation is built")
        windows = self._settings.grid.correlation_windows_days
        longest, shortest = max(windows), min(windows)
        pairs = {
            (pair.pair, pair.window): pair
            for pair in correlation_matrix(self._store, self._settings, as_of=self._as_of)
        }

        def level(pair: str) -> float | None:
            view = pairs.get((pair, longest))
            row = None if view is None else view.leaves.get(leaves_for(longest)[0])
            return None if row is None else row.value

        far = self._config.correlation_shift_sd

        def shift(pair: str) -> str:
            view = pairs.get((pair, shortest))
            now, norm, _, away = leaves_for(shortest)
            values = {} if view is None else {n: row.value for n, row in view.leaves.items()}
            recent, usual, sd = values.get(now), values.get(norm), values.get(away)
            if recent is None or usual is None or sd is None or abs(sd) < far:
                return ""
            return f" (lately {recent:+.2f} against a usual {usual:+.2f})"

        markets = sorted(self._settings.universe.grid.markets)
        lines, silent = [], []
        for market in markets:
            own = Leg(ASSET_EQUITY, market, market)
            parts = []
            others = {
                other: value
                for other in markets
                if other != market
                and (value := level(_pair(own, Leg(ASSET_EQUITY, other, other)))) is not None
            }
            if len(others) >= TWO:
                most, least = (
                    max(others, key=others.__getitem__),
                    min(others, key=others.__getitem__),
                )
                parts.append(
                    f"most like {most} ({others[most]:+.2f}), least like {least} "
                    f"({others[least]:+.2f})"
                )
            for label, leg in self._anchors(market):
                pair = _pair(own, leg)
                value = None if leg == own else level(pair)
                if value is not None:
                    parts.append(f"{label} {value:+.2f}{shift(pair)}")
            if parts:
                lines.append(self._said(f"{market} shares: {'; '.join(parts)}", session))
            else:
                silent.append(market)
        head = self._said(
            f"how each market's shares moved with others day by day over {longest} sessions (+1 "
            "together, 0 unrelated, -1 opposite): two names in markets that move together are "
            f"one bet; lately is the last {shortest}, shown only where it lies at least {far:g} "
            "standard deviations from its usual; markets in other time zones look less alike than "
            "they are",
            session,
        )
        return [head, *lines, *self._uncounted(session, silent, "no correlation read")]

    def _anchors(self, market: str) -> list[tuple[str, Leg]]:
        """What every market is held against: the configured legs and its own currency."""
        found = []
        for label, name in self._config.correlation_anchors.items():
            asset_class, _, series = name.partition(":")
            found.append((f"with {label}", Leg(asset_class, series, series)))
        spec = market_spec(self._settings.universe, market)
        if spec.fx is not None:
            label = f"with a fall of {spec.currency} against {self._base}"
            found.append((label, Leg(ASSET_FX, spec.fx, market)))
        return found

    # ── options ──

    def options(self) -> list[Told]:
        session = surface_session(self._store, as_of=self._as_of)
        if session is None:
            return self._nothing("no option surface is built")
        forecasts = volatility_forecasts(self._store, self._settings, as_of=self._as_of)
        lines, silent = [], []
        surface = surface_view(self._store, as_of=self._as_of)
        for declared in self._settings.universe.instruments:
            leaves = None if declared.conid is None else surface.get(declared.conid)
            if declared.conid is None or leaves is None:
                continue
            told = self._underlying(leaves, forecasts.get(declared.conid), session)
            if told is None:
                silent.append(declared.symbol)
                continue
            named = "" if declared.description is None else f" ({declared.description})"
            lines.append(Told(session, told.status, f"{declared.symbol}{named}: {told.text}"))
        head = self._said(
            "what options price: a move either way that about two outcomes in three stay inside; "
            "dearer than the forecast from the underlying's own past, the market expects more "
            "than the past shows",
            session,
        )
        return [head, *lines, *self._uncounted(session, silent, "no volatility read")]

    def _underlying(
        self, leaves: Mapping[str, Measurement], forecast: VolatilityForecast | None, session: date
    ) -> Told | None:
        used: list[Measurement] = []

        def take(leaf: str) -> float | None:
            row = leaves.get(leaf)
            if row is None or row.value is None or not row.status.has_value:
                return None
            used.append(row)
            return row.value

        for tenor in sorted(self._settings.grid.option_surface.tenors_days):
            implied = take(tenor_leaf(tenor, "iv_atm"))
            if implied is None:
                continue
            move = implied * math.sqrt(tenor / self._basis)
            parts = [f"±{move:.1%} over about {tenor} days (volatility {implied:.0%} a year)"]
            if forecast is not None:
                parts.append(f"its own past says {forecast.annual:.0%}")
            rank = take("iv_percentile")
            if rank is not None:
                parts.append(f"percentile {rank:.2f} of its own history")
            skew = take(tenor_leaf(tenor, "skew"))
            if skew is not None:
                parts.append(
                    f"protection against a fall {abs(skew) * POINTS:.1f} points "
                    f"{'dearer' if skew <= 0 else 'cheaper'} than a bet on a rise"
                )
            slope = take("term_slope")
            if slope is not None:
                how = "dearer" if slope > 0 else "cheaper"
                parts.append(f"near options {abs(slope):.1%} {how} than later ones")
            return Told(session, _status(used), "; ".join(parts))
        return None

    # ── the dates ahead ──

    def calendar(self) -> list[Told]:
        through = self._as_of + timedelta(days=self._config.calendar_days)
        dated: dict[tuple[str, str, str], list[str]] = {}
        for event in catalyst_calendar(
            self._store, self._settings, as_of=self._as_of, through=through
        ):
            key = (event.kind, event.subject, event.grade)
            dated.setdefault(key, []).append(event.day.isoformat())
        head = self._said(
            f"dates known today in the next {self._config.calendar_days} days: a decision or a "
            "report can move a price past a level overnight; a stock of the screen has the day of "
            "its next results here only if a line names it"
        )
        if not dated:
            return [head, *self._nothing("none is known")]
        lines = [
            self._said(
                f"{subject} reports its results on {', '.join(days)} ({grade}: it may move)"
                if kind == EARNINGS
                else f"{_event(kind, subject)} on {', '.join(days)} ({grade})"
            )
            for (kind, subject, grade), days in dated.items()
        ]
        return [head, *lines]


def _event(kind: str, subject: str) -> str:
    """``us_cpi`` of ``us`` is "us cpi"; ``boj_decision`` of ``japan``, "boj decision (japan)"."""
    words = kind.replace("_", " ")
    return words if kind.startswith(f"{subject}_") else f"{words} ({subject})"


def _pair(left: Leg, right: Leg) -> str:
    """The pair's name as the matrix writes it: its legs in order."""
    first, second = sorted((left, right), key=lambda leg: leg.key)
    return pair_id(first, second)
