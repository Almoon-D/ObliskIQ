"""The stock screen: an untested ranking of today's listed common stocks, in the US and abroad, for
the thesis book's fact sheet (MASTER_PLAN §5.5; DECISIONS D180, D241, D244). It sizes nothing, has
no weight in any gate and no performance record of its own: it is a view of the stocks collectors'
store, read as of a date.

**The universe.** The names of the newest listing snapshot collected by ``as_of`` (the US) and the
shares abroad the funds' newest holdings files name (``data/stocks/abroad.py``) that pass the
account's floors, the thesis book's own (``thesis.liquidity``, ``costs``): a position of
``stocks.screen.position_usd``, at the day's exchange rate, is at most
``max_share_of_daily_value`` of the name's average daily traded value over ``sessions`` held bars,
and one leg's commission on the configured schedule, in whole board lots, is at most the spread the
cost model charges the leg (the illiquid tier: the screen knows no market capitalisation). A name
whose last close is older than the sheet's ``price_stale_after_days`` passes nothing. A company
with several listed tickers is one line, its most traded one; one ranked in the US is not ranked
abroad again.

**Companies with a line in New York** (``data/stocks/receipts.py``: depositary receipts of five
markets, and shares listed there alone) are a list of their own, by the sector the funds give them;
one no fund holds is read as any other name of the SEC's list. Their earnings are the home
company's, times the shares a unit stands for, over what the unit costs in New York: the premium
over the home share is paid in the rank, and the line says it. Where the home share can be bought
too, the company's line is the one whose round trip of the floors' position costs least, with the
part of its premium expected to go (``grid/stock_lines.py``). The few lines in Europe of such
companies (D250) are ranked with them, by the same rule of the cheapest. A line whose premium
cannot be read, or whose shares changed since the ratios were (``receipts.read_on``), is not
ranked.

**The ranking.** The mean of three percentile ranks: cheapness (earnings per share over the last
close), quality (gross profit over assets) and the trend of the name's industry (the 12-1 return,
``trend_months`` back skipping the last ``skip_months``, of the names of its industry, equally
weighted: its SIC division in the US, its sector among the names of its currency abroad, or of the
lines in New York). A name is ranked against the names quoted in its own currency, whose accounts
and prices are comparable, and
the markets' lists are then merged by score. A rank is the middle of the share of names it covers,
so a small market's best name does not beat a large one's by being one of few. A fundamental is the
newest value read whose period ended within ``stocks.fundamentals.max_age_days``. A name's return is
its sessions' chained changes over the window, from a bar held before it; a name that left the
listings counts to its last bar, so the industry is not of survivors only; a name whose chain
breaks counts for nothing. A name lacking any input is ranked on none of them and counted on one
line.

**Splits.** Earnings per share are stated on the shares of their day and the close is quoted on
today's. In the US they are filed per share, so every split since they were known restates them
(:func:`split_ratios`; an earlier one is in them already, since accounts are filed on the new
shares; DECISIONS D229). Abroad they are net income over the year-end shares, in the accounts'
currency, and Yahoo restates its share counts for a split only with the next report: a name whose
bars show a split since its newest report, or whose newest count differs from the year's by
``split_min_move``, lacks the input until then.

**Maturity.** While the store holds no bar from before the window's start, the industry trend is
``immature`` and so is the whole view: no ranking. A name's first read loads the window's history
(``stocks.bars.first_read_days``; DECISIONS D190), so the view matures with the first pass. Until
the window starts on or after the first listing snapshot, that history is of the names listed
then, survivors only: the view says so, with the day it ends (``survivors_only_until``). Abroad it
always is: the funds' files name what they hold today.

Every read is bounded by ``as_of`` (``known_at``): what was collected after it changes nothing.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import calendar
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from itertools import pairwise
from typing import Final
from zoneinfo import ZoneInfo

from ..config.schema import ObliskConfig
from ..data.stocks.abroad import normalised_name, shares_abroad
from ..data.stocks.receipts import Receipt, receipts
from ..domain.enums import AssetClass
from ..domain.stocks import StockAbroad, StockAccount, StockFact, StockListing
from ..quant.costs import CostBook, OrderTerms
from ..store import stocks as stocks_repo
from ..store.db import Store
from ..store.stocks import HeldBar
from .stock_lines import LinePricer, StockLine, whole_lots

#: The currency the screen's position and the SEC's listings trade in.
USD: Final = "USD"
#: The list the lines in New York are ranked in; the others are named by their currency.
RECEIPTS: Final = "receipts"
MONTHS_PER_YEAR: Final = 12
ONE: Final = Decimal(1)
#: What a line costs when nothing prices it: more than any that is priced.
UNPRICED: Final = Decimal("Infinity")


class ScreenStatus(StrEnum):
    OK = "ok"
    IMMATURE = "immature"
    NO_DATA = "no_data"


@dataclass(frozen=True, slots=True)
class ScreenLine:
    """One ranked name and the inputs it was ranked on."""

    rank: int
    #: The SEC's ticker, or Yahoo's symbol of a share abroad.
    ticker: str
    name: str
    #: The SIC division's code, or the sector of a share abroad.
    division: str
    earnings_yield: float
    gross_profitability: float
    industry_trend: float
    score: float
    close: float
    session: date
    currency: str = USD
    #: The company's country, where something but the SEC's filings states it, and a line in New
    #: York's premium over the home share (``None``: it has none to compare).
    country: str | None = None
    premium: float | None = None


@dataclass(frozen=True, slots=True)
class CurrencyCount:
    """How many of the shares abroad quoted in ``currency``, or of the lines away from home of a
    ``currency``'s companies, are listed, pass and are ranked."""

    currency: str
    listed: int
    passing: int
    ranked: int


@dataclass(frozen=True, slots=True)
class StockScreen:
    """The screen as of ``as_of``: its status, why, and the ranked names when ``ok``."""

    as_of: date
    status: ScreenStatus
    reason: str
    snapshot_at: datetime | None = None
    listed: int = 0
    #: The listed names without a close young enough to be screened: not judged, not refused.
    unread: int = 0
    passing: int = 0
    lacking: int = 0
    lines: tuple[ScreenLine, ...] = field(default_factory=tuple)
    #: The first listing snapshot's day, and the day from which the trend window lies inside the
    #: collection; set while the window reaches back into loaded history (survivors only).
    collected_from: date | None = None
    survivors_only_until: date | None = None
    #: The shares abroad, in the counts above too, by currency.
    abroad: tuple[CurrencyCount, ...] = field(default_factory=tuple)
    #: The lines away from home, by their home share's currency.
    receipts: tuple[CurrencyCount, ...] = field(default_factory=tuple)


#: The inputs a name is ranked on, each a percentile rank; the score is their mean.
RANKED_ON: Final = ("earnings_yield", "gross_profitability", "industry_trend")


@dataclass(frozen=True, slots=True)
class ScreenRead:
    """The screen with what it read of its names: each one's average daily traded value, and
    every bar since the trend window's start (the window itself ends on ``trend_end``)."""

    screen: StockScreen
    traded: Mapping[str, float]
    bars: Mapping[str, Sequence[HeldBar]]
    trend_end: date


@dataclass(frozen=True, slots=True)
class _Name:
    """One listing the floors judge, of the SEC's list (``company`` its CIK) or abroad."""

    ticker: str
    name: str
    company: int | str
    venue: str
    currency: str
    #: The sector of a share abroad or of a line in New York; the US industry is its company's
    #: SIC division.
    sector: str | None = None
    #: The list it is ranked in.
    pool: str = USD
    #: Yahoo's symbol its accounts are read under; ``None``: the SEC's filings.
    accounts: str | None = None
    #: Its own board lot; ``None``: its venue's.
    lot: int | None = None
    #: The issuer's country, where something but the SEC's filings states it.
    country: str | None = None
    receipt: Receipt | None = None


def _of_sec(listing: StockListing) -> _Name:
    return _Name(listing.ticker, listing.name, listing.cik, listing.venue, USD)


def _of_receipt(listing: StockListing, line: Receipt) -> _Name:
    return _Name(
        listing.ticker,
        listing.name,
        listing.cik,
        listing.venue,
        USD,
        sector=line.sector,
        pool=RECEIPTS,
        accounts=line.accounts,
        country=line.country,
        receipt=line,
    )


def _of_abroad(share: StockAbroad, company: int | str, line: Receipt | None) -> _Name:
    """A share abroad; ``line``: what it stands for, when it is a company's line away from home."""
    return _Name(
        share.symbol,
        share.name,
        company,
        share.venue,
        share.currency,
        sector=share.sector,
        pool=share.currency if line is None else RECEIPTS,
        accounts=share.symbol if line is None else line.accounts,
        lot=share.lot,
        country=share.country,
        receipt=line,
    )


@dataclass(frozen=True, slots=True)
class _Passing:
    """A name that passes the floors, its last bar and its average daily traded value in USD."""

    name: _Name
    last: HeldBar
    traded: float


@dataclass(frozen=True, slots=True)
class _Ranked:
    name: _Name
    last: HeldBar
    division: str
    earnings_yield: float
    gross_profitability: float
    industry_trend: float
    premium: float | None = None


def months_before(day: date, months: int) -> date:
    """The same day ``months`` calendar months earlier (the month's last day where it is
    shorter); later for a negative ``months``."""
    index = day.year * MONTHS_PER_YEAR + day.month - 1 - months
    year, month = divmod(index, MONTHS_PER_YEAR)
    month += 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def percentile_ranks(values: Sequence[float]) -> list[float]:
    """Each value's share of the values at or below it, ties at their mean rank, in (0, 1]."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    start = 0
    while start < len(order):
        end = start
        while end + 1 < len(order) and values[order[end + 1]] == values[order[start]]:
            end += 1
        mean_rank = (start + end) / 2 + 1
        for i in order[start : end + 1]:
            ranks[i] = mean_rank / len(values)
        start = end + 1
    return ranks


def _by_symbol(bars: Sequence[HeldBar], handed: Mapping[str, date]) -> dict[str, list[HeldBar]]:
    """The bars of each ticker, without those of a company that had it before its present one."""
    grouped: dict[str, list[HeldBar]] = defaultdict(list)
    for bar in bars:
        taken = handed.get(bar.symbol)
        if taken is None or bar.session >= taken:
            grouped[bar.symbol].append(bar)
    return grouped


def window_return(bars: Sequence[HeldBar]) -> float | None:
    """The chained return of a name's bars in the window; ``None`` when the chain breaks (or
    starts inside the window) or the window holds no bar of it."""
    if not bars:
        return None
    growth = 1.0
    for bar in bars:
        if bar.change is None:
            return None
        growth *= 1 + bar.change
    return growth - 1


def split_ratios(bars: Sequence[HeldBar], *, min_move: float) -> list[tuple[date, float]]:
    """The splits a name's stored bars show, by session: the new share's price over the old one's
    (0.1 for ten new shares for one). A stored close is quoted on the shares of its day and a
    stored change is a total return, so between two bars the closes move by the return alone; where
    they differ by at least ``min_move`` either way the shares changed (a split, a reverse split,
    a spin-off). Less is a dividend."""
    found = []
    for before, bar in pairwise(bars):
        if bar.change is None or before.close <= 0:
            continue
        ratio = bar.close / (before.close * (1 + bar.change))
        if max(ratio, 1 / ratio) >= 1 + min_move:
            found.append((bar.session, ratio))
    return found


class _Screen:
    def __init__(self, store: Store, settings: ObliskConfig, as_of: date) -> None:
        self._store = store
        self._settings = settings
        self._as_of = as_of
        self._config = settings.sources.stocks.screen
        self._costs = CostBook.from_config(settings)
        self._pricer = LinePricer(store, settings, as_of=as_of, costs=self._costs)
        self._bars: Mapping[str, Sequence[HeldBar]] = {}
        self._traded: Mapping[str, float] = {}
        self._unread = 0
        self._handed = stocks_repo.handed_over(store, as_of=as_of)

    def read(self) -> ScreenRead:
        screen = self.build()
        return ScreenRead(
            screen, self._traded, self._bars, months_before(self._as_of, self._config.skip_months)
        )

    def build(self) -> StockScreen:
        as_of, store = self._as_of, self._store
        snapshot = stocks_repo.snapshot_as_of(store, as_of=as_of)
        if snapshot is None:
            return StockScreen(as_of, ScreenStatus.NO_DATA, "no listing snapshot is held")
        abroad = shares_abroad(store, self._settings, as_of=as_of)
        listed = stocks_repo.listed(store, snapshot)
        # A line no fund holds has no sector, and is read as any other name of the SEC's list.
        known = receipts(store, self._settings, as_of=as_of)
        lines = {
            listing.ticker: _of_receipt(listing, known[listing.ticker])
            for listing in listed
            if listing.ticker in known and known[listing.ticker].sector is not None
        }
        names = [lines.get(listing.ticker) or _of_sec(listing) for listing in listed]
        # A home share and every line of it are one company, so that one of them is ranked.
        same: dict[str | None, int | str] = {
            n.receipt.home: n.company for n in lines.values() if n.receipt is not None
        }
        elsewhere = {
            share.symbol: _of_abroad(share, same.setdefault(line.home, share.company), line)
            for share in abroad.values()
            if (line := known.get(share.symbol)) is not None
        }
        names += elsewhere.values()
        names += [
            _of_abroad(share, same.get(share.symbol, share.company), None)
            for share in abroad.values()
            if share.symbol not in elsewhere
        ]
        start = months_before(as_of, self._config.trend_months)
        end = months_before(as_of, self._config.skip_months)
        first = stocks_repo.first_session(store, as_of=as_of)
        if first is None or first > start:
            held = "no bar" if first is None else f"bars from {first.isoformat()}"
            return StockScreen(
                as_of,
                ScreenStatus.IMMATURE,
                f"the industry trend needs {self._config.trend_months} months of bars (from "
                f"{start.isoformat()}); {held} held",
                snapshot.known_at,
                listed=len(names),
            )
        passing = self.passing(names)
        self._traded = {found.name.ticker: found.traded for found in passing}
        trends = self._industry_trends(start, end, abroad, lines | elsewhere)
        inputs = self._inputs(passing, trends)
        ranked = self._rank(inputs)
        at_home: dict[str, set[str]] = defaultdict(set)
        for symbol, share in abroad.items():
            if symbol not in elsewhere:
                at_home[share.currency].add(symbol)
        began = stocks_repo.snapshot_as_of(store, as_of=as_of, first=True) or snapshot
        collected_from = began.known_at.date()
        loaded = start < collected_from
        return StockScreen(
            as_of,
            ScreenStatus.OK,
            "",
            snapshot.known_at,
            listed=len(names),
            unread=self._unread,
            passing=len(passing),
            lacking=len(passing) - len(ranked),
            lines=tuple(ranked),
            collected_from=collected_from if loaded else None,
            survivors_only_until=(
                months_before(collected_from, -self._config.trend_months) if loaded else None
            ),
            abroad=tuple(
                CurrencyCount(
                    currency,
                    listed=len(shares),
                    passing=sum(p.name.ticker in shares for p in passing),
                    ranked=sum(line.ticker in shares for line in ranked),
                )
                for currency, shares in sorted(at_home.items())
            ),
            receipts=_receipt_counts(
                lines | elsewhere,
                {p.name.ticker for p in passing},
                {line.ticker for line in ranked},
            ),
        )

    # ── the floors ──

    def passing(self, names: Sequence[_Name]) -> list[_Passing]:
        """The names that pass the floors, one per company: its most traded listing, or the
        cheapest to buy and sell where it can be bought in two currencies."""
        liquidity = self._settings.thesis.liquidity
        oldest = self._as_of - timedelta(
            days=self._settings.llm.analyst.fact_sheet.price_stale_after_days
        )
        recent = {
            symbol: bars
            for symbol, bars in _by_symbol(
                stocks_repo.recent_bars(
                    self._store, sessions=liquidity.sessions, as_of=self._as_of
                ),
                self._handed,
            ).items()
            if bars[-1].session >= oldest
        }
        self._unread = sum(name.ticker not in recent for name in names)
        positions: dict[str, Decimal | None] = {}
        best: dict[int | str, dict[str, _Passing]] = defaultdict(dict)
        for name in names:
            bars = recent.get(name.ticker, [])
            traded = [b.close * b.volume for b in bars if b.volume is not None]
            if len(traded) < liquidity.sessions:
                continue
            if name.currency not in positions:
                positions[name.currency] = self._position(name.currency)
            position = positions[name.currency]
            if position is None:  # no exchange rate held: the floors cannot be judged
                continue
            value = sum(traded) / len(traded)
            last = bars[-1]
            if position > liquidity.max_share_of_daily_value * Decimal(repr(value)):
                continue
            if not self._commission_passes(name, Decimal(repr(last.close)), position):
                continue
            in_usd = value * float(self._config.position_usd / position)
            held = best[name.company].get(name.currency)
            if held is None or in_usd > held.traded:
                best[name.company][name.currency] = _Passing(name, last, in_usd)
        chosen = [self._cheapest(list(lines.values())) for lines in best.values() if lines]
        return sorted(chosen, key=lambda found: found.name.ticker)

    def _cheapest(self, lines: Sequence[_Passing]) -> _Passing:
        """The line of a company whose round trip costs least, with the part of its premium over
        the home share that is expected to go; a line without a price comes last."""
        if len(lines) == 1:
            return lines[0]
        traded = sum(line.traded for line in lines)
        return min(lines, key=lambda line: (self._line_cost(line, traded), -line.traded))

    def _line_cost(self, found: _Passing, company_traded: float) -> Decimal:
        name = found.name
        position = self._position(name.currency)
        if position is None:
            return UNPRICED
        per_usd = position / self._config.position_usd  # the traded values are held in USD
        line = StockLine(
            symbol=name.ticker,
            venue=name.venue,
            currency=name.currency,
            country=name.country,
            lot=self._lot(name),
            close=Decimal(repr(found.last.close)),
            daily_value=Decimal(repr(found.traded)) * per_usd,
            company_daily_value=Decimal(repr(company_traded)) * per_usd,
            receipt=name.receipt is not None,
        )
        share = self._pricer.cost(line, position).share
        return UNPRICED if share is None else share

    def _position(self, currency: str) -> Decimal | None:
        """The floors' position in ``currency``."""
        rate = self._pricer.exchange(USD, currency)
        return None if rate is None else self._config.position_usd * rate

    def _lot(self, name: _Name) -> int:
        return name.lot or self._settings.venues[name.venue].board_lot or 1

    def _commission_passes(self, name: _Name, price: Decimal, position: Decimal) -> bool:
        """One leg's commission, in whole board lots, is at most the spread the cost model charges
        that leg."""
        quantity = whole_lots(position, price, self._lot(name))
        if quantity < 1:
            return False
        estimate = self._costs.commission(
            OrderTerms(
                venue=name.venue,
                asset_class=AssetClass.STOCK,
                currency=name.currency,
                quantity=quantity,
                price=price,
            )
        )
        if estimate.amount is None:
            return False
        equity = self._settings.costs.friction.equity
        spread = (
            equity.liquid_spread_fraction
            if self._costs.is_liquid_share(None)
            else equity.illiquid_spread_fraction
        )
        return estimate.amount <= spread * quantity * price

    # ── the inputs ──

    def _industry_trends(
        self,
        start: date,
        end: date,
        abroad: Mapping[str, StockAbroad],
        lines: Mapping[str, _Name],
    ) -> dict[tuple[str, str], float]:
        """Each industry's (by list and SIC division or sector) equally weighted 12-1 return
        over the names with a whole chain in the window, one listing per company (its most traded
        in the window)."""
        self._bars = _by_symbol(
            stocks_repo.bars_since(self._store, since=start + timedelta(days=1), as_of=self._as_of),
            self._handed,
        )
        ciks = stocks_repo.symbol_ciks(self._store, as_of=self._as_of)
        sics = stocks_repo.company_sics(self._store, as_of=self._as_of)
        chosen: dict[tuple[str, int | str], tuple[float, float]] = {}
        industries: dict[tuple[str, int | str], str] = {}
        for symbol, held in self._bars.items():
            if self._handed.get(symbol, start) > start:  # its company has no whole window of bars
                continue
            bars = [bar for bar in held if bar.session <= end]
            share, cik, line = abroad.get(symbol), ciks.get(symbol), lines.get(symbol)
            growth = window_return(bars)
            if growth is None:
                continue
            if line is not None:
                company: tuple[str, int | str] = (line.pool, line.company)
                industry: str | None = line.sector
            elif share is not None:
                company, industry = (share.currency, share.company), share.sector
            elif cik is not None:
                company = (USD, cik)
                division = self._config.division(sics.get(cik))
                industry = None if division is None else division.code
            else:
                continue
            if industry is None:
                continue
            traded = sum(b.close * b.volume for b in bars if b.volume is not None)
            if company not in chosen or traded > chosen[company][1]:
                chosen[company] = (growth, traded)
                industries[company] = industry
        members: dict[tuple[str, str], list[float]] = defaultdict(list)
        for company, (growth, _) in chosen.items():
            members[company[0], industries[company]].append(growth)
        return {industry: sum(found) / len(found) for industry, found in members.items()}

    def _latest[K, F: (StockFact, StockAccount)](
        self, facts: Sequence[F], key: Callable[[F], K]
    ) -> dict[K, F]:
        """The newest value of each input (``key``) whose period is recent enough."""
        oldest = self._as_of - timedelta(
            days=self._settings.sources.stocks.fundamentals.max_age_days
        )
        found: dict[K, F] = {}
        for fact in facts:
            if fact.period_end < oldest or fact.period_end > self._as_of:
                continue
            held = found.get(key(fact))
            if held is None or fact.period_end > held.period_end:
                found[key(fact)] = fact
        return found

    def _inputs(
        self, passing: Sequence[_Passing], trends: Mapping[tuple[str, str], float]
    ) -> list[_Ranked]:
        """The passing names with all three inputs; a company with a US line has no other."""
        latest = self._latest(
            stocks_repo.facts(self._store, as_of=self._as_of), lambda f: (f.cik, f.input)
        )
        accounts = self._latest(
            stocks_repo.accounts(self._store, as_of=self._as_of), lambda a: (a.symbol, a.input)
        )
        sics = stocks_repo.company_sics(self._store, as_of=self._as_of)
        complete = []
        for found in passing:
            name, close = found.name, found.last.close
            premium = None
            if name.accounts is None:
                assert isinstance(name.company, int)  # the SEC's list names companies by CIK
                division = self._config.division(sics.get(name.company))
                industry = None if division is None else division.code
                eps = latest.get((name.company, "earnings_per_share"))
                per_share = None if eps is None else self._per_share(eps, name.ticker)
                profitability = _ratio(
                    latest.get((name.company, "gross_profit")),
                    latest.get((name.company, "assets")),
                )
            else:
                industry = name.sector
                per_share = self._per_share_abroad(name, name.accounts, accounts)
                profitability = _ratio(
                    accounts.get((name.accounts, "gross_profit")),
                    accounts.get((name.accounts, "assets")),
                )
                if name.receipt is not None:
                    read = self._pricer.premiums.of(name.ticker)
                    if read is not None and read.value is None:
                        continue
                    premium = None if read is None or read.value is None else float(read.value)
            trend = None if industry is None else trends.get((name.pool, industry))
            if per_share is None or profitability is None or industry is None or trend is None:
                continue
            complete.append(
                _Ranked(
                    name,
                    found.last,
                    industry,
                    earnings_yield=per_share / close,
                    gross_profitability=profitability,
                    industry_trend=trend,
                    premium=premium,
                )
            )
        noise = self._settings.collectors.candidates.name_noise
        at_home = {normalised_name(r.name.name, noise) for r in complete if r.name.currency == USD}
        return [
            r
            for r in complete
            if r.name.currency == USD or normalised_name(r.name.name, noise) not in at_home
        ]

    def _per_share(self, fact: StockFact, ticker: str) -> float:
        """A value per share on today's shares: times every split after the day it was known."""
        zone = ZoneInfo(self._settings.sources.stocks.bars.timezone)
        known = fact.known_at.astimezone(zone).date()
        value = fact.value
        for session, ratio in self._splits(ticker):
            if session > known:
                value *= ratio
        return value

    def _splits(self, ticker: str) -> list[tuple[date, float]]:
        return split_ratios(self._bars.get(ticker, ()), min_move=float(self._config.split_min_move))

    def _per_share_abroad(
        self, name: _Name, source: str, accounts: Mapping[tuple[str, str], StockAccount]
    ) -> float | None:
        """The year's net income over its year-end shares (times the shares a line in New York
        stands for), in the quote's currency; ``None`` where an input or a rate is missing or the
        count may not be of today's shares."""
        income = accounts.get((source, "net_income"))
        shares = accounts.get((source, "shares"))
        newest = accounts.get((source, "newest_shares"), shares)
        if income is None or shares is None or newest is None or shares.value <= 0:
            return None
        if income.period_end != shares.period_end or newest.value <= 0:
            return None
        change = max(newest.value / shares.value, shares.value / newest.value)
        if change >= 1 + float(self._config.split_min_move):
            return None
        reported = max(newest.period_end, shares.period_end)
        if any(session > reported for session, _ in self._splits(source)):
            return None
        units = 1.0
        if name.receipt is not None:
            read_on = self._settings.sources.stocks.receipts.read_on
            if any(session > read_on for session, _ in self._splits(name.ticker)):
                return None
            units = float(name.receipt.shares)
        rate = self._pricer.exchange(income.currency, name.currency)
        return None if rate is None else income.value / shares.value * units * float(rate)

    @staticmethod
    def _rank(inputs: Sequence[_Ranked]) -> list[ScreenLine]:
        """The names by the mean of their ranks, each among the names of its own list."""
        pools: dict[str, list[_Ranked]] = defaultdict(list)
        for found in inputs:
            pools[found.name.pool].append(found)
        scored: list[tuple[float, _Ranked]] = []
        for pool in pools.values():
            ranks = [percentile_ranks([getattr(r, name) for r in pool]) for name in RANKED_ON]
            middle = 0.5 / len(pool)
            scored += [
                (sum(column[i] for column in ranks) / len(RANKED_ON) - middle, found)
                for i, found in enumerate(pool)
            ]
        scored.sort(key=lambda pair: (-pair[0], pair[1].name.ticker))
        return [
            ScreenLine(
                rank=n,
                ticker=found.name.ticker,
                name=found.name.name,
                division=found.division,
                earnings_yield=found.earnings_yield,
                gross_profitability=found.gross_profitability,
                industry_trend=found.industry_trend,
                score=score,
                close=found.last.close,
                session=found.last.session,
                currency=found.name.currency,
                country=found.name.country,
                premium=found.premium,
            )
            for n, (score, found) in enumerate(scored, start=1)
        ]


def _receipt_counts(
    lines: Mapping[str, _Name], passing: set[str], ranked: set[str]
) -> tuple[CurrencyCount, ...]:
    """The lines away from home, by their home share's currency."""
    by_currency: dict[str, list[str]] = defaultdict(list)
    for ticker, name in lines.items():
        if name.receipt is not None:
            by_currency[name.receipt.currency].append(ticker)
    return tuple(
        CurrencyCount(
            currency,
            listed=len(tickers),
            passing=len(passing.intersection(tickers)),
            ranked=len(ranked.intersection(tickers)),
        )
        for currency, tickers in sorted(by_currency.items())
    )


def _ratio(
    part: StockFact | StockAccount | None, whole: StockFact | StockAccount | None
) -> float | None:
    """Gross profit over assets; ``None`` where either is missing, the assets are not positive or
    the two are in different currencies."""
    if part is None or whole is None or whole.value <= 0:
        return None
    if (
        isinstance(part, StockAccount)
        and isinstance(whole, StockAccount)
        and part.currency != whole.currency
    ):
        return None
    return part.value / whole.value


def stock_screen(store: Store, settings: ObliskConfig, *, as_of: date) -> StockScreen:
    """The stock screen as of ``as_of`` (the store worker's entry point)."""
    return _Screen(store, settings, as_of).build()


def screen_read(store: Store, settings: ObliskConfig, *, as_of: date) -> ScreenRead:
    """The stock screen as of ``as_of`` with the bars and traded values it was built on."""
    return _Screen(store, settings, as_of).read()


def floor_passing(
    store: Store, settings: ObliskConfig, *, as_of: date
) -> dict[int, tuple[StockListing, HeldBar]]:
    """The SEC's companies of the newest snapshot by ``as_of`` that pass the screen's floors, each
    with its most traded listing and that listing's last bar (the sheet's events read them)."""
    snapshot = stocks_repo.snapshot_as_of(store, as_of=as_of)
    if snapshot is None:
        return {}
    listed = {listing.ticker: listing for listing in stocks_repo.listed(store, snapshot)}
    passing = _Screen(store, settings, as_of).passing([_of_sec(name) for name in listed.values()])
    return {
        listed[found.name.ticker].cik: (listed[found.name.ticker], found.last) for found in passing
    }


def screen_summary(store: Store, settings: ObliskConfig, *, as_of: date) -> str:
    """One line: names listed, names that left since the first snapshot, the screen's status."""
    screen = stock_screen(store, settings, as_of=as_of)
    first = stocks_repo.snapshot_as_of(store, as_of=as_of, first=True)
    if first is None:
        return f"stock screen (untested, D180): {screen.status.value}, {screen.reason}"
    left = len(stocks_repo.left_listings(store, as_of=as_of))
    status = screen.status.value + (f" ({screen.reason})" if screen.reason else "")
    counts = ", ".join(f"{c.currency} {c.ranked} of {c.listed}" for c in screen.abroad)
    abroad = f" (ranked abroad: {counts})" if counts else ""
    lines = ", ".join(f"{c.currency} {c.ranked} of {c.listed}" for c in screen.receipts)
    abroad += f" (ranked by a line away from home: {lines})" if lines else ""
    unread = f", {screen.unread} without a recent close" if screen.unread else ""
    return (
        f"stock screen (untested, D180): {screen.listed} names listed{abroad}, {left} left since "
        f"{first.known_at.date().isoformat()}; screen {status}{unread}"
    )
