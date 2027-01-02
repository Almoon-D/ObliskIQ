"""The shape of the configuration.

Every model is frozen and refuses unknown keys, and no field carries a default value: the
values live in ``config/defaults/*.yaml`` and ``config/owner.yaml``, so a key missing from
both fails validation instead of taking a number nobody chose. A section joins this schema
with its first consumer.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from datetime import timedelta
from decimal import Decimal, InvalidOperation
from pathlib import PurePosixPath
from typing import Annotated, Any, Literal, Self

from pydantic import AfterValidator, PositiveInt, model_validator

from ..domain.base import CurrencyCode
from ..domain.calendar import Mic
from ..domain.enums import AssetClass
from .base import FrozenModel, Identifier
from .schema_calendars import (
    CalendarsConfig,
    IbkrExchangeCode,
    IbkrExchangeConfig,
    LunchBreakConfig,
    SeasonalCloseConfig,
    SyntheticCalendarConfig,
    VenueConfig,
)
from .schema_collectors import CollectorsConfig
from .schema_core import CoreConfig
from .schema_costs import CostsConfig
from .schema_engines import (
    CommoditiesConfig,
    EquityRiskConfig,
    FxInflationConfig,
    OptionSleeveConfig,
    PortfolioCircuitBreakerConfig,
    ZombieTestConfig,
)
from .schema_execution import DisciplineConfig, ExecutionConfig
from .schema_grid import CensusConfig, GridConfig, ScreenConfig
from .schema_ibkr import HttpConfig, IbkrConfig
from .schema_instruments import (
    InstrumentsConfig,
    PositionsConfig,
    TenorConfig,
)
from .schema_llm import LlmConfig
from .schema_market_alarm import MarketAlarmConfig
from .schema_market_data import MarketDataConfig
from .schema_numerics import LiquidityConfig, NumericsConfig, SmileConfig
from .schema_research import ResearchConfig
from .schema_runtime import (
    CapitalConfig,
    ReportingConfig,
    RuntimeConfig,
    TradingConfig,
)
from .schema_scoreboard import PromotionConfig, ScoreboardConfig
from .schema_server import RemoteSettingsConfig, ServerConfig
from .schema_share_changes import ShareChangesConfig
from .schema_sources import PERCENT_UNITS, SourcesConfig
from .schema_thesis import ThesisBookConfig
from .schema_universe import UniverseConfig
from .schema_vehicles import BrokerCapabilitiesConfig, VehiclesConfig


def _leaves(tree: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    """Dotted key -> value for every leaf of ``tree`` (mappings are walked, lists are leaves)."""
    found: dict[str, Any] = {}
    for key, value in tree.items():
        dotted = f"{prefix}{key}"
        if isinstance(value, dict) and value:
            found |= _leaves(value, f"{dotted}.")
        else:
            found[dotted] = value
    return found


def _file_name_in_data_dir(value: str) -> str:
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or ".." in path.parts
        or not path.name
        or value.endswith("/")
        or "\\" in value
    ):
        raise ValueError(
            "must be a relative path inside the data directory, such as settings-audit.jsonl"
        )
    return value


type DataFileName = Annotated[str, AfterValidator(_file_name_in_data_dir)]

#: An at-the-money option's |delta|: a wing is read below it, on its own side of the smile.
ATM_ABS_DELTA = 0.5


class AccountConfig(FrozenModel):
    """The account as the owner describes it."""

    base_currency: CurrencyCode


class PathsConfig(FrozenModel):
    """Where runtime files live, relative to ``OBLISK_DATA_DIR``."""

    settings_audit_log: DataFileName
    database: DataFileName
    research_database: DataFileName
    manual_incidents: DataFileName
    ibkr_gateway: DataFileName
    heartbeat_file: DataFileName
    witness_file: DataFileName
    alert_state: DataFileName
    owner_messages: DataFileName
    service_lock: DataFileName
    settings_applied: DataFileName
    board: DataFileName
    dashboard: DataFileName
    pause_flag: DataFileName
    telegram_state: DataFileName


class UnsafeLocationsConfig(FrozenModel):
    """Where the store, the env file and the broker keys must not live (``store/location.py``)."""

    synced_folder_names: tuple[str, ...]
    filesystem_types: tuple[str, ...]


class StoreConfig(FrozenModel):
    """SQLite settings. Write-ahead logging and foreign keys are fixed in code, not offered."""

    busy_timeout_ms: PositiveInt
    synchronous: Literal["NORMAL", "FULL", "EXTRA"]
    unsafe_locations: UnsafeLocationsConfig


class LoggingConfig(FrozenModel):
    """Log level and format. ``OBLISK_LOG_LEVEL``/``OBLISK_LOG_FORMAT`` override them."""

    level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
    format: Literal["json", "text"]


class ObliskConfig(FrozenModel):
    """The effective configuration: expert defaults, then the owner's overrides."""

    account: AccountConfig
    jurisdiction: Identifier
    paths: PathsConfig
    logging: LoggingConfig
    store: StoreConfig
    numerics: NumericsConfig
    smile: SmileConfig
    liquidity: LiquidityConfig
    costs: CostsConfig
    calendars: CalendarsConfig
    venues: dict[Mic, VenueConfig]
    synthetic_calendars: dict[Mic, SyntheticCalendarConfig]
    lunch_breaks: dict[Mic, LunchBreakConfig]
    seasonal_closes: dict[Mic, SeasonalCloseConfig]
    ibkr_exchanges: dict[IbkrExchangeCode, IbkrExchangeConfig]
    http: HttpConfig
    ibkr: IbkrConfig
    discipline: DisciplineConfig
    execution: ExecutionConfig
    instruments: InstrumentsConfig
    tenor: TenorConfig
    positions: PositionsConfig
    research: ResearchConfig
    runtime: RuntimeConfig
    capital: CapitalConfig
    core: CoreConfig
    trading: TradingConfig
    reporting: ReportingConfig
    market_data: MarketDataConfig
    collectors: CollectorsConfig
    universe: UniverseConfig
    vehicles: VehiclesConfig
    broker_capabilities: BrokerCapabilitiesConfig
    sources: SourcesConfig
    llm: LlmConfig
    grid: GridConfig
    census: CensusConfig
    screen: ScreenConfig
    option_sleeve: OptionSleeveConfig
    zombie_test: ZombieTestConfig
    equity_risk: EquityRiskConfig
    portfolio_circuit_breaker: PortfolioCircuitBreakerConfig
    market_alarm: MarketAlarmConfig
    share_changes: ShareChangesConfig
    fx_inflation: FxInflationConfig
    commodities: CommoditiesConfig
    thesis: ThesisBookConfig
    scoreboard: ScoreboardConfig
    promotion: PromotionConfig
    server: ServerConfig
    remote_settings: RemoteSettingsConfig

    @model_validator(mode="after")
    def _remote_settings_exist(self) -> Self:
        """Every setting a remote channel may change is a numeric setting this tree holds."""
        leaves = _leaves(self.model_dump(mode="json"))
        problems: list[str] = []
        remote = self.remote_settings
        keys = [rule.key for rule in remote.tighten] + [rule.key for rule in remote.bounded]
        for key in keys:
            value = leaves.get(key)
            if key not in leaves:
                problems.append(f"remote_settings: {key} is not a setting")
            elif isinstance(value, bool) or not isinstance(value, int | float | str):
                problems.append(f"remote_settings: {key} is not a number")
            else:
                try:
                    Decimal(str(value))
                except InvalidOperation:
                    problems.append(f"remote_settings: {key} is not a number")
        if problems:
            raise ValueError("; ".join(problems))
        return self

    @model_validator(mode="after")
    def _calendar_references_resolve(self) -> Self:
        """Every venue named by a side section or an IBKR code must be declared in ``venues``."""
        known = set(self.venues)
        problems: list[str] = []
        sections: dict[str, set[str]] = {
            "synthetic_calendars": set(self.synthetic_calendars),
            "lunch_breaks": set(self.lunch_breaks),
            "seasonal_closes": set(self.seasonal_closes),
            "calendars.venue_order_offsets": set(self.calendars.venue_order_offsets),
        }
        for section, mics in sections.items():
            problems += [
                f"{section}.{mic}: not a venue declared in venues" for mic in sorted(mics - known)
            ]
        problems += [
            f"ibkr_exchanges.{code}.venue: {entry.venue} is not a venue declared in venues"
            for code, entry in sorted(self.ibkr_exchanges.items())
            if entry.venue not in known
        ]
        problems += [
            f"ibkr.trading_schedule.skip_venues: {mic} is not a venue declared in venues"
            for mic in sorted(set(self.ibkr.trading_schedule.skip_venues) - known)
        ]
        problems += [
            f"seasonal_closes.{mic}: a synthetic calendar has no library close to replace"
            for mic in sorted(set(self.seasonal_closes) & set(self.synthetic_calendars))
        ]
        anchors = [
            (f"runtime.cycles.{cycle.name}", cycle.venue) for cycle in self.runtime.cycles
        ] + [
            ("runtime.digest", self.runtime.digest.venue),
            ("collectors.schedule.fallback", self.collectors.schedule.fallback_venue),
        ]
        problems += [
            f"{where}.venue: {mic} is not a venue declared in venues"
            for where, mic in anchors
            if mic not in known
        ]
        problems += [
            f"market_data.feeds.{feed.id}: {mic} is not a venue declared in venues"
            for feed in self.market_data.feeds
            for mic in feed.venues
            if mic not in known
        ]
        problems += [
            f"sources.stocks.listings.ibkr_exchanges: {code} is not in ibkr_exchanges"
            for code in sorted(set(self.sources.stocks.listings.ibkr_exchanges.values()))
            if code not in self.ibkr_exchanges
        ]
        problems += self._abroad_problems()
        problems += [
            f"collectors.candidates.exchanges: {code} is not in ibkr_exchanges"
            for code in sorted(set(self.collectors.candidates.exchanges.values()))
            if code not in self.ibkr_exchanges
        ]
        problems += [
            f"research.data.yahoo.{field}.{code}: not in ibkr_exchanges"
            for field, codes in (
                ("suffixes", self.research.data.yahoo.suffixes),
                ("digits", self.research.data.yahoo.digits),
            )
            for code in sorted(codes)
            if code not in self.ibkr_exchanges
        ]
        problems += [
            f"collectors.candidates.sectors: {sector} is not a sector of the grid"
            for sector in sorted(set(self.collectors.candidates.sectors.values()))
            if sector not in self.universe.grid.sectors
        ]
        problems += self._universe_problems()
        problems += self._role_problems()
        problems += self._capability_problems()
        problems += self._paper_order_problems()
        problems += self._currency_problems()
        problems += self._outlook_problems()
        problems += self._source_problems()
        problems += self._grid_problems()
        problems += self._thesis_problems()
        problems += self._fact_sheet_problems()
        problems += self._breaker_problems()
        problems += [
            f"scoreboard.references: {reference.name} names {member.conid}, which no instrument "
            "of the universe pins"
            for reference in self.scoreboard.references
            for member in reference.members
            if self.universe.pinned(member.conid) is None
        ]
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def _breaker_problems(self) -> list[str]:
        """The breakers' close is a declared cycle; their equity reference and the off-hours
        alarm's indexes are pinned instruments of the universe."""
        breaker = self.portfolio_circuit_breaker
        problems: list[str] = []
        if breaker.close_cycle not in {cycle.name for cycle in self.runtime.cycles}:
            problems.append(
                f"portfolio_circuit_breaker.close_cycle: {breaker.close_cycle} is not a cycle "
                "of runtime.cycles"
            )
        if self.universe.pinned(breaker.equity_reference_conid) is None:
            problems.append(
                f"portfolio_circuit_breaker.equity_reference_conid: "
                f"{breaker.equity_reference_conid} is not pinned by an instrument of the universe"
            )
        problems += [
            f"market_alarm.indexes: {index.name} names {index.conid}, which no instrument of the "
            "universe pins"
            for index in self.market_alarm.indexes
            if self.universe.pinned(index.conid) is None
        ]
        return problems

    def _thesis_problems(self) -> list[str]:
        """A defensive role is one the core declares. The hunting share may be all of investable
        capital (D185); the budget reader keeps the cash floor out of it."""
        thesis = self.thesis
        problems: list[str] = []
        problems += [
            f"thesis.defensive_roles: {role} is not a role the core declares"
            for role in sorted(set(thesis.defensive_roles) - set(self.core.roles))
        ]
        return problems

    def _grid_problems(self) -> list[str]:
        """The benchmark is a measured market; every grid market has a macro-board region of its
        name (the series its macro families read); the term-structure targets sit inside the
        tenor band the chain collector buys; every discount-rate series is a declared percent
        series."""
        grid = self.grid
        markets = self.universe.grid.markets
        regions = self.universe.macro_board.regions
        problems: list[str] = []
        benchmark = markets.get(grid.benchmark_market)
        if benchmark is None or benchmark.native_index is None:
            problems.append(
                f"grid.benchmark_market: {grid.benchmark_market} is not a grid market with a "
                "native index"
            )
        problems += [
            f"universe.grid.markets.{name}: no macro_board region of that name holds its series"
            for name in sorted(markets)
            if name not in regions
        ]
        terms = self.smile.term_structure
        tenor = self.tenor
        if not (
            tenor.entry_dte_min <= terms.front_target_dte
            and terms.back_target_dte <= tenor.entry_dte_max
        ):
            problems.append(
                "smile.term_structure: both targets must sit inside tenor.entry_dte_min.."
                "entry_dte_max, the expiries the chain collector buys"
            )
        surface = grid.option_surface
        if not (
            tenor.entry_dte_min <= surface.tenors_days[0]
            and surface.tenors_days[-1] <= tenor.entry_dte_max
        ):
            problems.append(
                "grid.option_surface.tenors_days: every tenor must sit inside tenor.entry_dte_min.."
                "entry_dte_max, the expiries the chain collector buys"
            )
        if not (
            self.smile.min_abs_delta <= surface.deltas[0] and surface.deltas[-1] < ATM_ABS_DELTA
        ):
            problems.append(
                "grid.option_surface.deltas: every wing delta must sit inside the smile's delta "
                f"band (smile.min_abs_delta) and below the money ({ATM_ABS_DELTA})"
            )
        series = {entry.id: entry for entry in self.sources.macro.series}
        for currency, series_id in sorted(self.numerics.implied_vol.solve.risk_free_series.items()):
            entry = series.get(series_id)
            if entry is None or entry.units not in PERCENT_UNITS:
                problems.append(
                    f"numerics.implied_vol.solve.risk_free_series.{currency}: {series_id} is not "
                    "a declared series in per cent"
                )
        return problems

    def _fact_sheet_problems(self) -> list[str]:
        """Every series the analyst's sheet names is declared, a central bank's rate in per cent,
        and every leg its markets are held against is one the correlation matrix holds."""
        sheet = self.llm.analyst.fact_sheet
        where = "llm.analyst.fact_sheet"
        series = {entry.id: entry for entry in self.sources.macro.series}
        named = [
            (f"{where}.{field}.{key}", series_id)
            for field in ("credit_spreads", "credit_gaps", "central_bank_rates", "trade_weighted")
            for key, series_id in getattr(sheet, field).items()
        ]
        problems = [
            f"{place}: {series_id} is not a declared series"
            for place, series_id in named
            if series_id not in series
        ]
        problems += [
            f"{where}.central_bank_rates.{currency}: {series_id} is not in per cent"
            for currency, series_id in sheet.central_bank_rates.items()
            if series_id in series and series[series_id].units not in PERCENT_UNITS
        ]
        board = self.universe.macro_board
        legs = set()
        for market in set(self.universe.grid.markets) & set(board.regions):
            long_rate = board.regions[market].cells.get("rate_10y")
            rates = [board.policy_series(market), *(long_rate.series if long_rate else ())]
            legs |= {f"equity:{market}"} | {f"rate:{rate}" for rate in rates if rate is not None}
        problems += [
            f"{where}.correlation_anchors.{label}: {leg} is no leg of the correlation matrix"
            for label, leg in sheet.correlation_anchors.items()
            if leg not in legs
        ]
        return problems

    def _universe_problems(self) -> list[str]:
        """Every exchange code the universe sends maps to a venue, and every instrument lists in
        one of its venue's currencies."""
        exchanges = self.ibkr_exchanges
        problems: list[str] = []
        for instrument in self.universe.instruments:
            for field, code in (
                ("listing_exchange", instrument.listing_exchange),
                ("history_exchange", instrument.history_exchange),
                ("option_exchange", instrument.option_exchange),
            ):
                if code is not None and code not in exchanges:
                    problems.append(
                        f"universe {instrument.symbol}.{field}: {code} is not in ibkr_exchanges"
                    )
            entry = exchanges.get(instrument.listing_exchange)
            if entry is None or entry.venue not in self.venues:
                continue
            if instrument.currency not in self.venues[entry.venue].currencies:
                problems.append(
                    f"universe {instrument.symbol}: {instrument.currency} is not one of "
                    f"venues.{entry.venue}.currencies"
                )
        problems += [
            f"universe futures root {root.root}.exchange: {root.exchange} is not in ibkr_exchanges"
            for root in self.universe.futures_roots
            if root.exchange not in exchanges
        ]
        return problems

    def _role_problems(self) -> list[str]:
        """Every core role an instrument fills is declared, and every role's exposure series is
        a dataset the research store loads."""
        roles = self.core.roles
        problems = [
            f"universe {instrument.symbol}.exposures.core_roles: {role} is not in core.roles"
            for instrument in self.universe.instruments
            for role in instrument.exposures.core_roles
            if role not in roles
        ]
        datasets = {dataset.id for dataset in self.research.datasets}
        fx = self.research.dataset(self.vehicles.correlation.fx_dataset)
        if fx is None or fx.vendor != "ecb":
            problems.append(
                f"vehicles.correlation.fx_dataset: {self.vehicles.correlation.fx_dataset} is not "
                "an ecb dataset of research.datasets"
            )
        problems += [
            f"core.roles.{name}.exposure_series: {role.exposure_dataset} is not a dataset of "
            "research.datasets"
            for name, role in sorted(roles.items())
            if role.exposure_dataset not in datasets
        ]
        return problems

    def _capability_problems(self) -> list[str]:
        """Each capability check names a configured venue, and its probe is a universe instrument
        of its asset class there (for options, an option underlying whose chain is asked there)."""
        problems: list[str] = []
        for check in self.broker_capabilities.checks:
            where = f"broker_capabilities.checks {check.asset_class.value}@{check.venue}"
            if check.venue not in self.venues:
                problems.append(f"{where}: {check.venue} is not a venue declared in venues")
            if check.probe is None:
                continue
            declared = self.universe.instrument(check.probe)
            if declared is None:
                problems.append(f"{where}: probe {check.probe} is not a universe instrument")
                continue
            if check.asset_class is AssetClass.OPTION:
                code = declared.option_exchange or declared.listing_exchange
                fits = declared.collects_chain
            else:
                code = declared.listing_exchange
                fits = declared.asset_class is check.asset_class
            entry = self.ibkr_exchanges.get(code)
            if not fits or entry is None or entry.venue != check.venue:
                what = (
                    "an option chain"
                    if check.asset_class is AssetClass.OPTION
                    else f"an instrument of class {check.asset_class.value}"
                )
                problems.append(f"{where}: probe {check.probe} is not {what} on {check.venue}")
        return problems

    def _currency_problems(self) -> list[str]:
        base = self.account.base_currency
        return [
            f"execution.currency.pairs: {pair.symbol} does not name the base currency {base}; "
            "conversions are to and from the base currency"
            for pair in self.execution.currency.pairs
            if base not in (pair.base, pair.quote)
        ]

    def _abroad_problems(self) -> list[str]:
        """A share abroad is priced by Yahoo and traded in sessions: its exchange has a venue and
        a Yahoo suffix."""
        problems: list[str] = []
        for code in self.sources.stocks.abroad.exchanges:
            where = f"sources.stocks.abroad.exchanges: {code}"
            if code not in self.ibkr_exchanges:
                problems.append(f"{where} is not in ibkr_exchanges")
            elif code not in self.research.data.yahoo.suffixes:
                problems.append(f"{where} has no Yahoo suffix (research.data.yahoo.suffixes)")
        problems += [
            f"sources.stocks.lots.{code} is not in ibkr_exchanges"
            for code in sorted(self.sources.stocks.lots)
            if code not in self.ibkr_exchanges
        ]
        problems += [
            f"sources.stocks.receipts.europe: {symbol}'s exchange {line.exchange} is not in "
            "ibkr_exchanges"
            for symbol, line in self.sources.stocks.receipts.europe.items()
            if line.exchange not in self.ibkr_exchanges
        ]
        return problems

    def _outlook_problems(self) -> list[str]:
        """The outlook's own currencies are in no macro-board region (whose series it reads
        first), and each names declared series, its yearly rates in per cent."""
        regions = {r.currency for r in self.universe.macro_board.regions.values()}
        series = {entry.id: entry for entry in self.sources.macro.series}
        problems: list[str] = []
        for currency, named in sorted(self.fx_inflation.outlook.currencies.items()):
            where = f"fx_inflation.outlook.currencies.{currency}"
            if currency in regions:
                problems.append(f"{where}: a macro-board region already names its series")
            if named.fx is not None and named.fx not in series:
                problems.append(f"{where}.fx: {named.fx} is not a declared series")
            for field, series_id in (("inflation", named.inflation), ("policy", named.policy)):
                entry = None if series_id is None else series.get(series_id)
                if series_id is not None and (entry is None or entry.units not in PERCENT_UNITS):
                    problems.append(
                        f"{where}.{field}: {series_id} is not a declared series in per cent"
                    )
        for currency, rate in sorted(self.fx_inflation.valued.items()):
            where = f"fx_inflation.valued.{currency}"
            if currency in regions or currency in self.fx_inflation.outlook.currencies:
                problems.append(f"{where}: its rate is already declared")
            entry = series.get(rate)
            if entry is None or not entry.units.startswith(f"{currency} per "):
                problems.append(f"{where}: {rate} is not a declared series in {currency} per unit")
        return problems

    @model_validator(mode="after")
    def _relogin_alerted_within_a_heartbeat(self) -> Self:
        """A failed re-login must reach the owner within one heartbeat (DECISIONS D68): the
        keepalive's slowest path to its alert, failed tickles then every re-login attempt and
        pause, fits inside ``runtime.heartbeat_seconds``."""
        session = self.ibkr.session
        slowest = (
            session.tickle_interval_seconds * session.tickle_failure_grace
            + session.reauthenticate_attempts * session.reauthenticate_pause_seconds
        )
        if slowest > self.runtime.heartbeat_seconds:
            raise ValueError(
                f"runtime.heartbeat_seconds ({self.runtime.heartbeat_seconds}) is shorter than "
                f"the keepalive's slowest path to a failed re-login's alert ({slowest:.0f} s: "
                "ibkr.session tickle_interval_seconds x tickle_failure_grace plus "
                "reauthenticate_attempts x reauthenticate_pause_seconds)"
            )
        return self

    @model_validator(mode="after")
    def _reconciliation_outlives_a_heartbeat(self) -> Self:
        """Reconciliation runs with each heartbeat, so a green run must stay in force for longer
        than one: otherwise new risk would be frozen between them (DECISIONS D179)."""
        max_age = self.execution.reconcile.max_age_seconds
        if max_age <= self.runtime.heartbeat_seconds:
            raise ValueError(
                f"execution.reconcile.max_age_seconds ({max_age}) must exceed "
                f"runtime.heartbeat_seconds ({self.runtime.heartbeat_seconds}): reconciliation "
                "runs once a heartbeat"
            )
        return self

    @model_validator(mode="after")
    def _clean_days_can_be_read(self) -> Self:
        """A clean day asks for decision cycles the service runs, and a bot that beats in time is
        never taken for one that is missing (DECISIONS D257)."""
        unknown = set(self.promotion.day_cycles) - {cycle.name for cycle in self.runtime.cycles}
        if unknown:
            raise ValueError(
                f"promotion.day_cycles: {', '.join(sorted(unknown))} not in runtime.cycles"
            )
        heartbeat = timedelta(seconds=self.runtime.heartbeat_seconds)
        if timedelta(minutes=self.runtime.silent_after_minutes) <= heartbeat:
            raise ValueError(
                f"runtime.silent_after_minutes ({self.runtime.silent_after_minutes}) must exceed "
                f"runtime.heartbeat_seconds ({self.runtime.heartbeat_seconds})"
            )
        return self

    def _tradable(self, conid: int) -> str | None:
        """Why ``conid`` cannot be traded as configured: it must be a universe instrument pinned to
        it, a tradable candidate, with its resolved description. ``None`` when it can."""
        declared = self.universe.pinned(conid)
        if declared is None:
            return f"{conid} is not pinned by a universe instrument"
        if not declared.tradable:
            return f"{conid} ({declared.symbol}) is not a tradable candidate of the universe"
        if declared.description is None:
            return f"{conid} ({declared.symbol}) has no resolved description in the universe"
        return None

    def _paper_order_problems(self) -> list[str]:
        preflight = self.ibkr.preflight
        checked = [
            ("ibkr.preflight.paper_order.conids", conid) for conid in preflight.paper_order.conids
        ]
        checked.append(("ibkr.preflight.execution_test.conid", preflight.execution_test.conid))
        checked.append(("ibkr.preflight.whatif_conid", preflight.whatif_conid))
        checked.extend(
            ("ibkr.preflight.round_trip.conids", conid) for conid in preflight.round_trip.conids
        )
        problems = [
            f"{where}: {why}"
            for where, conid in checked
            if (why := self._tradable(conid)) is not None
        ]
        for conid in preflight.round_trip.option_underlyings:
            declared = self.universe.pinned(conid)
            if declared is None or not declared.collects_chain or declared.description is None:
                problems.append(
                    f"ibkr.preflight.round_trip.option_underlyings: {conid} is not a described "
                    "option underlying of the universe"
                )
        return problems

    def _source_problems(self) -> list[str]:
        """The sources' venues exist; the halt feed only reaches venues that accept a single-stock
        feed; an issuer feed names a universe instrument; every series the universe names is
        declared (a series the board or a commodity reads has a source and a release rule)."""
        sources = self.sources
        known = set(self.venues)
        problems = [
            f"sources.providers.{name}.schedule: {moment.venue} is not a venue declared in venues"
            for name, provider in sorted(sources.providers.items())
            for moment in provider.schedule
            if moment.venue not in known
        ]
        halts = sources.halts.nasdaq_trader
        for code, mic in sorted(halts.markets.items()):
            venue = self.venues.get(mic)
            if venue is None:
                problems.append(f"sources.halts.nasdaq_trader.markets.{code}: {mic} is not a venue")
            elif venue.incident_source.type != "structured_feed" or (
                venue.incident_source.scope != "single_stock"
            ):
                problems.append(
                    f"sources.halts.nasdaq_trader.markets.{code}: venues.{mic}.incident_source "
                    "does not accept a single-stock feed"
                )
        if halts.time_venue not in known:
            problems.append(
                f"sources.halts.nasdaq_trader.time_venue: {halts.time_venue} is not a venue"
            )
        symbols = {instrument.symbol for instrument in self.universe.instruments}
        problems += [
            f"sources.news.feeds.{name}.symbol: {feed.symbol} is not a universe instrument"
            for name, feed in sorted(sources.news.feeds.items())
            if feed.symbol is not None and feed.symbol not in symbols
        ]
        declared = {series.id for series in sources.macro.series} | set(
            sources.positioning.contracts
        )
        named: list[tuple[str, str]] = [
            (f"universe.macro_board.{region}.{cell}", series)
            for region, entry in self.universe.macro_board.regions.items()
            for cell, config in entry.cells.items()
            for series in config.series
        ]
        for root in self.universe.futures_roots:
            for field, series in (
                ("cot_series", root.cot_series),
                ("inventory_series", root.inventory_series),
                ("history_series", root.history_series),
            ):
                if series is not None:
                    named.append((f"universe futures root {root.root}.{field}", series))
        named += [
            (f"universe commodity proxy {proxy.symbol}.reference", proxy.reference)
            for proxy in self.universe.commodity_proxies
            if proxy.reference_kind == "macro" and proxy.reference is not None
        ]
        problems += [
            f"{where}: {series} is not declared in sources (macro.series or positioning.contracts)"
            for where, series in named
            if series not in declared
        ]
        return problems
