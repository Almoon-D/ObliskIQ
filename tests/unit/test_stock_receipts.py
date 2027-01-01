"""Companies with a line in New York and Hong Kong's board lots (DECISIONS D244): the exchange's
list, the premium over the home share, which line the screen ranks and what the command prints.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import functools
import io
import json
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from currency_rig import reading
from tests.support.stock_rig import AS_OF, seed_screen, weekdays
from tests.unit.test_research_xlsx import row, workbook
from tests.unit.test_stocks_abroad import (
    FULL,
    HELD,
    JAPAN,
    NOW,
    Yahoo,
    accounts,
    bars,
    collector,
    hold,
    no_sleep,
)
from thesis_rig import draft

from obliskiq.cli.app import EXIT_INVALID, EXIT_OK, run
from obliskiq.config import ObliskConfig
from obliskiq.config.schema_sources import (
    LotPricesConfig,
    LotWorkbookConfig,
    PremiumConfig,
    ReceiptsConfig,
)
from obliskiq.data.candidates import CandidateCollector
from obliskiq.data.market.plumbing import Collection, Pacer
from obliskiq.data.market.universe import _seed_candidates
from obliskiq.data.stocks.abroad import shares_abroad
from obliskiq.data.stocks.accounts import AbroadCollector
from obliskiq.data.stocks.bars import BarsCollector
from obliskiq.data.stocks.lots import parse_lots
from obliskiq.data.stocks.receipts import receipt, receipts
from obliskiq.decision.thesis_intake import ThesisIntake, abroad_candidate, listing_candidate
from obliskiq.domain.stocks import BoardLot, StockListing
from obliskiq.domain.universe import CandidateResolution
from obliskiq.engines.fx.premium import Premiums
from obliskiq.engines.fx.rates import BaseRates
from obliskiq.errors import DataSourceError
from obliskiq.grid.facts import build_fact_sheet
from obliskiq.grid.stock_screen import ScreenLine, StockScreen, screen_summary, stock_screen
from obliskiq.store import Store, open_database, repos
from obliskiq.store import stocks as stocks_repo
from obliskiq.store import theses as thesis_repo
from obliskiq.store import universe as universe_repo
from obliskiq.store.worker import StoreWorker

D = Decimal
DAY = date(2026, 11, 13)
ALIBABA = ("9988", "SEHK", "HKD", "CN", "consumer_discretionary", "ALIBABA GROUP HOLDING")
TENCENT = ("700", "SEHK", "HKD", "CN", "communication", "TENCENT HOLDINGS")
TSMC = ("2330", "TWSE", "TWD", "TW", "technology", "TAIWAN SEMICONDUCTOR MANUFACTURING")
PINDUODUO = ("PDD", "NASDAQ", "USD", "CN", "consumer_discretionary", "PDD HOLDINGS ADS")


def lot(ticker: str, units: int, isin: str = "KYG017191142", at: datetime = HELD) -> BoardLot:
    return BoardLot(exchange="SEHK", ticker=ticker, lot=units, isin=isin, known_at=at)


def listed(store: Store, *tickers: str, later: int = 1) -> None:
    """The names held and these, from a snapshot ``later`` seconds after the screen's rig."""
    held = stocks_repo.listed(store, stocks_repo.snapshot_as_of(store, as_of=AS_OF))  # type: ignore[arg-type]
    lines = [
        StockListing(cik=100 * later + n, ticker=t, name=f"{t} ADR", exchange="NYSE", venue="XNYS")
        for n, t in enumerate(tickers)
    ]
    stocks_repo.save_snapshot(
        store, [*held, *lines], known_at=HELD + timedelta(seconds=later), content_sha256="1" * 64
    )


@pytest.fixture
def world(store: Store) -> Store:
    """Alibaba in New York and Hong Kong, TSMC and Pinduoduo in New York, Tencent in Hong Kong:
    eight Hong Kong dollars or ten Taiwanese to the US dollar."""
    seed_screen(store)
    rates = (("EURUSD", 1.0), ("EURHKD", 8.0), ("DEXTAUS", 10.0))
    repos.upsert_macro(store, [reading(series, value, on=DAY) for series, value in rates])
    hold(store, ALIBABA, TENCENT, TSMC, PINDUODUO)
    stocks_repo.save_board_lots(store, [lot("9988", 100), lot("700", 100, isin="KYG875721634")])
    listed(store, "BABA", "TSM", "PDD")
    for symbol, close in (("BABA", 100.0), ("TSM", 110.0), ("PDD", 100.0)):
        bars(store, symbol, close, 5_000_000.0)
    bars(store, "9988.HK", 100.0, 50_000_000.0)
    bars(store, "0700.HK", 80.0, 50_000_000.0)
    bars(store, "2330.TW", 200.0, 50_000_000.0)
    accounts(store, "9988.HK", "HKD")
    accounts(store, "0700.HK", "HKD")
    accounts(store, "2330.TW", "TWD")
    accounts(store, "PDD", "USD", net_income=10.0)
    return store


def line_of(screen: StockScreen, symbol: str) -> ScreenLine | None:
    return next((line for line in screen.lines if line.ticker == symbol), None)


def configured(settings: ObliskConfig, **changed: Any) -> ObliskConfig:
    """The settings with other values under ``sources.stocks``."""
    sources = settings.sources
    stocks = sources.stocks.model_copy(update=changed)
    return settings.model_copy(update={"sources": sources.model_copy(update={"stocks": stocks})})


# ── the exchange's list of lots ──


def book(*rows: tuple[str, ...], header: tuple[str, ...] | None = None) -> bytes:
    """A workbook as HKEX lays its list out: the names of the columns in the third row."""
    names = header or ("Stock Code", "Name", "Category", "Board Lot", "ISIN")
    lines = [
        row(
            number,
            *(
                f'<c r="{"ABCDE"[n]}{number}" t="inlineStr"><is><t>{text}</t></is></c>'
                for n, text in enumerate(cells)
            ),
        )
        for number, cells in enumerate((("List of Securities",), ("Updated",), names, *rows), 1)
    ]
    return workbook("".join(lines))


@pytest.fixture
def lots_config(shipped_settings: ObliskConfig) -> LotWorkbookConfig:
    config = shipped_settings.sources.stocks.lots["SEHK"]
    assert isinstance(config, LotWorkbookConfig)
    return config.model_copy(update={"sheet": "Data", "min_shares": 2})


CKH = ("00001", "CKH HOLDINGS", "Equity", "500", "KYG217651051")
GAS = ("00003", "HK &amp; CHINA GAS", "Equity", "1,000", "HK0003000038")
LINK = ("00823", "LINK REIT", "Real Estate Investment Trusts", "100", "HK0823032773")
WARRANT = ("10001", "A WARRANT", "Derivative Warrants", "", "")


def test_the_lots_of_every_share_are_read_from_the_exchanges_list(
    lots_config: LotWorkbookConfig,
) -> None:
    """As HKEX lists BFB Health on 4 January 2027: a lot and a blank ISIN."""
    blank = ("00205", "BFB HEALTH", "Equity", "10,000", "            ")
    unread = ("00004", "WHARF", "Equity", "n/a", "HK0004000045")
    found = parse_lots(
        [book(CKH, WARRANT, blank, GAS, unread, LINK)], lots_config, exchange="SEHK", known_at=HELD
    )
    assert [(x.ticker, x.lot, x.isin) for x in found] == [
        ("1", 500, "KYG217651051"),
        ("3", 1000, "HK0003000038"),
        ("823", 100, "HK0823032773"),
    ]


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (book(CKH), "states the lot of 1 shares, below 2"),
        (book(CKH, GAS, header=("Stock Code", "Name", "Category", "Lot", "ISIN")), "Board Lot"),
    ],
)
def test_a_list_that_is_not_whole_is_refused(
    lots_config: LotWorkbookConfig, content: bytes, message: str
) -> None:
    with pytest.raises(DataSourceError, match=message):
        parse_lots([content], lots_config, exchange="SEHK", known_at=HELD)


SINGAPORE = (
    ("D05", "stocks", "10"),
    ("J69U", "reits", "100"),
    ("NQ1W", "structuredwarrants", "100"),
    ("NEW", "stocks", "100"),  # without an ISIN
    ("OLD", "stocks", None),
    (None, "listedcertificates", None),
)
ISINS = """\
NAME                          STATUS    ISIN CODE           CODE      TRADING COUNTER NAME
DBS GROUP HOLDINGS LTD                  SG1L01001701        D05       DBS
FRASERS CENTREPOINT TRUST     CW        SG1T60930966        J69U      Frasers Cpt Tr
OLD CO                                  SG1T75931496        OLD       Old
"""


def price_list(*rows: tuple[str | None, ...], lot: str = "bl") -> bytes:
    """Singapore's prices as its site asks for them."""
    found = [{"nc": code, "type": kind, lot: units} for code, kind, units in rows]
    return json.dumps({"data": {"prices": found}}).encode()


@pytest.fixture
def singapore(shipped_settings: ObliskConfig) -> LotPricesConfig:
    config = shipped_settings.sources.stocks.lots["SGX"]
    assert isinstance(config, LotPricesConfig)
    return config.model_copy(update={"min_shares": 2})


def test_singapores_lots_are_read_from_its_prices_and_its_isins(
    singapore: LotPricesConfig,
) -> None:
    """DBS has traded in tens since 5 October 2026, the trust still in hundreds."""
    files = [price_list(*SINGAPORE), ISINS.encode()]
    found = parse_lots(files, singapore, exchange="SGX", known_at=HELD)
    assert [(x.exchange, x.ticker, x.lot, x.isin) for x in found] == [
        ("SGX", "D05", 10, "SG1L01001701"),
        ("SGX", "J69U", 100, "SG1T60930966"),
    ]


@pytest.mark.parametrize(
    ("prices", "isins", "message"),
    [
        (price_list(*SINGAPORE[:1]), ISINS, "states the lot of 1 shares, below 2"),
        (price_list(*SINGAPORE, lot="lot"), ISINS, "no column bl"),
        (price_list(*SINGAPORE), ISINS.replace("ISIN CODE", "ISIN     "), "no column ISIN CODE"),
        (price_list(*SINGAPORE), "", "no column CODE, ISIN CODE"),
        (b'{"meta": {"code": "SGX_4015"}}', ISINS, "not the one configured"),
        (b'{"data": {"prices": null}}', ISINS, "not the one configured"),
        (b"<html>", ISINS, "not the one configured"),
    ],
)
def test_singapores_files_that_are_not_whole_are_refused(
    singapore: LotPricesConfig, prices: bytes, isins: str, message: str
) -> None:
    with pytest.raises(DataSourceError, match=message):
        parse_lots([prices, isins.encode()], singapore, exchange="SGX", known_at=HELD)


def test_a_share_in_singapore_is_priced_in_its_own_lot(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    hold(store, ("D05", "SGX", "SGD", "SG", "financials", "DBS GROUP HOLDINGS LTD"))
    assert shares_abroad(store, shipped_settings, as_of=AS_OF) == {}
    dbs = BoardLot(exchange="SGX", ticker="D05", lot=10, isin="SG1L01001701", known_at=HELD)
    stocks_repo.save_board_lots(store, [dbs])
    found = shares_abroad(store, shipped_settings, as_of=AS_OF)["D05.SI"]
    assert (found.venue, found.currency, found.lot, found.isin) == (
        "XSES",
        "SGD",
        10,
        "SG1L01001701",
    )


async def test_a_list_in_two_files_is_read_whole_or_not_at_all(
    store: Store, store_worker: StoreWorker, shipped_settings: ObliskConfig
) -> None:
    config = shipped_settings.sources.stocks.lots["SGX"].model_copy(update={"min_shares": 2})
    settings = configured(shipped_settings, lots={"SGX": config})
    files: dict[str, bytes] = {"api.sgx.com": price_list(*SINGAPORE)}

    async def download(url: str) -> bytes:
        for host, content in files.items():
            if host in url:
                return content
        raise DataSourceError("the exchange answered HTTP 503")

    def collector() -> AbroadCollector:
        return AbroadCollector(
            settings,
            holdings=CandidateCollector(
                settings, fetch=download, scanner=None, worker=store_worker,
                pacer=Pacer(settings.collectors, no_sleep), now=lambda: NOW,
            ),
            fetch=Yahoo({}), download=download, worker=store_worker, sleep=no_sleep,
            now=lambda: NOW,
        )  # fmt: skip

    down = await collector().run()
    assert "HTTP 503" in outcome(down, "lots:SGX").reason
    assert stocks_repo.board_lots(store, as_of=AS_OF) == {}
    files["links.sgx.com"] = ISINS.encode()
    assert outcome(await collector().run(), "lots:SGX").rows == 2


def test_a_lot_that_changes_is_a_new_record_and_the_past_stands(store: Store) -> None:
    later = HELD + timedelta(days=30)
    assert stocks_repo.save_board_lots(store, [lot("1", 500), lot("3", 1000)]) == 2
    assert stocks_repo.save_board_lots(store, [lot("1", 500, at=later)]) == 0
    assert stocks_repo.save_board_lots(store, [lot("1", 100, at=later)]) == 1
    assert stocks_repo.board_lots(store, as_of=HELD.date())["SEHK", "1"].lot == 500
    held = stocks_repo.board_lots(store, as_of=later.date())
    assert (held["SEHK", "1"].lot, held["SEHK", "3"].lot) == (100, 1000)


def test_a_share_in_hong_kong_is_read_with_its_lot_and_without_one_is_left_out(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    hold(store, TENCENT, ALIBABA)
    stocks_repo.save_board_lots(store, [lot("700", 100, isin="KYG875721634")])
    found = shares_abroad(store, shipped_settings, as_of=AS_OF)
    assert set(found) == {"0700.HK"}
    assert (found["0700.HK"].lot, found["0700.HK"].isin) == (100, "KYG875721634")


class Downloads:
    """Answers the exchange's list, or refuses it."""

    def __init__(self, content: bytes | None) -> None:
        self.content = content
        self.asked: list[str] = []

    async def __call__(self, url: str) -> bytes:
        if "hkex" not in url:
            raise DataSourceError("no file today")
        self.asked.append(url)
        if self.content is None:
            raise DataSourceError("the exchange answered HTTP 503")
        return self.content


def outcome(run: Collection, target: str) -> Any:
    return next(o for o in run.outcomes if o.target == target)


async def test_a_run_reads_the_lots_when_they_are_due_and_then_the_shares_they_open(
    store: Store, store_worker: StoreWorker, shipped_settings: ObliskConfig
) -> None:
    hold(store, TENCENT)
    config = shipped_settings.sources.stocks.lots["SEHK"]
    settings = configured(
        shipped_settings,
        lots={"SEHK": config.model_copy(update={"sheet": "Data", "min_shares": 1})},
    )
    tencent = ("00700", "TENCENT", "Equity", "100", "KYG875721634")

    def collector(downloads: Downloads, now: datetime) -> AbroadCollector:
        return AbroadCollector(
            settings,
            holdings=CandidateCollector(
                settings, fetch=downloads, scanner=None, worker=store_worker,
                pacer=Pacer(settings.collectors, no_sleep), now=lambda: now,
            ),
            fetch=Yahoo({"0700.HK": FULL}), download=downloads, worker=store_worker,
            sleep=no_sleep, now=lambda: now,
        )  # fmt: skip

    down = await collector(Downloads(None), NOW).run()
    assert "HTTP 503" in outcome(down, "lots:SEHK").reason
    assert down.notes["abroad"] == 0  # a share without a lot is not read
    full = Downloads(book(tencent))
    dry = await collector(full, NOW).run(dry_run=True)
    assert outcome(dry, "lots:SEHK").rows == 1
    assert stocks_repo.board_lots(store, as_of=AS_OF) == {}
    ran = await collector(full, NOW).run()  # a failed read is not put off
    assert (outcome(ran, "lots:SEHK").rows, ran.notes["asked"]) == (1, 1)
    asked = len(full.asked)
    await collector(full, NOW + timedelta(days=6)).run()
    assert len(full.asked) == asked
    await collector(full, NOW + timedelta(days=7)).run()
    assert len(full.asked) == asked + 1


def test_a_pinned_share_is_seeded_in_its_own_lot(store: Store) -> None:
    for ticker, conid in (("700", 1), ("941", 2)):
        universe_repo.record_resolution(
            store,
            CandidateResolution(
                candidate_key=f"abroad:{ticker}", resolved_at=NOW, conid=conid, symbol=ticker,
                listing_exchange="SEHK", currency="HKD", pinned=True, pinned_for="T1",
                failure=None,
            ),
        )  # fmt: skip
    stocks_repo.save_board_lots(store, [lot("700", 100)])
    assert _seed_candidates(store, at=NOW, lots={"SEHK": None}) == 2
    found = repos.list_instruments(store, as_of=NOW.date(), include_superseded=False)
    held = {i.symbol: i.lot_size for i in found}
    assert held == {"700": 100, "941": None}


# ── the lines in New York ──


def test_a_line_takes_its_sector_from_the_home_share_or_its_own(
    world: Store, shipped_settings: ObliskConfig
) -> None:
    found = receipts(world, shipped_settings, as_of=AS_OF)
    assert (found["BABA"].sector, found["BABA"].accounts) == ("consumer_discretionary", "9988.HK")
    assert (found["TSM"].sector, found["TSM"].country) == ("technology", "TW")
    assert (found["PDD"].sector, found["PDD"].accounts) == ("consumer_discretionary", "PDD")
    assert found["KT"].sector is None  # no fund held here names Korea Telecom


def test_a_padded_code_is_not_taken_for_another_market_s_longer_one(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    """Shenzhen's 000013 is not Hong Kong's 0013."""
    hold(store, ("000013", "SZSE", "CNY", "CN", "industrials", "SHENZHEN PETROCHEMICAL"))
    assert receipts(store, shipped_settings, as_of=AS_OF)["HCM"].sector is None
    hold(store, ("13", "SEHK", "HKD", "CN", "healthcare", "HUTCHMED"), at=HELD + timedelta(days=1))
    assert receipts(store, shipped_settings, as_of=AS_OF)["HCM"].sector == "healthcare"


def test_a_share_class_is_known_by_the_secs_name_and_by_ibkrs(
    shipped_settings: ObliskConfig,
) -> None:
    line = receipt(shipped_settings, "PBR A")
    assert line is not None
    assert (line.ticker, line.home) == ("PBR-A", "PETR4.SA")
    listing = StockListing(cik=1, ticker="PBR-A", name="PETROBRAS", exchange="NYSE", venue="XNYS")
    asked = listing_candidate(shipped_settings, listing)
    assert asked is not None
    assert [tuple(q) for q in asked.listings] == [("PBR A", "NYSE", "USD")]


def test_a_rate_against_another_currency_is_carried_to_the_base(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    repos.upsert_macro(store, [reading("DEXTAUS", 32.0, on=DAY)])
    alone = BaseRates(store, shipped_settings, as_of=AS_OF).reading("TWD")
    assert alone.value is None
    assert "DEXTAUS is per USD" in alone.reason
    repos.upsert_macro(store, [reading("EURUSD", 1.25, on=DAY)])
    rates = BaseRates(store, shipped_settings, as_of=AS_OF)
    assert rates.to_base("TWD") == D(1) / D(40)
    refused = rates.per_base_on("TWD", AS_OF, max_age_days=10)
    assert (refused.value, refused.reason) == (None, "DEXTAUS is not against EUR")


# ── the premium ──


def premium_at(store: Store, settings: ObliskConfig, close: float) -> Premiums:
    """SK hynix in New York at ``close`` with Seoul at 1,000,000 won, 1,000 won to the dollar:
    one unit is a tenth of a share, 100 dollars at home."""
    rates = (("EURUSD", 1.0), ("EURKRW", 1000.0))
    repos.upsert_macro(store, [reading(series, value, on=DAY) for series, value in rates])
    bars(store, "000660.KS", 1_000_000.0, 1000.0)
    bars(store, "SKHY", close, 1000.0)
    return Premiums(store, settings, as_of=AS_OF)


@pytest.mark.parametrize(
    ("close", "value", "kept"),
    [
        (95.0, "-0.05", "1"),  # a discount is never counted in an idea's favour
        (119.0, "0.19", "1"),
        (120.0, "0.20", "0.9167"),
        (138.0, "0.38", "0.8623"),
    ],
)
def test_a_premium_is_counted_from_its_floor_and_half_of_it_goes(
    store: Store, shipped_settings: ObliskConfig, close: float, value: str, kept: str
) -> None:
    premiums = premium_at(store, shipped_settings, close)
    found = premiums.of("SKHY")
    assert found is not None
    assert found.value == D(value)
    share = premiums.kept("SKHY").share
    assert share is not None
    assert share.quantize(D("0.0001")) == D(kept).quantize(D("0.0001"))


def test_the_premium_says_itself(store: Store, shipped_settings: ObliskConfig) -> None:
    words = premium_at(store, shipped_settings, 138.0).kept("SKHY").words
    assert words == (
        "SKHY costs 38.0% more than 000660.KS at home, and 50% of that is expected to go"
    )


@pytest.mark.parametrize("close", [60.0, 165.0, 1000.0])
def test_a_gap_too_wide_to_believe_is_no_premium(
    store: Store, shipped_settings: ObliskConfig, close: float
) -> None:
    kept = premium_at(store, shipped_settings, close).kept("SKHY")
    assert kept.share is None
    assert "the shares a unit stands for have probably changed" in kept.words


def test_a_premium_needs_recent_closes_of_both_and_their_rates(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    premium_at(store, shipped_settings, 100.0)
    stale = Premiums(store, shipped_settings, as_of=AS_OF + timedelta(days=10))
    assert "SKHY has no 5 recent closes" in stale.kept("SKHY").words
    bars(store, "TSM", 100.0, 1000.0)
    unread = Premiums(store, shipped_settings, as_of=AS_OF)
    assert "2330.TW has no 5 recent closes" in unread.kept("TSM").words
    bars(store, "2330.TW", 100.0, 1000.0)
    no_rate = Premiums(store, shipped_settings, as_of=AS_OF).kept("TSM")
    assert no_rate.share is None
    assert no_rate.words.startswith("the premium of TSM is not read: ")


def test_a_name_without_a_home_share_has_no_premium(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    premiums = Premiums(store, shipped_settings, as_of=AS_OF)
    for name in ("AAPL", "PDD"):
        assert premiums.of(name) is None
        assert premiums.kept(name).share == 1


def test_the_premium_read_for_a_past_day_ignores_what_came_later(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    before = premium_at(store, shipped_settings, 100.0).of("SKHY")
    later = datetime.combine(AS_OF, datetime.min.time(), UTC) + timedelta(days=1)
    for symbol in ("SKHY", "000660.KS"):
        held = stocks_repo.bars_of(store, symbol, as_of=AS_OF)[-1]
        assert held.session < AS_OF
    repos.upsert_macro(store, [reading("EURKRW", 2000.0, on=later.date())])
    assert Premiums(store, shipped_settings, as_of=AS_OF).of("SKHY") == before


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ({"counted_from": "0.60"}, "counted below the gap"),
        ({"implausible_from": "0.10"}, "counted below the gap"),
    ],
)
def test_a_premium_is_counted_below_the_gap_not_believed(
    shipped_settings: ObliskConfig, config: dict[str, str], message: str
) -> None:
    shipped = shipped_settings.sources.stocks.receipts.premium.model_dump()
    with pytest.raises(ValueError, match=message):
        PremiumConfig(**(shipped | config))


def test_a_line_in_new_york_is_named_once(shipped_settings: ObliskConfig) -> None:
    shipped = shipped_settings.sources.stocks.receipts.model_dump()
    shipped["countries"]["TW"]["lines"]["BABA"] = {"home": None, "shares": "1"}
    with pytest.raises(ValueError, match="named once: BABA"):
        ReceiptsConfig(**shipped)


def test_a_lot_list_of_no_exchange_and_a_rate_that_cannot_value_are_refused(
    shipped_settings: ObliskConfig,
) -> None:
    lots = shipped_settings.sources.stocks.lots
    lost = configured(shipped_settings, lots={"ATLANTIS": lots["SEHK"]})
    with pytest.raises(ValueError, match=r"stocks\.lots\.ATLANTIS is not in ibkr_exchanges"):
        ObliskConfig.model_validate(lost.model_dump())
    fx = shipped_settings.fx_inflation
    for valued, message in (
        ({"HKD": "EURHKD"}, "valued.HKD: its rate is already declared"),
        ({"TWD": "EURUSD"}, "valued.TWD: EURUSD is not a declared series in TWD per unit"),
        ({"TWD": "NOSUCH"}, "valued.TWD: NOSUCH is not a declared series in TWD per unit"),
    ):
        changed = shipped_settings.model_copy(
            update={"fx_inflation": fx.model_copy(update={"valued": valued})}
        )
        with pytest.raises(ValueError, match=message):
            ObliskConfig.model_validate(changed.model_dump())


# ── the screen ──


def test_the_lines_in_new_york_are_ranked_among_themselves_as_paid_there(
    world: Store, shipped_settings: ObliskConfig
) -> None:
    screen = stock_screen(world, shipped_settings, as_of=AS_OF)
    tsm = line_of(screen, "TSM")
    assert tsm is not None
    # 50 over 10 shares is 5 Taiwan dollars a share, half a US dollar; a unit is five of them.
    assert tsm.earnings_yield == pytest.approx(2.5 / 110)
    assert tsm.premium == pytest.approx(0.10)
    assert (tsm.country, tsm.division, tsm.currency) == ("TW", "technology", "USD")
    pdd = line_of(screen, "PDD")
    assert pdd is not None
    assert pdd.earnings_yield == pytest.approx(4 / 100)
    assert pdd.premium is None
    counts = {c.currency: (c.listed, c.passing, c.ranked) for c in screen.receipts}
    assert counts == {"HKD": (2, 2, 2), "TWD": (1, 1, 1)}
    # The names of the US keep their industries and their order.
    us = [line.ticker for line in screen.lines if line.currency == "USD" and line.country is None]
    assert us == ["AAA", "CCC", "BBB"]


def test_a_company_is_ranked_once_by_the_line_that_costs_least(
    world: Store, shipped_settings: ObliskConfig
) -> None:
    """Hong Kong's duty and minimum commission make its share the dearer of the two."""
    screen = stock_screen(world, shipped_settings, as_of=AS_OF)
    assert line_of(screen, "BABA") is not None
    assert line_of(screen, "9988.HK") is None
    assert line_of(screen, "0700.HK") is not None  # no line in New York


def test_two_lines_of_one_company_are_as_liquid_as_both_together(
    world: Store, shipped_settings: ObliskConfig
) -> None:
    """New York trades 60 million dollars a day and Hong Kong 110: alone, each side of the line
    the spread is assumed at, which is no reason to pay Hong Kong's duty."""
    world.execute("DROP TRIGGER IF EXISTS stock_bars_no_update")
    world.execute("UPDATE stock_bars SET volume = 600000 WHERE symbol = 'BABA'")
    world.execute("UPDATE stock_bars SET volume = 8800000 WHERE symbol = '9988.HK'")
    screen = stock_screen(world, shipped_settings, as_of=AS_OF)
    assert line_of(screen, "BABA") is not None
    assert line_of(screen, "9988.HK") is None


def test_a_premium_that_will_go_or_cannot_be_read_sends_the_company_home(
    world: Store, shipped_settings: ObliskConfig
) -> None:
    yesterday = AS_OF - timedelta(days=1)
    for close in (130.0, 190.0):  # 30 % dearer than eight shares at home, then not believed
        world.execute("DROP TRIGGER IF EXISTS stock_bars_no_delete")
        world.execute("DELETE FROM stock_bars WHERE symbol = 'BABA'")
        bars(world, "BABA", close, 5_000_000.0)
        screen = stock_screen(world, shipped_settings, as_of=yesterday)
        assert line_of(screen, "BABA") is None
        home = line_of(screen, "9988.HK")
        assert home is not None
        assert home.country == "CN"


def test_a_line_whose_premium_cannot_be_read_is_not_ranked(
    world: Store, shipped_settings: ObliskConfig
) -> None:
    premium = shipped_settings.sources.stocks.receipts.premium
    strict = premium.model_copy(update={"counted_from": D("0.01"), "implausible_from": D("0.05")})
    config = shipped_settings.sources.stocks.receipts.model_copy(update={"premium": strict})
    screen = stock_screen(world, configured(shipped_settings, receipts=config), as_of=AS_OF)
    assert line_of(screen, "TSM") is None  # its 10 % is not believed
    assert line_of(screen, "PDD") is not None


def test_a_line_whose_shares_changed_since_the_ratios_were_read_is_not_ranked(
    store: Store, shipped_settings: ObliskConfig, world: Store
) -> None:
    """A new ratio shows as a split of the line: its closes are quoted on the units of their day."""
    config = shipped_settings.sources.stocks.receipts
    split = weekdays(date(2025, 10, 1), AS_OF - timedelta(days=1))[-5]
    world.execute("DROP TRIGGER IF EXISTS stock_bars_no_update")
    world.execute(
        "UPDATE stock_bars SET close = 400 WHERE symbol = 'PDD' AND session < ?",
        (split.isoformat(),),
    )
    for read_on, ranked in ((split, True), (split - timedelta(days=1), False)):
        settings = configured(
            shipped_settings, receipts=config.model_copy(update={"read_on": read_on})
        )
        # The report is of after the split, so that the ratio alone is in question.
        accounts_after(world, split)
        found = line_of(stock_screen(world, settings, as_of=AS_OF), "PDD")
        assert (found is not None) is ranked


def accounts_after(store: Store, day: date) -> None:
    """Pinduoduo's accounts of a year that ended on ``day``."""
    from tests.unit.test_stocks_abroad import account

    stated = {"net_income": 10.0, "shares": 10.0, "gross_profit": 40.0, "assets": 100.0}
    stocks_repo.save_accounts(
        store,
        [
            account("PDD", name, value, currency="USD", period_end=day)
            for name, value in stated.items()
        ],
    )


def test_a_line_no_fund_holds_is_read_as_any_other_us_name(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    seed_screen(store)
    listed(store, "PDD")
    bars(store, "PDD", 100.0, 5_000_000.0)
    screen = stock_screen(store, shipped_settings, as_of=AS_OF)
    assert screen.receipts == ()
    assert line_of(screen, "PDD") is None  # its company files no US accounts


def test_the_sheet_says_what_a_line_in_new_york_is_and_its_premium(
    world: Store, shipped_settings: ObliskConfig
) -> None:
    sheet = build_fact_sheet(world, shipped_settings, as_of=AS_OF)
    said = [line.text for line in sheet.lines]
    tsm = next(text for text in said if " TSM (" in text)
    assert "(TSM ADR, technology, a company of TW): close 110" in tsm
    assert "10.0% above its home share" in tsm
    pdd = next(text for text in said if " PDD (" in text)
    assert "home share" not in pdd
    about = next(text for text in said if "line in New York" in text)
    assert about.startswith("companies of CN, KR, TW, IN, BR are named by their line in New York")
    assert "by home currency: HKD 2 of 2, TWD 1 of 1" in about
    summary = screen_summary(world, shipped_settings, as_of=AS_OF)
    assert "(ranked by a line away from home: HKD 2 of 2, TWD 1 of 1)" in summary


# ── the lines in Europe (DECISIONS D250) ──

HYNIX = ("000660", "KRX", "KRW", "KR", "technology", "SK HYNIX INC")
SAMSUNG = ("005930", "KRX", "KRW", "KR", "technology", "SAMSUNG ELECTRONICS LTD")


@pytest.fixture
def korea(world: Store) -> Store:
    """SK hynix at a million won in Seoul and in Frankfurt, 30 % dearer in New York; Samsung at
    100,000 won in Seoul and a unit of 25 shares in London: a thousand won to the euro and to the
    dollar."""
    hold(world, ALIBABA, TENCENT, TSMC, PINDUODUO, HYNIX, SAMSUNG, at=HELD + timedelta(hours=1))
    repos.upsert_macro(world, [reading("EURKRW", 1000.0, on=DAY)])
    listed(world, "BABA", "TSM", "PDD", "SKHY", later=3)
    bars(world, "000660.KS", 1_000_000.0, 50_000_000.0)
    bars(world, "005930.KS", 100_000.0, 50_000_000.0)
    bars(world, "SKHY", 130.0, 5_000_000.0)
    bars(world, "HY9H.F", 1000.0, 50_000.0)
    bars(world, "SMSN.IL", 2500.0, 50_000.0)
    accounts(world, "000660.KS", "KRW", net_income=1_000_000.0)
    accounts(world, "005930.KS", "KRW", net_income=100_000.0)
    return world


def test_a_line_in_europe_is_known_by_yahoos_symbol_and_asked_by_ibkrs(
    korea: Store, shipped_settings: ObliskConfig
) -> None:
    found = shares_abroad(korea, shipped_settings, as_of=AS_OF)
    hynix, samsung = found["HY9H.F"], found["SMSN.IL"]
    assert (hynix.venue, hynix.currency, hynix.country) == ("XETR", "EUR", "KR")
    assert (samsung.venue, samsung.currency, samsung.sector) == ("XLON", "USD", "technology")
    asked = [tuple(q) for share in (hynix, samsung) for q in abroad_candidate(share).listings]
    assert asked == [("HY9H", "FWB", "EUR"), ("SMSN", "LSEIOB1", "USD")]
    line = receipt(shipped_settings, "HY9H.F")
    assert line is not None
    assert (line.quoted, line.currency, line.home) == ("EUR", "KRW", "000660.KS")
    new_york = receipt(shipped_settings, "SKHY")
    assert new_york is not None
    assert (new_york.quoted, new_york.listed) == ("USD", None)


def test_a_line_in_europe_needs_its_companys_sector(
    world: Store, shipped_settings: ObliskConfig
) -> None:
    assert "HY9H.F" not in shares_abroad(world, shipped_settings, as_of=AS_OF)


def test_a_line_on_an_exchange_nobody_maps_is_refused(shipped_settings: ObliskConfig) -> None:
    settings = shipped_settings.model_dump()
    del settings["ibkr_exchanges"]["FWB"]
    with pytest.raises(ValueError, match=r"europe: HY9H.F's exchange FWB is not in"):
        ObliskConfig.model_validate(settings)


def test_a_listing_in_europe_of_no_line_is_refused(shipped_settings: ObliskConfig) -> None:
    shipped = shipped_settings.sources.stocks.receipts.model_dump()
    shipped["europe"]["BABA.F"] = shipped["europe"]["HY9H.F"]
    with pytest.raises(ValueError, match=r"europe names no line of countries: BABA\.F"):
        ReceiptsConfig.model_validate(shipped)


def test_a_company_dear_in_new_york_is_ranked_by_its_line_in_europe(
    korea: Store, shipped_settings: ObliskConfig
) -> None:
    screen = stock_screen(korea, shipped_settings, as_of=AS_OF)
    assert line_of(screen, "SKHY") is None
    hynix = line_of(screen, "HY9H.F")
    assert hynix is not None
    assert hynix.premium == pytest.approx(0.0)
    assert (hynix.country, hynix.currency) == ("KR", "EUR")
    assert hynix.earnings_yield == pytest.approx(0.1)  # 100,000 won a share, at a million
    # One unit of Samsung costs more than the floors' position.
    assert line_of(screen, "SMSN.IL") is None
    assert {c.currency: (c.listed, c.ranked) for c in screen.receipts}["KRW"] == (3, 1)
    assert "EUR" not in {c.currency for c in screen.abroad}
    said = [line.text for line in build_fact_sheet(korea, shipped_settings, as_of=AS_OF).lines]
    shown = next(text for text in said if "HY9H.F" in text)
    assert "(SK HYNIX INC, technology, a company of KR, quoted in EUR)" in shown
    assert "0.0% above its home share" in shown
    bars_at_par(korea)
    par = stock_screen(korea, shipped_settings, as_of=AS_OF)
    assert line_of(par, "SKHY") is not None  # no premium: New York costs least
    assert line_of(par, "HY9H.F") is None


def bars_at_par(store: Store) -> None:
    store.execute("DROP TRIGGER IF EXISTS stock_bars_no_update")
    store.execute("UPDATE stock_bars SET close = 100 WHERE symbol = 'SKHY'")


def test_a_company_without_a_line_in_new_york_is_ranked_by_the_one_in_europe(
    korea: Store, shipped_settings: ObliskConfig
) -> None:
    screen = shipped_settings.sources.stocks.screen
    larger = screen.model_copy(update={"position_usd": D(10_000)})
    found = stock_screen(korea, configured(shipped_settings, screen=larger), as_of=AS_OF)
    samsung = line_of(found, "SMSN.IL")
    assert samsung is not None
    assert (samsung.currency, samsung.premium) == ("USD", pytest.approx(0.0))


async def test_a_line_in_europe_is_read_on_its_companys_accounts(
    korea: Store, store_worker: StoreWorker, shipped_settings: ObliskConfig
) -> None:
    yahoo = Yahoo(defaultdict(lambda: FULL))
    await collector(shipped_settings, store_worker, yahoo).run(force=True)
    assert {"000660.KS", "005930.KS"} <= set(yahoo.asked)
    assert not {"HY9H.F", "SMSN.IL"} & set(yahoo.asked)


def test_the_command_shows_a_companys_lines_in_europe(
    command: Any, tmp_path: Path, shipped_settings: ObliskConfig
) -> None:
    path = tmp_path / shipped_settings.paths.database
    store = open_database(path, busy_timeout_ms=1000, synchronous="NORMAL")
    korea.__wrapped__(world.__wrapped__(store))  # type: ignore[attr-defined]
    store.close()
    on = ("--as-of", AS_OF.isoformat())
    for name in ("SKHY", "HY9H.F", "000660.KS"):
        status, out = command(name, *on)
        assert status == EXIT_OK, out
        assert "SKHY costs 30.0% more than 000660.KS at home" in out
        assert "  HY9H.F on XETR at 1000 EUR: 1 units cost " in out
        assert "  000660.KS: not bought: " in out
        assert "  the cheapest to hold: HY9H.F" in out
    _, out = command("SMSN.IL", *on, "--usd", "5000")
    assert "SAMSUNG ELECTRONICS CO LTD (KR):" in out
    assert "  the cheapest to hold: SMSN.IL" in out
    _, out = command(*on)
    rows = {line.split()[1]: line.split() for line in out.splitlines()[2:]}
    assert rows["SKHY"][-1] == "HY9H.F"
    assert "HY9H.F" not in rows  # a row a company
    store = open_database(path, busy_timeout_ms=1000, synchronous="NORMAL")
    hold(store, ALIBABA, at=HELD + timedelta(hours=2))
    store.close()
    _, out = command("SMSN.IL", *on)
    assert "SMSN.IL: not bought: no fund's holdings file names its company" in out


async def test_the_bars_of_the_home_shares_are_read_with_their_lines(
    world: Store, store_worker: StoreWorker, shipped_settings: ObliskConfig
) -> None:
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
    assert {"TSM", "2330.TW", "BABA", "9988.HK"} <= set(asked)
    assert "000660.KS" not in asked  # SK hynix's line is not on the list held


# ── an idea ──


async def test_an_idea_in_hong_kong_carries_its_isin_and_its_lot(
    world: Store, store_worker: StoreWorker, shipped_settings: ObliskConfig
) -> None:
    intake = ThesisIntake(shipped_settings, worker=store_worker, now=lambda: NOW)
    asked = draft(symbol=None, listing="0700.HK", horizon=date(2027, 6, 30))
    idea = await intake.submit(asked, actor="test")
    assert not isinstance(idea, list), idea
    assert (idea.instrument.symbol, idea.instrument.isin) == ("700", "KYG875721634")
    thesis_repo.pin_instrument(
        world, idea.thesis_id, conid=4002, symbol="700", listing_exchange="SEHK", currency="HKD",
        at=NOW, actor="t",
    )  # fmt: skip
    (share,) = thesis_repo.pinned_shares(world)
    assert share.lot == 100
    given = draft(symbol=None, listing="0700.HK", isin="KYG017191142", horizon=date(2027, 6, 30))
    other = await intake.submit(given, actor="test")
    assert not isinstance(other, list), other
    assert other.instrument.isin == "KYG017191142"  # the owner's own stands


async def test_an_idea_on_a_line_in_new_york_states_its_company_s_country(
    world: Store, store_worker: StoreWorker, shipped_settings: ObliskConfig
) -> None:
    intake = ThesisIntake(shipped_settings, worker=store_worker, now=lambda: NOW)
    idea = await intake.submit(
        draft(symbol=None, listing="TSM", horizon=date(2027, 6, 30)), actor="test"
    )
    assert not isinstance(idea, list), idea
    assert idea.instrument.country == "TW"


# ── the command ──


@pytest.fixture
def command(tmp_path: Path, shipped_settings: ObliskConfig, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("OBLISK_DATA_DIR", str(tmp_path))

    def call(*argv: str) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        status = run(["universe", "lines", *argv], env_file=None, stdout=out, stderr=err)
        return status, out.getvalue() + err.getvalue()

    return call


@pytest.fixture
def filled(tmp_path: Path, shipped_settings: ObliskConfig) -> Any:
    """The world above in the store the command opens."""
    store = open_database(
        tmp_path / shipped_settings.paths.database, busy_timeout_ms=1000, synchronous="NORMAL"
    )
    world.__wrapped__(store)  # type: ignore[attr-defined]
    store.close()
    return functools.partial(str, AS_OF.isoformat())


def test_the_command_shows_every_line_its_cost_and_why_one_is_closed(
    filled: Any, command: Any
) -> None:
    status, out = command("tsm", "--as-of", AS_OF.isoformat())
    assert status == EXIT_OK, out
    assert "a position of 1500 USD on 2026-11-17:" in out
    assert "TSM ADR (TW):" in out
    assert "  TSM on XNYS at 110 USD: 13 units cost " in out
    assert "TSM costs 10.0% more than 2330.TW at home\n" in out
    assert "  2330.TW: not bought: the bot cannot pay in Taiwan dollars" in out
    assert "  the cheapest to hold: TSM" in out
    status, out = command("9988.HK", "--as-of", AS_OF.isoformat(), "--usd", "5000")
    assert "  9988.HK on XHKG at 100 HKD, in lots of 100: 400 units cost " in out
    assert "  the cheapest to hold: BABA" in out


def test_the_command_without_a_name_gives_a_row_a_company(filled: Any, command: Any) -> None:
    status, out = command("--as-of", AS_OF.isoformat())
    assert status == EXIT_OK, out
    rows = {line.split()[1]: line.split() for line in out.splitlines()[2:]}
    assert rows["TSM"][2:4] == ["2330.TW", "+10.0%"]
    assert rows["TSM"][-1] == "TSM"
    assert rows["PDD"][2:4] == ["-", "-"]  # no share at home
    assert rows["SKHY"][2:] == ["000660.KS", "n/a", "n/a", "-"]  # not on the list held
    status, out = command("SKHY", "--as-of", AS_OF.isoformat())
    assert "SKHY: not bought: it is not on the SEC's newest list" in out
    assert "none can be priced" in out


def test_the_command_says_why_a_line_has_no_cost(filled: Any, command: Any) -> None:
    status, out = command("BABA", "--as-of", AS_OF.isoformat(), "--usd", "50")
    assert status == EXIT_OK
    assert "no cost: the position buys less than one board lot" in out
    status, out = command("BABA", "--as-of", (AS_OF + timedelta(days=20)).isoformat())
    assert "no cost: BABA has no 5 recent closes" in out


def test_a_line_whose_bars_were_never_read_has_no_cost(
    command: Any, filled: Any, tmp_path: Path, shipped_settings: ObliskConfig
) -> None:
    store = open_database(
        tmp_path / shipped_settings.paths.database, busy_timeout_ms=1000, synchronous="NORMAL"
    )
    listed(store, "JD", later=2)
    store.close()
    status, out = command("JD", "--as-of", AS_OF.isoformat())
    assert status == EXIT_OK
    assert "  JD: not bought: no close of it is held" in out


def test_the_command_refuses_what_it_cannot_answer(
    command: Any, filled: Any, tmp_path: Path, shipped_settings: ObliskConfig
) -> None:
    status, out = command("AAPL")
    assert (status, "AAPL is no line in New York" in out) == (EXIT_INVALID, True)
    for amount in ("-1", "much"):
        with pytest.raises(SystemExit):
            command("TSM", "--usd", amount)
    (tmp_path / shipped_settings.paths.database).unlink()
    status, out = command("TSM")
    assert (status, "no store" in out) == (EXIT_INVALID, True)


def test_a_share_abroad_keeps_its_venues_lot(store: Store, shipped_settings: ObliskConfig) -> None:
    hold(store, JAPAN)
    assert shares_abroad(store, shipped_settings, as_of=AS_OF)["7203.T"].lot is None
