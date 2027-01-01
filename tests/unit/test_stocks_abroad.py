"""The shares listed abroad: which the funds' holdings name, their accounts as Yahoo answers, and
their place in the stock screen, on the fact sheet and in an idea (DECISIONS D241).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import math
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from currency_rig import reading
from tests.support.stock_rig import AS_OF, seed_screen, weekdays
from thesis_rig import draft

from obliskiq.calendars.service import Calendars
from obliskiq.config import ObliskConfig
from obliskiq.data.candidates import CandidateCollector
from obliskiq.data.market.plumbing import Pacer
from obliskiq.data.stocks.abroad import shares_abroad
from obliskiq.data.stocks.accounts import AbroadCollector, parse_accounts
from obliskiq.data.stocks.bars import BarsCollector
from obliskiq.decision.thesis_intake import ThesisIntake, abroad_candidate, stock_candidate
from obliskiq.domain.enums import AssetClass
from obliskiq.domain.stocks import StockAccount, StockBar
from obliskiq.domain.universe import Holding, HoldingsFile
from obliskiq.errors import DataSourceError
from obliskiq.grid.facts import build_fact_sheet
from obliskiq.grid.stock_screen import ScreenLine, floor_passing, screen_summary, stock_screen
from obliskiq.llm.analyst import lines_for, taken_by
from obliskiq.quant.costs import CostBook, OrderTerms
from obliskiq.research.data import YAHOO_CURRENCY
from obliskiq.store import Store, repos
from obliskiq.store import sources as source_repo
from obliskiq.store import stocks as stocks_repo
from obliskiq.store import theses as thesis_repo
from obliskiq.store import universe as universe_repo
from obliskiq.store.worker import StoreWorker

HELD = datetime(2025, 10, 1, 22, 0, tzinfo=UTC)
NOW = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
YEAR_END = date(2025, 12, 31)
#: Ticker, IBKR exchange, currency, country, sector, name.
JAPAN = ("7203", "TSEJ", "JPY", "JP", "consumer_discretionary", "TOYOTA MOTOR CORP")
JAPAN_2 = ("6758", "TSEJ", "JPY", "JP", "consumer_discretionary", "SONY GROUP CORP")
GERMANY = ("SAP", "IBIS", "EUR", "DE", "technology", "SAP")
SWITZERLAND = ("NOVN", "EBS", "CHF", "CH", "healthcare", "NOVARTIS AG")
LONDON = ("SHEL", "LSE", "GBP", "GB", "energy", "SHELL PLC")


async def no_sleep(_seconds: float) -> None:
    return None


def hold(store: Store, *shares: tuple[str, ...], at: datetime = HELD, **changed: Any) -> None:
    """One fund's holdings file with ``shares``, held from ``at``."""
    lines = [
        Holding(
            fund_symbol="IEFA", as_of=at.date(), line=n, ticker=ticker, name=name,
            asset_class="Equity", issuer_sector=sector, sector=sector, location=country,
            country=country, exchange=exchange, ibkr_exchange=exchange, currency=currency,
            weight=0.01, candidate_key=f"{country}:{name}",
        ).model_copy(update=changed)
        for n, (ticker, exchange, currency, country, sector, name) in enumerate(shares)
    ]  # fmt: skip
    file = HoldingsFile(
        fund_symbol="IEFA", as_of=at.date(), issuer="iShares", url="https://example.invalid/f.csv",
        downloaded_at=at, content_sha256="0" * 64, rows=len(lines),
    )  # fmt: skip
    universe_repo.save_holdings(store, file, lines)


def bars(store: Store, symbol: str, close: float, volume: float, change: float = 0.001) -> None:
    days = weekdays(date(2025, 10, 1), AS_OF - timedelta(days=1))
    stocks_repo.save_bars(
        store,
        [
            StockBar(
                symbol=symbol, session=day, close=close, volume=volume,
                change=None if n == 0 else change, known_at=HELD,
            )
            for n, day in enumerate(days)
        ],
    )  # fmt: skip


def account(symbol: str, name: str, value: float, **changed: Any) -> StockAccount:
    return StockAccount(
        symbol=symbol, input=name, period_end=YEAR_END, currency="JPY", value=value, known_at=HELD
    ).model_copy(update=changed)


def accounts(store: Store, symbol: str, currency: str, **values: float) -> None:
    stated = {"net_income": 50.0, "shares": 10.0, "gross_profit": 40.0, "assets": 100.0} | values
    stocks_repo.save_accounts(
        store, [account(symbol, name, value, currency=currency) for name, value in stated.items()]
    )


@pytest.fixture
def world(store: Store) -> Store:
    """The US names of the screen's rig, and one share in Tokyo, one in Frankfurt."""
    seed_screen(store)
    repos.upsert_macro(
        store,
        [
            reading(series, value, on=date(2026, 11, 13))
            for series, value in (("EURUSD", 1.0), ("EURJPY", 100.0))
        ],
    )
    hold(store, JAPAN, GERMANY)
    bars(store, "7203.T", 500.0, 10_000_000.0)
    bars(store, "SAP.DE", 50.0, 1_000_000.0)
    accounts(store, "7203.T", "JPY")
    accounts(store, "SAP.DE", "EUR")
    return store


def line_of(store: Store, settings: ObliskConfig, symbol: str) -> ScreenLine | None:
    screen = stock_screen(store, settings, as_of=AS_OF)
    return next((line for line in screen.lines if line.ticker == symbol), None)


# ── which shares ──


def test_the_shares_abroad_are_the_holdings_on_the_covered_exchanges(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    hold(store, JAPAN, GERMANY, LONDON, ("AAPL", "NASDAQ", "USD", "US", "technology", "APPLE"))
    found = shares_abroad(store, shipped_settings, as_of=AS_OF)
    assert set(found) == {"7203.T", "SAP.DE", "SHEL.L"}  # Apple is the SEC's
    toyota = found["7203.T"]
    assert (toyota.ticker, toyota.exchange, toyota.venue) == ("7203", "TSEJ", "XTKS")
    assert (toyota.currency, toyota.country) == ("JPY", "JP")
    # Nothing was held the day before the download.
    assert shares_abroad(store, shipped_settings, as_of=HELD.date() - timedelta(days=1)) == {}


@pytest.mark.parametrize(
    "changed",
    [{"sector": None}, {"country": None}, {"currency": "USD"}, {"candidate_key": None}],
)
def test_a_line_that_is_not_mapped_is_left_out(
    store: Store, shipped_settings: ObliskConfig, changed: dict[str, None]
) -> None:
    hold(store, JAPAN, **changed)
    assert shares_abroad(store, shipped_settings, as_of=AS_OF) == {}


def test_a_share_in_a_currency_no_pair_converts_is_left_out(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    hold(store, JAPAN, GERMANY)
    execution = shipped_settings.execution
    dollars = [pair for pair in execution.currency.pairs if pair.quote == "USD"]
    currency = execution.currency.model_copy(update={"pairs": dollars})
    settings = shipped_settings.model_copy(
        update={"execution": execution.model_copy(update={"currency": currency})}
    )
    assert set(shares_abroad(store, settings, as_of=AS_OF)) == {"SAP.DE"}


@pytest.mark.parametrize(
    ("exchange", "message"),
    [
        ("ATLANTIS", "is not in ibkr_exchanges"),
        ("CBOE", "has no Yahoo suffix"),
    ],
)
def test_an_exchange_that_cannot_be_read_is_refused(
    shipped_settings: ObliskConfig, exchange: str, message: str
) -> None:
    sources = shipped_settings.sources
    abroad = sources.stocks.abroad.model_copy(update={"exchanges": [exchange]})
    stocks = sources.stocks.model_copy(update={"abroad": abroad})
    settings = shipped_settings.model_copy(
        update={"sources": sources.model_copy(update={"stocks": stocks})}
    )
    assert any(message in problem for problem in settings._abroad_problems())
    assert shipped_settings._abroad_problems() == []


def test_a_market_the_screen_reads_can_be_bought_in_whole(
    shipped_settings: ObliskConfig, calendars: Calendars
) -> None:
    """Hours, settlement, currency and commission: an exchange lacking one would be searched and
    never traded."""
    settings = shipped_settings
    book = CostBook.from_config(settings)
    pairs = settings.execution.currency.pairs
    payable = {settings.account.base_currency, *(pair.quote for pair in pairs)}
    for exchange in settings.sources.stocks.abroad.exchanges:
        mic = calendars.venue_for_ibkr(exchange)
        venue = settings.venues[mic]
        assert venue.settlement_sessions is not None, exchange
        currency = venue.currencies[0]
        assert currency in payable, exchange
        order = OrderTerms(mic, AssetClass.STOCK, currency, Decimal(10), Decimal(1000))
        assert book.commission(order).amount is not None, exchange


# ── the accounts ──


def answer(**series: list[Any]) -> dict[str, Any]:
    """Yahoo's timeseries answer with a value per (day, amount)."""
    return {
        "timeseries": {
            "result": [
                {
                    "meta": {"symbol": ["7203.T"], "type": [name]},
                    name: [
                        None
                        if point is None
                        else {
                            "asOfDate": point[0],
                            "currencyCode": "JPY",
                            "reportedValue": {"raw": point[1]},
                        }
                        for point in points
                    ],
                }
                for name, points in series.items()
            ]
        }
    }


FULL = answer(
    annualNetIncomeCommonStockholders=[None, ("2025-12-31", 50)],
    annualOrdinarySharesNumber=[("2025-12-31", 10)],
    annualSomethingElse=[("2025-12-31", 1)],
)


def test_yahoos_accounts_are_read_by_the_series_configured(shipped_settings: ObliskConfig) -> None:
    series = shipped_settings.sources.stocks.abroad.inputs
    found = parse_accounts(FULL, symbol="7203.T", series=series, known_at=NOW)
    assert [(a.input, a.period_end, a.value, a.currency) for a in found] == [
        ("net_income", YEAR_END, 50.0, "JPY"),
        ("shares", YEAR_END, 10.0, "JPY"),
    ]
    empty = {"timeseries": {"result": [{"meta": {"type": ["annualTotalAssets"]}}]}}
    assert parse_accounts(empty, symbol="X", series=series, known_at=NOW) == []
    for other in ({}, {"timeseries": {"result": [{"meta": {}}]}}, "<html>"):
        with pytest.raises(DataSourceError, match="not as expected"):
            parse_accounts(other, symbol="X", series=series, known_at=NOW)


def test_a_value_read_later_is_a_new_record_and_an_equal_one_is_none(store: Store) -> None:
    first = account("7203.T", "shares", 10.0)
    assert stocks_repo.save_accounts(store, [first]) == 1
    later = first.model_copy(update={"known_at": NOW})
    assert stocks_repo.save_accounts(store, [later]) == 0
    assert stocks_repo.save_accounts(store, [later.model_copy(update={"value": 50.0})]) == 1
    assert [a.value for a in stocks_repo.accounts(store, as_of=AS_OF)] == [50.0]
    before = stocks_repo.accounts(store, as_of=NOW.date() - timedelta(days=1))
    assert [a.value for a in before] == [10.0]


class Yahoo:
    """Answers per symbol: a body, or an error to raise."""

    def __init__(self, answers: Mapping[str, Any]) -> None:
        self.answers = answers
        self.asked: list[str] = []

    def __call__(self, url: str, params: Mapping[str, str]) -> Any:
        symbol = params["symbol"]
        assert url.endswith(f"/{symbol}")
        assert int(params["period1"]) < int(params["period2"])
        self.asked.append(symbol)
        found = self.answers[symbol]
        if isinstance(found, Exception):
            raise found
        return found


def collector(
    settings: ObliskConfig, worker: StoreWorker, yahoo: Yahoo, now: datetime = NOW
) -> AbroadCollector:
    async def down(_url: str) -> bytes:
        raise DataSourceError("no file today")

    return AbroadCollector(
        settings,
        holdings=CandidateCollector(
            settings, fetch=down, scanner=None, worker=worker,
            pacer=Pacer(settings.collectors, no_sleep), now=lambda: now,
        ),
        fetch=yahoo, download=down, worker=worker, sleep=no_sleep, now=lambda: now,
    )  # fmt: skip


EMPTY = {"timeseries": {"result": []}}


async def test_a_run_reads_the_names_held_and_not_again_until_they_are_due(
    store: Store, store_worker: StoreWorker, shipped_settings: ObliskConfig
) -> None:
    tokyo = [(str(1000 + n), *JAPAN[1:5], f"COMPANY {n}") for n in range(9)]
    hold(store, *tokyo)
    symbols = [f"{ticker}.T" for ticker, *_ in tokyo]
    yahoo = Yahoo({**dict.fromkeys(symbols, FULL), symbols[3]: EMPTY})
    dry = await collector(shipped_settings, store_worker, yahoo).run(dry_run=True)
    assert dry.rows == 16
    assert stocks_repo.accounts(store, as_of=AS_OF) == ()
    ran = await collector(shipped_settings, store_worker, yahoo).run()
    # The holdings files that failed are named; the ones held still say what is listed.
    assert ran.status == "partial"
    assert ran.notes == {"abroad": 9, "asked": 9, "empty": 1}
    unresolved = next(o for o in ran.outcomes if o.target == symbols[3])
    assert unresolved.detail == {"status": "unresolved"}
    assert len(stocks_repo.accounts(store, as_of=AS_OF)) == 16
    yahoo.asked.clear()
    await collector(shipped_settings, store_worker, yahoo, NOW + timedelta(days=1)).run()
    assert yahoo.asked == []
    await collector(shipped_settings, store_worker, yahoo, NOW + timedelta(days=30)).run()
    assert yahoo.asked == symbols


async def test_a_refused_name_is_asked_again_and_a_throttled_run_stops(
    store: Store, store_worker: StoreWorker, shipped_settings: ObliskConfig
) -> None:
    tokyo = [(str(1000 + n), *JAPAN[1:5], f"COMPANY {n}") for n in range(10)]
    hold(store, *tokyo)
    symbols = [f"{ticker}.T" for ticker, *_ in tokyo]
    refused = DataSourceError("Yahoo answered HTTP 429")
    one = Yahoo({**dict.fromkeys(symbols, FULL), symbols[0]: refused})
    ran = await collector(shipped_settings, store_worker, one).run()
    assert "HTTP 429" in next(o for o in ran.outcomes if o.target == symbols[0]).reason
    down = Yahoo(dict.fromkeys(symbols, refused))
    again = await collector(shipped_settings, store_worker, down).run()
    assert down.asked == [symbols[0]]  # the others were read
    assert again.status == "error"
    assert again.run_failure.startswith("throttled: 1 names refused and 0 empty")
    # A run most of whose names are refused stops at once and records nothing about them.
    down = Yahoo(dict.fromkeys(symbols, refused))
    much_later = NOW + timedelta(days=60)
    await collector(shipped_settings, store_worker, down, much_later).run()
    assert len(down.asked) == 3
    attempts = source_repo.target_attempts(store, "stocks_abroad", "accounts:")
    assert max(attempts.values()) == NOW


async def test_the_bars_of_the_shares_abroad_are_read_with_the_listed_names(
    store: Store, store_worker: StoreWorker, shipped_settings: ObliskConfig
) -> None:
    seed_screen(store)
    hold(store, JAPAN)
    asked: list[str] = []

    def history(symbol: str, start: date, end: date) -> Any:
        asked.append(symbol)
        raise RuntimeError("down")

    retry = shipped_settings.collectors.retry.model_copy(update={"target_retries": 0})
    collectors = shipped_settings.collectors.model_copy(update={"retry": retry})
    settings = shipped_settings.model_copy(update={"collectors": collectors})
    await BarsCollector(
        settings, history=history, worker=store_worker, pacer=Pacer(collectors, no_sleep),
        sleep=no_sleep, now=lambda: NOW + timedelta(days=1),
    ).run()  # fmt: skip
    assert "7203.T" in asked
    assert "AAA" in asked


# ── a share Yahoo quotes in pence (DECISIONS D250) ──


class Frame:
    """What ``yfinance_history`` hands over: the rows, and the unit on ``attrs``."""

    def __init__(self, closes: Mapping[date, float], unit: str | None) -> None:
        self._closes = closes
        self.attrs = {YAHOO_CURRENCY: unit}

    def iterrows(self) -> list[tuple[datetime, dict[str, float]]]:
        return [
            (
                datetime(day.year, day.month, day.day, tzinfo=UTC),
                {"Close": close, "Adj Close": close * 0.9, "Dividends": 0.0, "Stock Splits": 0.0,
                 "Volume": 1000.0},
            )
            for day, close in self._closes.items()
        ]  # fmt: skip


SHELL_DAYS = weekdays(date(2026, 11, 2), date(2026, 11, 13))


async def read_london(
    settings: ObliskConfig,
    worker: StoreWorker,
    closes: Mapping[date, float],
    unit: str | None = "GBp",
    *,
    now: datetime = NOW,
) -> Any:
    """One run of the bars collector in which Yahoo answers ``closes`` for Shell."""

    def history(symbol: str, start: date, end: date) -> Any:
        assert symbol == "SHEL.L" or symbol.isalpha()
        return Frame({d: c for d, c in closes.items() if start <= d <= end}, unit)

    ran = await BarsCollector(
        settings, history=history, worker=worker, pacer=Pacer(settings.collectors, no_sleep),
        sleep=no_sleep, now=lambda: now,
    ).run()  # fmt: skip
    return next(o for o in ran.outcomes if o.target == "SHEL.L")


@pytest.mark.parametrize("unit", ["JPY", None])
async def test_a_share_yahoo_quotes_whole_is_stored_as_served(
    store: Store, store_worker: StoreWorker, shipped_settings: ObliskConfig, unit: str | None
) -> None:
    """A currency with no fraction at Yahoo needs no unit stated; an empty answer stays one."""
    seed_screen(store)
    hold(store, JAPAN, LONDON)

    def history(symbol: str, start: date, end: date) -> Any:
        if symbol == "SHEL.L":
            return Frame({}, None)
        return Frame({d: 2500.0 for d in SHELL_DAYS if start <= d <= end}, unit)

    ran = await BarsCollector(
        shipped_settings, history=history, worker=store_worker,
        pacer=Pacer(shipped_settings.collectors, no_sleep), sleep=no_sleep, now=lambda: NOW,
    ).run()  # fmt: skip
    toyota = [bar.close for bar in stocks_repo.bars_of(store, "7203.T", as_of=AS_OF)]
    assert set(toyota) == {2500.0}
    assert ran.notes["empty"] == 1


@pytest.fixture
def london(store: Store) -> Store:
    seed_screen(store)
    hold(store, LONDON)
    return store


def shell(store: Store, as_of: date = AS_OF) -> list[float]:
    return [bar.close for bar in stocks_repo.bars_of(store, "SHEL.L", as_of=as_of)]


async def test_a_london_share_is_stored_in_pounds(
    london: Store, store_worker: StoreWorker, shipped_settings: ObliskConfig
) -> None:
    outcome = await read_london(
        shipped_settings, store_worker, {d: 2500.0 + n for n, d in enumerate(SHELL_DAYS)}
    )
    assert outcome.rows == 10
    assert shell(london) == pytest.approx([25.0 + n / 100 for n in range(10)])
    held = stocks_repo.bars_of(london, "SHEL.L", as_of=AS_OF)
    assert held[1].change == pytest.approx(2501 / 2500 - 1)
    # The next run's answer starts at the session held, and goes on in the same unit.
    later = NOW + timedelta(days=1)
    monday, tuesday = date(2026, 11, 16), date(2026, 11, 17)
    await read_london(
        shipped_settings,
        store_worker,
        {SHELL_DAYS[-1]: 2509.0, monday: 2520.0, tuesday: 2530.0},
        now=later,
    )
    assert shell(london, later.date())[-2:] == pytest.approx([25.2, 25.3])


async def test_sessions_yahoo_served_in_pounds_are_left_out_of_a_history_in_pence(
    london: Store, store_worker: StoreWorker, shipped_settings: ObliskConfig
) -> None:
    """ROSE.L from 18 to 24 February 2026: 3.28 between sessions at 328."""
    closes = dict.fromkeys(SHELL_DAYS, 328.0) | dict.fromkeys(SHELL_DAYS[3:6], 3.28)
    outcome = await read_london(shipped_settings, store_worker, closes)
    assert outcome.rows == 7
    bars = stocks_repo.bars_of(london, "SHEL.L", as_of=AS_OF)
    assert {bar.close for bar in bars} == {3.28}
    assert {bar.change for bar in bars[1:]} == {0.0}


@pytest.mark.parametrize(
    ("unit", "closes", "why"),
    [
        (None, dict.fromkeys(SHELL_DAYS, 2500.0), "does not say the unit"),
        ("USD", dict.fromkeys(SHELL_DAYS, 33.0), "in USD, and it is held as GBP"),
        ("ILA", dict.fromkeys(SHELL_DAYS, 2500.0), "in ILA, and it is held as GBP"),
        (
            "GBp",
            dict.fromkeys(SHELL_DAYS[:5], 25.0) | dict.fromkeys(SHELL_DAYS[5:], 2500.0),
            "mixes two units",
        ),
    ],
)
async def test_a_history_whose_unit_cannot_be_told_is_not_stored(
    london: Store,
    store_worker: StoreWorker,
    shipped_settings: ObliskConfig,
    unit: str | None,
    closes: dict[date, float],
    why: str,
) -> None:
    outcome = await read_london(shipped_settings, store_worker, closes, unit)
    assert outcome.detail == {"status": "unresolved"}
    assert why in outcome.reason
    assert shell(london) == []


async def test_a_unit_that_changes_after_the_last_read_stores_nothing_until_it_is_told(
    london: Store, store_worker: StoreWorker, shipped_settings: ObliskConfig
) -> None:
    friday, monday, tuesday = SHELL_DAYS[-1], date(2026, 11, 16), date(2026, 11, 17)
    await read_london(shipped_settings, store_worker, dict.fromkeys(SHELL_DAYS, 2500.0))
    later = NOW + timedelta(days=1)
    # The new session alone came in pounds: it is left out.
    slipped = {friday: 2500.0, monday: 25.1, tuesday: 2510.0}
    await read_london(shipped_settings, store_worker, slipped, now=later)
    assert shell(london, later.date())[-2:] == pytest.approx([25.0, 25.1])
    # The whole answer did, the session held too: nothing says how to read it.
    after = later + timedelta(days=1)
    wednesday = date(2026, 11, 18)
    outcome = await read_london(
        shipped_settings, store_worker, {tuesday: 25.1, wednesday: 25.2}, now=after
    )
    assert "where 25.1 is held: its unit has changed" in outcome.reason
    missing = await read_london(shipped_settings, store_worker, {wednesday: 2520.0}, now=after)
    assert "serves nothing for SHEL.L on 2026-11-17" in missing.reason
    assert shell(london, after.date())[-1] == pytest.approx(25.1)


def test_a_nordic_share_class_is_asked_of_ibkr_with_its_dot(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    hold(store, ("VOLV B", "SFB", "SEK", "SE", "industrials", "VOLVO CLASS B"), LONDON)
    found = shares_abroad(store, shipped_settings, as_of=AS_OF)
    volvo = found["VOLV-B.ST"]
    assert (volvo.venue, volvo.currency) == ("XSTO", "SEK")
    (listing,) = abroad_candidate(volvo).listings
    assert listing == ("VOLV.B", "SFB", "SEK")


# ── the screen ──


def test_shares_abroad_are_ranked_in_one_list_each_among_its_own_currency(
    world: Store, shipped_settings: ObliskConfig
) -> None:
    screen = stock_screen(world, shipped_settings, as_of=AS_OF)
    assert (screen.listed, screen.passing, screen.lacking) == (7, 6, 1)
    assert [(c.currency, c.listed, c.passing, c.ranked) for c in screen.abroad] == [
        ("EUR", 1, 1, 1),
        ("JPY", 1, 1, 1),
    ]
    toyota = line_of(world, shipped_settings, "7203.T")
    assert toyota is not None
    assert (toyota.currency, toyota.division) == ("JPY", "consumer_discretionary")
    assert toyota.earnings_yield == pytest.approx(5.0 / 500.0)
    assert toyota.gross_profitability == pytest.approx(0.4)
    assert toyota.score == pytest.approx(0.5)  # alone in its currency: the middle, not the top
    assert "ranked abroad: EUR 1 of 1, JPY 1 of 1" in screen_summary(
        world, shipped_settings, as_of=AS_OF
    )
    # The SEC's events stay with the SEC's companies.
    assert set(floor_passing(world, shipped_settings, as_of=AS_OF)) == {1, 2, 3, 4}


def test_the_us_names_keep_their_order_beside_the_shares_abroad(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    seed_screen(store)
    alone = stock_screen(store, shipped_settings, as_of=AS_OF)
    assert alone.abroad == ()
    hold(store, GERMANY)
    bars(store, "SAP.DE", 50.0, 1_000_000.0)
    accounts(store, "SAP.DE", "EUR")
    repos.upsert_macro(store, [reading("EURUSD", 1.0, on=date(2026, 11, 13))])
    both = stock_screen(store, shipped_settings, as_of=AS_OF)
    us = [(line.ticker, line.score) for line in both.lines if line.currency == "USD"]
    assert us == [(line.ticker, line.score) for line in alone.lines]
    assert len(both.lines) == len(alone.lines) + 1


def test_the_earnings_are_turned_into_the_currency_of_the_quote(
    world: Store, shipped_settings: ObliskConfig
) -> None:
    dollars = [
        account("7203.T", name, value, currency="USD", known_at=NOW - timedelta(days=5))
        for name, value in (("net_income", 0.5), ("shares", 10.0))
    ]
    stocks_repo.save_accounts(world, dollars)
    toyota = line_of(world, shipped_settings, "7203.T")
    assert toyota is not None
    assert toyota.earnings_yield == pytest.approx(0.05 * 100.0 / 500.0)


@pytest.mark.parametrize(
    ("name", "changed"),
    [
        ("net_income", {"currency": "TRY"}),  # no rate is held
        ("net_income", {"period_end": date(2026, 3, 31)}),  # another year than the shares'
        ("shares", {"value": 0.0}),
        ("newest_shares", {"value": 50.0, "period_end": date(2026, 9, 30)}),  # a split in between
        ("newest_shares", {"value": 0.0}),
        ("assets", {"currency": "USD"}),  # not the gross profit's
        ("assets", {"value": 0.0}),
    ],
)
def test_accounts_that_do_not_fit_leave_the_name_unranked(
    world: Store, shipped_settings: ObliskConfig, name: str, changed: dict[str, Any]
) -> None:
    held = {"net_income": 50.0, "assets": 100.0, "newest_shares": 10.0}.get(name, 10.0)
    fact = account("7203.T", name, held, known_at=NOW - timedelta(days=5))
    stocks_repo.save_accounts(world, [fact.model_copy(update=changed)])
    assert line_of(world, shipped_settings, "7203.T") is None
    assert line_of(world, shipped_settings, "SAP.DE") is not None


def test_a_split_abroad_leaves_the_name_unranked_until_its_next_report(
    world: Store, shipped_settings: ObliskConfig
) -> None:
    with world.transaction():
        world.execute("DROP TRIGGER stock_bars_no_update")
        world.execute(
            "UPDATE stock_bars SET close = close / 5, volume = volume * 5 "
            "WHERE symbol = '7203.T' AND session >= '2026-10-01'"
        )
    assert line_of(world, shipped_settings, "7203.T") is None
    reported = {"period_end": date(2026, 10, 31), "known_at": NOW - timedelta(days=5)}
    restated = {"known_at": NOW - timedelta(days=5)}
    stocks_repo.save_accounts(
        world,
        [
            account("7203.T", "shares", 50.0, **restated),
            account("7203.T", "newest_shares", 50.0, **reported),
        ],
    )
    toyota = line_of(world, shipped_settings, "7203.T")
    assert toyota is not None
    assert toyota.earnings_yield == pytest.approx(1.0 / 100.0)


def test_the_floors_abroad_count_the_rate_the_lot_and_the_commission(
    world: Store, shipped_settings: ObliskConfig
) -> None:
    hold(world, JAPAN, JAPAN_2, SWITZERLAND, at=HELD + timedelta(days=1))
    bars(world, "6758.T", 5_000.0, 10_000_000.0)  # a lot of 100 costs more than the position
    bars(world, "NOVN.SW", 100.0, 10_000_000.0)  # no rate of the franc is held
    screen = stock_screen(world, shipped_settings, as_of=AS_OF)
    assert [(c.currency, c.listed, c.passing) for c in screen.abroad] == [
        ("CHF", 1, 0),
        ("JPY", 2, 1),
    ]


def test_a_company_ranked_in_the_us_is_not_ranked_abroad_again(
    world: Store, shipped_settings: ObliskConfig
) -> None:
    listed_twice = ("AAAX", *GERMANY[1:5], "AAA CORP")
    hold(world, listed_twice, GERMANY, at=HELD + timedelta(days=1))
    bars(world, "AAAX.DE", 50.0, 1_000_000.0)
    accounts(world, "AAAX.DE", "EUR")
    tickers = [line.ticker for line in stock_screen(world, shipped_settings, as_of=AS_OF).lines]
    assert "AAA" in tickers
    assert "SAP.DE" in tickers
    assert "AAAX.DE" not in tickers


def test_what_is_read_after_the_day_changes_nothing(
    world: Store, shipped_settings: ObliskConfig
) -> None:
    before = stock_screen(world, shipped_settings, as_of=AS_OF)
    after = datetime(2026, 11, 18, 1, 0, tzinfo=UTC)
    hold(world, JAPAN_2, at=after)
    stocks_repo.save_accounts(world, [account("7203.T", "net_income", 5_000.0, known_at=after)])
    repos.upsert_macro(world, [reading("EURJPY", 900.0, on=after.date())])
    assert stock_screen(world, shipped_settings, as_of=AS_OF) == before


# ── the sheet and the idea ──


def test_the_sheet_names_a_share_abroad_with_its_currency_and_close(
    world: Store, shipped_settings: ObliskConfig
) -> None:
    sheet = build_fact_sheet(world, shipped_settings, as_of=AS_OF)
    assert math.isclose(sheet.stock_closes["7203.T"], 500.0)
    texts = [line.text for line in sheet.lines if line.section == "stock_screen"]
    assert any("Ranked of listed: EUR 1 of 1, JPY 1 of 1" in text for text in texts)
    (toyota,) = [text for text in texts if " 7203.T " in text]
    assert "(TOYOTA MOTOR CORP, consumer_discretionary, quoted in JPY): close 500" in toyota
    # A ticker of its own is another share than the same letters on an exchange abroad.
    assert lines_for(sheet, "7203", (), ()).lines == ()
    assert len(lines_for(sheet, "7203.T", (), ()).lines) == 1


async def test_an_idea_on_a_share_abroad_asks_for_that_listing_and_takes_its_isin(
    world: Store, store_worker: StoreWorker, shipped_settings: ObliskConfig
) -> None:
    intake = ThesisIntake(shipped_settings, worker=store_worker, now=lambda: NOW)
    asked = draft(symbol=None, listing="7203.t", horizon=date(2027, 6, 30))
    idea = await intake.submit(asked, actor="test")
    assert not isinstance(idea, list), idea
    share = idea.instrument
    assert (share.symbol, share.candidate_key) == ("7203", "abroad:7203.T")
    assert (share.sector, share.country, share.isin) == ("consumer_discretionary", "JP", None)
    assert share.sec_cik is None
    candidate = stock_candidate(shipped_settings, world, share, as_of=AS_OF)
    assert not isinstance(candidate, str)
    assert [tuple(q) for q in candidate.listings] == [("7203", "TSEJ", "JPY")]
    # Pinned, it carries IBKR's symbol and the sheet still knows it by Yahoo's.
    pinned = thesis_repo.pin_instrument(
        world, idea.thesis_id, conid=4001, symbol="7203", listing_exchange="TSEJ", currency="JPY",
        at=NOW, actor="t",
    )  # fmt: skip
    assert taken_by([pinned]) == {"7203.T": "open thesis T1"}
    given = await intake.give_isin(idea.thesis_id, "JP3633400001", actor="owner")
    assert not isinstance(given, str), given
    assert given.instrument.isin == "JP3633400001"
    gone = stock_candidate(shipped_settings, world, share, as_of=HELD.date() - timedelta(days=1))
    assert gone == "no fund's holdings name 7203.T any more"
