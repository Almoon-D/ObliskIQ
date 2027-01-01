"""The data sources besides IBKR (``config/sources.yaml``, section ``sources``).

A source is declared with what consumes it (DECISIONS D66): a registered hypothesis, a Hunter
component, a view or a safety rule. A ``built`` source has a fetcher, a schedule and a rule for
when its rows became public; a ``declared`` one has neither, only the condition that would build
it. The macro series, the CFTC contracts, the curated events and feeds, the halt feed and the
catalyst calendar are declared here too, each naming its consumers.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import re
from datetime import date
from decimal import Decimal
from typing import Annotated, Final, Literal, Self

from pydantic import (
    AfterValidator,
    Field,
    NonNegativeFloat,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    model_validator,
)

from ..domain.base import CountryCode, CurrencyCode, NonEmptyText
from ..domain.calendar import Mic, TimeZoneName
from .base import FrozenModel, Identifier
from .schema_runtime import Anchor

#: How the date a row became public is known (MASTER_PLAN §5.18).
type ReleaseDatePolicy = Literal[
    "from_api", "reference_plus_lag", "same_as_reference", "as_collected", "unknown"
]
#: A native frequency; nothing is ever resampled between them.
type Frequency = Literal["daily", "weekly", "monthly", "quarterly", "annual"]
#: Which FRED vintage supplies a value; the release date always comes from the initial release.
type ValueVintage = Literal["initial", "latest"]
type SourceArea = Literal[
    "macro", "positioning", "insiders", "stocks", "events", "news", "calendar", "halts"
]
type SourceStatus = Literal["built", "declared"]
type FeedKind = Literal["central_bank", "regulator", "issuer"]

#: The consumer kinds a source may name, and the form of each reference.
CONSUMER_KINDS = ("hypothesis", "component", "view", "safety")
_CONSUMER_RE = re.compile(r"(hypothesis|component|view|safety):([A-Za-z][A-Za-z0-9_]*)")
_HYPOTHESIS_RE = re.compile(r"H[0-9]+")
_ENV_NAME_RE = re.compile(r"[A-Z][A-Z0-9_]*")
_SERIES_ID_RE = re.compile(r"[A-Z][A-Z0-9_]*")


def _consumer(value: str) -> str:
    match = _CONSUMER_RE.fullmatch(value)
    if match is None:
        raise ValueError(
            "must be hypothesis:<id>, component:<name>, view:<name> or safety:<name>, such as "
            "view:macro_board"
        )
    if match.group(1) == "hypothesis" and not _HYPOTHESIS_RE.fullmatch(match.group(2)):
        raise ValueError("a hypothesis is named by its registry id, such as hypothesis:H6")
    return value


def _env_name(value: str) -> str:
    if not _ENV_NAME_RE.fullmatch(value):
        raise ValueError("must be an environment variable name, such as FRED_API_KEY")
    return value


def _series_id(value: str) -> str:
    if not _SERIES_ID_RE.fullmatch(value):
        raise ValueError("must be upper-case letters, digits and underscores, such as DGS10")
    return value


type ConsumerRef = Annotated[str, AfterValidator(_consumer)]
type EnvName = Annotated[str, AfterValidator(_env_name)]
type SeriesId = Annotated[str, AfterValidator(_series_id)]

#: How a series in percent declares its units: the sign, and the BIS's codes for per cent a year
#: (368) and a year-on-year change in per cent (771).
PERCENT_UNITS: Final = frozenset({"%", "368", "771"})
type Url = Annotated[str, Field(pattern=r"^https://\S+$")]


def consumer_parts(reference: str) -> tuple[str, str]:
    """``view:macro_board`` → ``("view", "macro_board")``."""
    kind, _, name = reference.partition(":")
    return kind, name


class ConsumersConfig(FrozenModel):
    """The names a consumer reference may use, besides the research registry's hypotheses."""

    components: list[Identifier] = Field(min_length=1)
    views: list[Identifier] = Field(min_length=1)
    safety: list[Identifier] = Field(min_length=1)

    def problems(self, references: list[str], where: str) -> list[str]:
        """The references that name nothing declared (a hypothesis is checked by a test)."""
        known = {
            "component": set(self.components),
            "view": set(self.views),
            "safety": set(self.safety),
        }
        found = []
        for reference in references:
            kind, name = consumer_parts(reference)
            if kind in known and name not in known[kind]:
                found.append(f"{where} names {reference}, which is not declared")
        return found


class SourceSchedule(FrozenModel):
    """A moment of one venue's session: its open or close moved by an offset."""

    venue: Mic
    anchor: Anchor
    offset_minutes: int


class ProviderConfig(FrozenModel):
    """One source: built (a fetcher on a schedule) or declared (what would build it)."""

    name: NonEmptyText
    area: SourceArea
    status: SourceStatus
    credential: EnvName | None
    consumers: list[ConsumerRef]
    activation: NonEmptyText | None
    release_date_policy: ReleaseDatePolicy | None
    release_lag_days: NonNegativeInt | None
    schedule: list[SourceSchedule]
    stale_after_hours: PositiveInt | None
    bias_notes: list[NonEmptyText]

    @model_validator(mode="after")
    def _built_or_declared(self) -> Self:
        if self.status == "built":
            missing = [
                name
                for name, value in (
                    ("release_date_policy", self.release_date_policy),
                    ("release_lag_days", self.release_lag_days),
                    ("stale_after_hours", self.stale_after_hours),
                )
                if value is None
            ]
            if missing:
                raise ValueError(f"a built source states {', '.join(missing)}")
            if not self.consumers:
                raise ValueError("a built source names what consumes it (DECISIONS D66)")
            if self.activation is not None:
                raise ValueError("a built source runs; its activation is null")
        else:
            if self.activation is None:
                raise ValueError("a declared source states the condition that would build it")
            if self.consumers or self.schedule:
                raise ValueError(
                    "a declared source has no consumer and no schedule; one that is consumed is "
                    "built"
                )
        return self


class ReleaseOverride(FrozenModel):
    """A series' own release rule where its source's does not fit it."""

    policy: ReleaseDatePolicy
    lag_days: NonNegativeInt


class MacroSeriesConfig(FrozenModel):
    """One macro series at its native frequency."""

    id: SeriesId
    source: Identifier
    frequency: Frequency
    units: NonEmptyText
    #: What the source calls ``units``, where its words are not the ones the readers need.
    reported_units: NonEmptyText | None = None
    group: Identifier
    key: NonEmptyText | None
    release: ReleaseOverride | None
    value_vintage: ValueVintage | None
    consumers: list[ConsumerRef] = Field(min_length=1)

    @model_validator(mode="after")
    def _addressing(self) -> Self:
        if (self.source == "fred") != (self.value_vintage is not None):
            raise ValueError(
                f"{self.id}: value_vintage is FRED's (initial or latest) and null elsewhere"
            )
        if (self.source == "fred") != (self.key is None):
            raise ValueError(f"{self.id}: a FRED series is addressed by its id; others by a key")
        return self


class MacroCollectionConfig(FrozenModel):
    default_window_years: PositiveInt
    refetch_after_seconds: NonNegativeInt
    max_observations_per_series: PositiveInt
    stop_after_consecutive_failures: PositiveInt


class CommodityHistoryConfig(FrozenModel):
    window_years: PositiveInt
    frequency: Literal["native", "monthly"]
    aggregation_method: Literal["avg", "sum", "eop"]


class FredConfig(FrozenModel):
    observations_url: Url
    vintage_dates_url: Url
    series_url: Url
    max_vintages_per_call: PositiveInt


class EcbConfig(FrozenModel):
    data_url: Url


class BaseUrlConfig(FrozenModel):
    base_url: Url


class OnsConfig(FrozenModel):
    base_url: Url
    #: Where the ONS publishes: its UTC update stamps are read as days there.
    timezone: TimeZoneName


class StatcanConfig(FrozenModel):
    vectors_url: Url


class DataUrlConfig(FrozenModel):
    data_url: Url


class BisConfig(DataUrlConfig):
    #: The zipped CSV of a whole dataflow, read while the API does not answer.
    bulk_url_template: Annotated[str, Field(pattern=r"^https://\S*\{dataflow\}\S*$")]


class FrbConfig(FrozenModel):
    ebp_url: Url


class MacroConfig(FrozenModel):
    collection: MacroCollectionConfig
    commodity_history: CommodityHistoryConfig
    fred: FredConfig
    ecb: EcbConfig
    eia: BaseUrlConfig
    ons: OnsConfig
    statcan: StatcanConfig
    boj: DataUrlConfig
    bis: BisConfig
    frb: FrbConfig
    series: list[MacroSeriesConfig] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique(self) -> Self:
        ids = [series.id for series in self.series]
        duplicated = sorted({i for i in ids if ids.count(i) > 1})
        if duplicated:
            raise ValueError(f"macro.series declares {', '.join(duplicated)} more than once")
        return self


class CotContractConfig(FrozenModel):
    """One CFTC contract: its market code and what reads it."""

    code: Annotated[str, Field(pattern=r"^[0-9A-Z+]{6}$")]
    name: NonEmptyText
    consumers: list[ConsumerRef] = Field(min_length=1)


class PositioningConfig(FrozenModel):
    annual_url_template: Annotated[str, Field(pattern=r"^https://\S*\{year\}\S*$")]
    socrata_url: Url
    socrata_page_size: PositiveInt
    incremental_weeks: PositiveInt
    backfill_start_year: Annotated[int, Field(ge=1986)]
    percentile_window_weeks: PositiveInt
    percentile_min_weeks: PositiveInt
    velocity_weeks: PositiveInt
    contracts: dict[SeriesId, CotContractConfig] = Field(min_length=1)

    @model_validator(mode="after")
    def _coherent(self) -> Self:
        if self.percentile_min_weeks > self.percentile_window_weeks:
            raise ValueError("percentile_min_weeks cannot exceed percentile_window_weeks")
        codes = [contract.code for contract in self.contracts.values()]
        duplicated = sorted({c for c in codes if codes.count(c) > 1})
        if duplicated:
            raise ValueError(f"contracts name market code(s) {duplicated} more than once")
        return self


class InsidersConfig(FrozenModel):
    daily_index_url_template: Annotated[
        str, Field(pattern=r"^https://\S*\{year\}\S*\{quarter\}\S*\{day\}\S*$")
    ]
    archive_url: Url
    tickers_url: Url
    forms: list[NonEmptyText] = Field(min_length=1)
    country: CountryCode
    venues: list[Mic] = Field(min_length=1)
    timezone: TimeZoneName
    request_spacing_seconds: NonNegativeFloat
    lookback_days: PositiveInt
    purchase_code: Annotated[str, Field(pattern=r"^[A-Z]$")]
    cluster_window_days: PositiveInt


class FilingsConfig(FrozenModel):
    """The events collector (``data/events/filings.py``): the forms kept and the kind of each."""

    lookback_days: PositiveInt
    item_forms: list[NonEmptyText] = Field(min_length=1)
    items: dict[Annotated[str, Field(pattern=r"^\d\.\d{2}$")], Identifier] = Field(min_length=1)
    registration_forms: dict[NonEmptyText, Identifier]
    prospectus_forms: list[NonEmptyText] = Field(min_length=1)
    prospectus_kind: Identifier
    lockup_kind: Identifier
    prospectus_reads_per_run: NonNegativeInt
    prospectus_window_days: PositiveInt
    cover_chars: PositiveInt
    header_url_template: Annotated[
        str, Field(pattern=r"^https://\S*\{cik\}\S*\{folder\}\S*\{accession\}\S*$")
    ]
    documents_url_template: Annotated[str, Field(pattern=r"^https://\S*\{cik\}\S*\{folder\}\S*$")]
    document_url_template: Annotated[
        str, Field(pattern=r"^https://\S*\{cik\}\S*\{folder\}\S*\{name\}\S*$")
    ]
    max_document_bytes: PositiveInt
    no_source: dict[Identifier, NonEmptyText]

    def kinds(self) -> list[str]:
        """Every event kind the sheet can show."""
        return sorted(
            {
                *self.items.values(),
                *self.registration_forms.values(),
                self.prospectus_kind,
                self.lockup_kind,
            }
        )


# ── stocks (the stock screen) ──

#: A share inside (0, 1], quoted.
type QuotedFraction = Annotated[Decimal, Field(gt=0, le=1, allow_inf_nan=False)]
#: An amount of money, quoted, finite and positive.
type QuotedAmount = Annotated[Decimal, Field(gt=0, allow_inf_nan=False)]
#: The kind of XBRL frame an input is read from: an annual duration or a quarter-end instant.
type FrameKind = Literal["annual", "instant"]
#: The inputs the stock screen reads (``grid/stock_screen.py``).
STOCK_INPUTS = ("earnings_per_share", "gross_profit", "assets")
#: The accounts of a share abroad they are worked out from; ``newest_shares`` is the last count
#: reported, against which a split shows.
ACCOUNT_INPUTS = ("net_income", "shares", "newest_shares", "gross_profit", "assets")


def _pattern(value: str) -> str:
    try:
        re.compile(value)
    except re.error as exc:
        raise ValueError(f"not a regular expression: {exc}") from None
    return value


type Pattern = Annotated[str, AfterValidator(_pattern)]


class StockListingsConfig(FrozenModel):
    url: Url
    #: The SEC's exchange name -> the venue (MIC) a listing there trades on.
    exchanges: dict[NonEmptyText, Mic] = Field(min_length=1)
    ticker_pattern: Pattern
    excluded_pattern: Pattern
    min_kept_share: QuotedFraction
    submissions_url_template: Annotated[str, Field(pattern=r"^https://\S*\{cik(:[0-9a-z]+)?\}\S*$")]
    sic_per_run: NonNegativeInt
    #: The SEC's exchange name -> the IBKR listing exchange a thesis on a listed stock is
    #: resolved on (``decision/thesis_intake.py``), and the currency it trades in.
    ibkr_exchanges: dict[NonEmptyText, NonEmptyText] = Field(min_length=1)
    currency: CurrencyCode
    #: The issuer country of a company incorporated in one of these EDGAR codes (its home
    #: states); any other code leaves the country unstated (``decision/thesis_intake.py``).
    home_country: CountryCode
    home_incorporations: frozenset[Annotated[str, Field(pattern=r"^[A-Z0-9]{2}$")]] = Field(
        min_length=1
    )

    @model_validator(mode="after")
    def _routed(self) -> Self:
        unknown = sorted(set(self.ibkr_exchanges) - set(self.exchanges))
        if unknown:
            raise ValueError(
                f"ibkr_exchanges names exchanges the listings keep no venue for: {unknown}"
            )
        return self


class FrameInputConfig(FrozenModel):
    taxonomy: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]*$")]
    tag: Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9]*$")]
    unit: Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9-]*$")]
    kind: FrameKind


class StockFundamentalsConfig(FrozenModel):
    frames_url_template: Annotated[
        str,
        Field(pattern=r"^https://\S*\{taxonomy\}\S*\{tag\}\S*\{unit\}\S*\{period\}\S*$"),
    ]
    inputs: dict[Identifier, FrameInputConfig]
    annual_years: PositiveInt
    instant_quarters: PositiveInt
    max_age_days: PositiveInt

    @model_validator(mode="after")
    def _every_input(self) -> Self:
        if set(self.inputs) != set(STOCK_INPUTS):
            raise ValueError(f"inputs must be exactly {', '.join(STOCK_INPUTS)}")
        return self


class StocksAbroadConfig(FrozenModel):
    """The shares listed outside the SEC's exchanges that the screen reads."""

    #: The IBKR listing exchanges covered.
    exchanges: list[NonEmptyText] = Field(min_length=1)
    accounts_url_template: Annotated[str, Field(pattern=r"^https://\S*\{symbol\}\S*$")]
    #: Each account -> Yahoo's name of its series.
    inputs: dict[Identifier, NonEmptyText]
    #: How far back a series is asked for.
    accounts_days: PositiveInt
    accounts_per_run: PositiveInt
    refresh_days: PositiveInt

    @model_validator(mode="after")
    def _every_account(self) -> Self:
        if set(self.inputs) != set(ACCOUNT_INPUTS):
            raise ValueError(f"inputs must be exactly {', '.join(ACCOUNT_INPUTS)}")
        return self


class _LotList(FrozenModel):
    """An exchange's own list of its securities: each share's board lot and ISIN."""

    url: Url
    #: The names of the columns read.
    code: NonEmptyText
    category: NonEmptyText
    lot: NonEmptyText
    isin: NonEmptyText
    #: The categories that are shares.
    categories: list[NonEmptyText] = Field(min_length=1)
    #: A list naming fewer shares than this is refused: a truncated file is not the exchange's.
    min_shares: PositiveInt
    refresh_days: PositiveInt


class StockIsinsConfig(FrozenModel):
    """The ISINs the funds state to the SEC in Form N-PORT (``data/stocks/isins.py``)."""

    #: The data set of one calendar quarter.
    url_template: Annotated[str, Field(pattern=r"^https://\S*\{year\}\S*\{quarter\}\S*$")]
    #: The form's codes of the holdings that are shares.
    asset_categories: frozenset[NonEmptyText] = Field(min_length=1)
    #: The registrants that must state an ISIN for a ticker before the broker is asked for it.
    min_filers: Annotated[int, Field(ge=2)]
    #: A data set whose quarter ended longer ago than this is not read.
    max_age_days: PositiveInt
    #: Universe shares that tell whether the broker's contract search reads ISINs at all.
    controls: list[NonEmptyText] = Field(min_length=1)


class LotWorkbookConfig(_LotList):
    """Hong Kong's: one workbook."""

    format: Literal["workbook"]
    sheet: NonEmptyText
    #: The row of the column names.
    header_row: PositiveInt

    @property
    def urls(self) -> tuple[str, ...]:
        return (self.url,)


class LotPricesConfig(_LotList):
    """Singapore's: the price list of its own site, in JSON, and the text file of ISINs."""

    format: Literal["prices"]
    isins_url: Url
    #: The name of the file's column of tickers, as ``code`` is the price list's.
    isins_code: NonEmptyText

    @property
    def urls(self) -> tuple[str, ...]:
        return (self.url, self.isins_url)


LotListConfig = Annotated[LotWorkbookConfig | LotPricesConfig, Field(discriminator="format")]


class EuropeanLineConfig(FrozenModel):
    """Where a line outside New York is listed: IBKR's symbol and exchange, and its currency."""

    name: NonEmptyText
    symbol: NonEmptyText
    exchange: NonEmptyText
    currency: CurrencyCode


class ReceiptConfig(FrozenModel):
    """A company's line outside its market, under its SEC ticker in New York or Yahoo's symbol in
    Europe: Yahoo's symbol of its home share (``None``: it has no other line) and how many of its
    ordinary shares one unit stands for."""

    home: NonEmptyText | None
    shares: Annotated[Decimal, Field(gt=0, allow_inf_nan=False)]


class ReceiptMarketConfig(FrozenModel):
    """The companies of one country with a line in New York or in Europe."""

    #: The currency their home shares are quoted in.
    currency: CurrencyCode
    #: Why the bot buys no home share there; ``None`` where it does.
    home_closed: NonEmptyText | None
    lines: dict[NonEmptyText, ReceiptConfig] = Field(min_length=1)


class PremiumConfig(FrozenModel):
    """What such a line costs above its home share, and when it is held against an idea."""

    #: The closes of each line averaged.
    sessions: PositiveInt
    #: The premium from which it is counted, and the share of it expected to go.
    counted_from: QuotedFraction
    fades: QuotedFraction
    #: A gap wider than this is read as another number of shares a unit, and the line is not used.
    implausible_from: QuotedFraction

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.counted_from >= self.implausible_from:
            raise ValueError("a premium is counted below the gap that is not believed")
        return self


class ReceiptsConfig(FrozenModel):
    """The lines in New York of companies whose home share the bot may not be able to buy."""

    #: The day the shares a unit stands for were read: a change of a line's shares since then
    #: leaves it out until they are read again.
    read_on: date
    premium: PremiumConfig
    #: By the company's country, as the funds' holdings files name it.
    countries: dict[CountryCode, ReceiptMarketConfig] = Field(min_length=1)
    #: Where those of them in Europe are listed, by Yahoo's symbol; the others are in New York.
    europe: dict[NonEmptyText, EuropeanLineConfig]

    @model_validator(mode="after")
    def _named_once(self) -> Self:
        names = [name for market in self.countries.values() for name in market.lines]
        twice = sorted({name for name in names if names.count(name) > 1})
        if twice:
            raise ValueError(f"a line in New York is named once: {', '.join(twice)}")
        unknown = sorted(set(self.europe) - set(names))
        if unknown:
            raise ValueError(f"europe names no line of countries: {', '.join(unknown)}")
        return self


class StockBarsConfig(FrozenModel):
    max_symbols_per_run: PositiveInt
    request_spacing_seconds: NonNegativeFloat
    first_read_days: PositiveInt
    max_empty_share: QuotedFraction
    timezone: TimeZoneName


class SicDivisionConfig(FrozenModel):
    """One SIC division: the two-digit major groups it spans."""

    code: Annotated[str, Field(pattern=r"^[A-Z]$")]
    name: NonEmptyText
    first: Annotated[int, Field(ge=0, le=99)]
    last: Annotated[int, Field(ge=0, le=99)]

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.first > self.last:
            raise ValueError(f"SIC division {self.code} ends before it starts")
        return self


class StockScreenConfig(FrozenModel):
    position_usd: QuotedAmount
    trend_months: PositiveInt
    skip_months: NonNegativeInt
    split_min_move: QuotedFraction
    sic_divisions: list[SicDivisionConfig] = Field(min_length=1)

    @model_validator(mode="after")
    def _coherent(self) -> Self:
        if self.skip_months >= self.trend_months:
            raise ValueError("skip_months must be fewer than trend_months")
        groups = [g for d in self.sic_divisions for g in range(d.first, d.last + 1)]
        if len(groups) != len(set(groups)):
            raise ValueError("SIC divisions overlap")
        return self

    def division(self, sic: int | None) -> SicDivisionConfig | None:
        """The division of a four-digit SIC code; ``None`` for none or an unmapped group."""
        if sic is None:
            return None
        group = sic // 100
        return next((d for d in self.sic_divisions if d.first <= group <= d.last), None)


class StocksConfig(FrozenModel):
    listings: StockListingsConfig
    fundamentals: StockFundamentalsConfig
    bars: StockBarsConfig
    screen: StockScreenConfig
    abroad: StocksAbroadConfig
    #: The exchanges where each share has its own board lot, and where they state it.
    lots: dict[NonEmptyText, LotListConfig]
    isins: StockIsinsConfig
    receipts: ReceiptsConfig


class PolymarketConfig(FrozenModel):
    gamma_url: Url
    curated_series: list[NonEmptyText]
    curated_events: list[NonEmptyText]
    discovery_tags: list[NonEmptyText]
    discovery_limit: PositiveInt
    min_discovery_liquidity: NonNegativeFloat


class KalshiConfig(FrozenModel):
    api_url: Url
    curated_series: list[NonEmptyText]
    max_markets_per_series: PositiveInt
    max_mid_spread: Annotated[float, Field(gt=0, le=1)]


class GdeltQueryConfig(FrozenModel):
    query: NonEmptyText
    theme: Identifier


class GdeltConfig(FrozenModel):
    doc_url: Url
    timespan: Annotated[str, Field(pattern=r"^[0-9]+[dhm]$")]
    request_spacing_seconds: NonNegativeFloat
    rate_limited_backoff_seconds: PositiveFloat
    rate_limited_retries: NonNegativeInt
    give_up_after_failed_queries: PositiveInt
    min_history_days: Annotated[int, Field(ge=2)]
    queries: dict[Identifier, GdeltQueryConfig] = Field(min_length=1)


class EventsConfig(FrozenModel):
    polymarket: PolymarketConfig
    kalshi: KalshiConfig
    velocity_hours: PositiveInt
    gdelt: GdeltConfig


class FeedConfig(FrozenModel):
    url: Url
    kind: FeedKind
    region: Identifier | None
    symbol: NonEmptyText | None
    #: The environment variable whose value is sent as the User-Agent (SEC's feeds); ``None``
    #: sends ``sources.user_agent``.
    user_agent_env: EnvName | None
    #: An EDGAR company feed lists filings, not their text: each new filing's press release (its
    #: first EX-99 exhibit, else its main document) is read as the item's summary.
    read_filing: bool

    @model_validator(mode="after")
    def _issuer_names_its_symbol(self) -> Self:
        if (self.kind == "issuer") != (self.symbol is not None):
            raise ValueError("an issuer's feed names its symbol; no other feed does")
        if self.read_filing and self.kind != "issuer":
            raise ValueError("only an issuer's filings feed reads its filings")
        return self


#: A term's valence on VADER's scale.
type Valence = Annotated[float, Field(ge=-4, le=4)]


class NewsConfig(FrozenModel):
    max_body_bytes: PositiveInt
    max_summary_chars: PositiveInt
    max_item_age_days: PositiveInt
    tone_lexicon: dict[Annotated[str, Field(pattern=r"^[a-z][a-z-]*$")], Valence]
    feeds: dict[Identifier, FeedConfig] = Field(min_length=1)


class HaltFeedConfig(FrozenModel):
    url: Url
    origin: NonEmptyText
    markets: dict[NonEmptyText, Mic] = Field(min_length=1)
    time_venue: Mic
    refresh_minutes: PositiveInt
    alert_after_failures: PositiveInt


class HaltsConfig(FrozenModel):
    nasdaq_trader: HaltFeedConfig


class CatalystConfig(FrozenModel):
    """One dated catalyst and the page that states its date."""

    kind: Identifier
    region: Identifier
    day: date
    source: Url


class EarningsConfig(FrozenModel):
    source: NonEmptyText
    refresh_days: PositiveInt
    horizon_days: PositiveInt
    past_reports: NonNegativeInt
    request_limit: PositiveInt


class CatalystsConfig(FrozenModel):
    events: list[CatalystConfig] = Field(min_length=1)
    earnings: EarningsConfig

    @model_validator(mode="after")
    def _unique(self) -> Self:
        keys = [(event.kind, event.day) for event in self.events]
        duplicated = sorted({f"{k} {d}" for k, d in keys if keys.count((k, d)) > 1})
        if duplicated:
            raise ValueError(f"catalysts list {', '.join(duplicated)} more than once")
        return self


class SourcesConfig(FrozenModel):
    """Every source besides IBKR, and what it serves."""

    user_agent: NonEmptyText
    consumers: ConsumersConfig
    providers: dict[Identifier, ProviderConfig] = Field(min_length=1)
    macro: MacroConfig
    positioning: PositioningConfig
    insiders: InsidersConfig
    filings: FilingsConfig
    stocks: StocksConfig
    events: EventsConfig
    news: NewsConfig
    halts: HaltsConfig
    catalysts: CatalystsConfig

    def provider(self, name: str) -> ProviderConfig:
        return self.providers[name]

    def built(self) -> dict[str, ProviderConfig]:
        return {name: p for name, p in self.providers.items() if p.status == "built"}

    def references(self) -> list[tuple[str, str]]:
        """Every consumer reference with where it is made."""
        found = [(r, f"providers.{n}") for n, p in self.providers.items() for r in p.consumers]
        found += [(r, f"macro.series {s.id}") for s in self.macro.series for r in s.consumers]
        found += [
            (r, f"positioning.contracts.{n}")
            for n, c in self.positioning.contracts.items()
            for r in c.consumers
        ]
        return found

    @model_validator(mode="after")
    def _references_resolve(self) -> Self:
        problems: list[str] = []
        for reference, where in self.references():
            problems += self.consumers.problems([reference], where)
        built = self.built()
        for series in self.macro.series:
            provider = built.get(series.source)
            if provider is None or provider.area != "macro":
                problems.append(
                    f"macro.series {series.id}: {series.source} is no built macro source"
                )
        credential = built["rss"].credential if "rss" in built else None
        for name, feed in self.news.feeds.items():
            if feed.user_agent_env is not None and feed.user_agent_env != credential:
                problems.append(
                    f"news.feeds.{name} sends {feed.user_agent_env}, which providers.rss does not "
                    "declare as its credential"
                )
        for area, name in (
            ("positioning", "cftc"),
            ("insiders", "sec_edgar"),
            ("events", "sec_filings"),
            ("stocks", "stock_listings"),
            ("stocks", "stock_fundamentals"),
            ("stocks", "stock_bars"),
            ("stocks", "stocks_abroad"),
            ("stocks", "stock_isins"),
            ("events", "polymarket"),
            ("events", "kalshi"),
            ("events", "gdelt"),
            ("news", "rss"),
            ("halts", "nasdaq_trader"),
            ("calendar", "earnings"),
        ):
            provider = built.get(name)
            if provider is None or provider.area != area:
                problems.append(f"providers.{name} must be a built {area} source")
        if problems:
            raise ValueError("; ".join(problems))
        return self
