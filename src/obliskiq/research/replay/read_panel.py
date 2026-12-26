"""The prices of the special situations (H20): what was known of each on its day, and its outcome.

The rules are those of ``research/explore/special_situations/panel.py``, whose hash the registration
fixes; a test holds the two to the same figures.

**Prices.** A company Yahoo still serves: the replay's store (closes as quoted that day and daily
total returns, D226). One it does not: the closes in the SEC's fails-to-deliver files, found by the
ticker the company itself gave on its Forms 4 at the time and accepted only if the file's name for
the share matches the company's. A file's price is the close of the session before its date; a share
has one about every fourth session. A new share number (CUSIP) with a price a whole number of times
the last is a reverse split and is undone. Dividends of such a company are not seen.

**Entry.** The close of the first session after the filing's date, for a new share the first close
it ever has, and for a gone company the first within the registered wait. **Outcome.** The log total
return over the registered sessions from there; a share that stops trading keeps its last price.
``own`` is that less the equally weighted return of its industry's listed shares (three SIC digits
with fifteen names, else two with ten, else all) over the same sessions.

**Facts**, all known on the filing's date: company value (shares last reported times the last price,
a new share's first), average value traded a day over 20 sessions (none for a new share), last
month, twelve months to one month ago, volatility over 63 sessions, reported equity over value, and
the return of the filing's own session. A gone company's volume is FINRA's count times
``OFF_EXCHANGE``, the median ratio of all volume to it on the shares both sources have.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import bisect
import math
import re
import zipfile
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Final, Literal, NamedTuple

import numpy as np
import numpy.typing as npt

from ...errors import DataSourceError
from ...store import stocks as stocks_repo
from ...store.db import Store
from ..prereg_reading import EventKind, ReadingFact
from .read_events import EQUITY, Company, Event, Stated

type Source = Literal["listed", "gone"]
type Floats = npt.NDArray[np.floating]

#: The first session read, and the share whose sessions are the calendar's.
FIRST_SESSION: Final = "2022-02-04"
CLOCK: Final = "AAPL"
#: The events that are about shares that did not trade before.
NEW: Final[frozenset[EventKind]] = frozenset({"spin", "exit"})
#: FINRA counts the trades off the exchanges: all volume over theirs, the median of both sources.
OFF_EXCHANGE: Final = 2.6
#: Words that say nothing of whose share it is, and the letters of a name that are compared.
COMMON: Final = frozenset(
    {"INC", "CORP", "LTD", "THE", "HOLDINGS", "GROUP", "COMPANY", "COM", "PLC", "TRUST"}
)
NAME_LETTERS: Final = 4
#: The digits of an industry's code and the least names it needs, the finest first.
INDUSTRIES: Final = ((3, 15), (2, 10))
SIC_DIGITS: Final = 4
#: A day's change is taken inside these bounds in an industry's mean.
MOST_CHANGE: Final = 0.5
#: The closes a listed share needs to be read at all.
MIN_CLOSES: Final = 5
#: A spin-off that had this many closes before its registration already traded.
TRADED_BEFORE: Final = 20
#: How far back the last price may be, and the sessions of each fact.
PRICE_BACK: Final = 40
TRADED_SESSIONS: Final = 20
MONTH_SESSIONS: Final = 21
YEAR_SESSIONS: Final = 252
YEAR_SLACK: Final = 200
VOLATILITY_SESSIONS: Final = 63
#: The changes a volatility needs, by source: a gone share has a close every fourth session.
MIN_CHANGES: Final[Mapping[Source, int]] = {"listed": 41, "gone": 8}
#: A reverse split's price is within this of a whole number of times the last.
SPLIT_SLACK: Final = 0.35
MONTHS_A_YEAR: Final = 12
#: The fields of a row of the fails-to-deliver files, and of FINRA's volume files.
FAILS_FIELDS: Final = 6
VOLUME_FIELDS: Final = 5
PRICE_TEXT: Final = re.compile(r"\d*\.?\d+")


class Share(NamedTuple):
    """A share's sessions: its closes, log changes and volume (``nan``: none), and its symbol."""

    symbol: str
    close: Floats
    growth: Floats
    volume: Floats


@dataclass(frozen=True, slots=True)
class HorizonPath:
    """What became of an event's share over one horizon (log returns)."""

    end: date
    growth: float
    own: float
    #: No close in the last sessions of it: the share stopped trading.
    stopped: bool


@dataclass(frozen=True, slots=True)
class Priced:
    """An event as its prices give it: where they come from (``None``: nowhere), the price it is
    judged tradeable by, the facts of its day, and its outcomes by horizon."""

    source: Source | None
    symbol: str | None = None
    price: float | None = None
    entry: date | None = None
    facts: Mapping[ReadingFact, float] = field(default_factory=dict)
    paths: Mapping[int, HorizonPath] = field(default_factory=dict)


def plain(symbol: str) -> str:
    return re.sub("[^A-Z0-9]", "", symbol.upper())


def compact_day(text: str) -> date:
    """A ``YYYYMMDD`` date."""
    return date.fromisoformat(f"{text[:4]}-{text[4:6]}-{text[6:]}")


class Prices:
    """Every share's prices, from the replay's store and the files read beside it, up to
    ``until``."""

    def __init__(
        self,
        store: Store,
        *,
        fails: Iterable[Path],
        volume: Iterable[Path],
        companies: Mapping[int, Company],
        symbols: Mapping[int, Counter[tuple[str, date]]],
        until: date,
    ) -> None:
        self._store = store
        rows = store.execute(
            "SELECT session FROM stock_bars WHERE symbol = ? AND session >= ? AND session <= ? "
            "ORDER BY session",
            (CLOCK, FIRST_SESSION, until.isoformat()),
        ).fetchall()
        if not rows:
            raise DataSourceError(
                f"the replay's store holds no close of {CLOCK}: load it first (obliskiq research "
                "replay load)"
            )
        self.sessions = [date.fromisoformat(row["session"]) for row in rows]
        self.at = {day: n for n, day in enumerate(self.sessions)}
        self.n = len(self.sessions)
        self._companies = companies
        self._symbols: dict[int, Counter[tuple[str, int]]] = {}
        for cik, given in symbols.items():
            by_month: Counter[tuple[str, int]] = Counter()
            for (symbol, day), times in given.items():
                by_month[symbol, day.year * MONTHS_A_YEAR + day.month] += times
            self._symbols[cik] = by_month
        self._tickers: dict[int, list[str]] = defaultdict(list)
        for row in store.execute("SELECT ticker, cik FROM stock_names ORDER BY ticker, cik"):
            self._tickers[row["cik"]].append(row["ticker"])
        #: A ticker another company took: its owner now, and the day it was first seen under it.
        self._owner = stocks_repo.symbol_ciks(store, as_of=until)
        self._taken = stocks_repo.handed_over(store, as_of=until)
        self._listed: dict[int, Share | None] = {}
        self._gone: dict[str, Share] = {}
        self._read_fails(fails)
        self._read_volume(volume)
        self._read_industries()

    # ── reading ──

    def _read_fails(self, paths: Iterable[Path]) -> None:
        #: By symbol, the price and the share number each day's file gives, and the names it calls
        #: it.
        self._failed: dict[str, dict[str, tuple[float, str]]] = defaultdict(dict)
        self._called: dict[str, str] = defaultdict(str)
        for path in paths:
            with zipfile.ZipFile(path) as archive:
                text = archive.read(archive.namelist()[0]).decode("latin-1")
            for line in text.splitlines()[1:]:
                parts = line.split("|")
                if len(parts) < FAILS_FIELDS or not PRICE_TEXT.fullmatch(parts[5]):
                    continue
                day, cusip, symbol, _, name, price = parts[:FAILS_FIELDS]
                if float(price) > 0:
                    self._failed[symbol][day] = (float(price), cusip)
                    if name not in self._called[symbol]:
                        self._called[symbol] += " " + name

    def _read_volume(self, paths: Iterable[Path]) -> None:
        wanted = {plain(symbol) for given in self._symbols.values() for symbol, _ in given}
        wanted |= {plain(t) for company in self._companies.values() for t in company.tickers}
        self._off: dict[str, Floats] = defaultdict(lambda: np.zeros(self.n, np.float32))
        for path in paths:
            n = self.at.get(compact_day(path.stem))
            if n is None:
                continue
            for line in path.read_text("latin-1").splitlines():
                parts = line.split("|")
                if len(parts) < VOLUME_FIELDS or parts[0] != path.stem:
                    continue
                symbol = plain(parts[1])
                if symbol in wanted:
                    self._off[symbol][n] += float(parts[4])

    def _read_industries(self) -> None:
        sic = {
            row["cik"]: row["sic"]
            for row in self._store.execute("SELECT cik, sic FROM stock_companies")
        }
        names = [
            (ticker, int(sic[cik]))
            for cik, tickers in self._tickers.items()
            if sic.get(cik)
            for ticker in tickers
        ]
        place = {ticker: n for n, (ticker, _) in enumerate(names)}
        change = np.full((len(names), self.n), np.nan, np.float32)
        for row in self._store.execute(
            "SELECT symbol, session, change FROM stock_bars WHERE change IS NOT NULL"
        ):
            line, column = place.get(row[0]), self.at.get(date.fromisoformat(row[1]))
            if line is not None and column is not None:
                change[line, column] = min(MOST_CHANGE, max(-MOST_CHANGE, row[2]))

        def path(mask: npt.NDArray[np.bool_]) -> Floats:
            held = change[mask]
            known = np.isfinite(held).sum(0)
            total = np.nansum(held, 0)
            mean = np.divide(total, known, out=np.zeros_like(total), where=known > 0)
            return np.cumsum(np.log1p(mean))

        self._market = path(np.ones(len(names), bool))
        self._industry: dict[tuple[int, int], Floats] = {}
        for digits, least in INDUSTRIES:
            code = np.array([number // 10 ** (SIC_DIGITS - digits) for _, number in names])
            for value, count in zip(*np.unique(code, return_counts=True), strict=True):
                if count >= least:
                    self._industry[digits, int(value)] = path(code == value)

    # ── a share ──

    def _peers(self, sic: str) -> Floats:
        code = int(sic or 0)
        for digits, _ in INDUSTRIES:
            found = self._industry.get((digits, code // 10 ** (SIC_DIGITS - digits)))
            if found is not None:
                return found
        return self._market

    def _owns(self, cik: int, ticker: str, session: date) -> bool:
        """Whether the ticker was the company's on a session: another's bars are not its own."""
        taken = self._taken.get(ticker)
        return taken is None or (session >= taken) == (self._owner[ticker] == cik)

    def listed(self, cik: int) -> Share | None:
        """Today's most traded share of the company, from the store."""
        if cik not in self._listed:
            best: tuple[float, Share] | None = None
            for ticker in self._tickers.get(cik, ()):
                close, growth, volume = (np.full(self.n, np.nan) for _ in range(3))
                for row in self._store.execute(
                    "SELECT session, close, volume, change FROM stock_bars WHERE symbol = ?",
                    (ticker,),
                ):
                    n = self.at.get(date.fromisoformat(row["session"]))
                    if n is not None and self._owns(cik, ticker, self.sessions[n]):
                        close[n] = row["close"]
                        volume[n] = np.nan if row["volume"] is None else row["volume"]
                        growth[n] = np.nan if row["change"] is None else math.log1p(row["change"])
                value = float(np.nansum(close * volume))
                if np.isfinite(close).sum() >= MIN_CLOSES and (best is None or value > best[0]):
                    best = value, Share(ticker, close, growth, volume)
            self._listed[cik] = None if best is None else best[1]
        return self._listed[cik]

    def _symbol_then(self, cik: int, day: date) -> str | None:
        """The ticker the company gave on its Forms 4 nearest ``day``, else its first today."""
        given = self._symbols.get(cik)
        if given:
            month = day.year * MONTHS_A_YEAR + day.month
            nearest, _ = min(given, key=lambda key: (abs(key[1] - month), -given[key]))
            return plain(re.split(r"[,;/ ]", nearest.split(":")[-1].strip('()" '))[0])
        tickers = self._companies[cik].tickers
        return plain(tickers[0]) if tickers else None

    def gone(self, cik: int, day: date) -> Share | None:
        """The share the company named at the time, from the SEC's fails-to-deliver files."""
        symbol = self._symbol_then(cik, day)
        words = set(re.findall(r"\w{3,}", " ".join(self._companies[cik].names).upper()))
        if (
            symbol is None
            or symbol not in self._failed
            or not any(word[:NAME_LETTERS] in self._called[symbol] for word in words - COMMON)
        ):
            return None
        if symbol not in self._gone:
            close, growth = np.full(self.n, np.nan), np.full(self.n, np.nan)
            before: tuple[float, str] | None = None
            for stated, (price, cusip) in sorted(self._failed[symbol].items()):
                n = bisect.bisect_left(self.sessions, compact_day(stated)) - 1
                if n < 0:
                    continue
                close[n] = price
                if before is not None:
                    times = price / before[0]
                    whole = round(times)
                    if cusip != before[1] and whole > 1 and abs(times / whole - 1) < SPLIT_SLACK:
                        times /= whole
                    growth[n] = math.log(times)
                before = price, cusip
            volume = self._off[symbol] * OFF_EXCHANGE
            self._gone[symbol] = Share(symbol, close, growth, np.where(volume > 0, volume, np.nan))
        return self._gone[symbol]

    # ── an event ──

    def priced(
        self,
        event: Event,
        stated: Mapping[str, Sequence[Stated]],
        *,
        horizons: Sequence[int],
        wait: int,
    ) -> Priced:
        """An event's price, facts and outcomes; ``wait`` is the sessions a gone share may take."""
        new = event.kind in NEW
        first = bisect.bisect_right(self.sessions, event.filed)
        held, source = self.listed(event.cik), "listed"
        if held is not None and not new:
            near = held.close[max(0, first - wait) : first + wait]
            held = held if np.isfinite(near).any() else None
        if held is None:
            held, source = self.gone(event.cik, event.filed), "gone"
        if held is None:
            return Priced(None)
        where: Source = "listed" if source == "listed" else "gone"
        known = np.isfinite(held.close)
        if event.kind == "spin" and known[:first].sum() > TRADED_BEFORE:  # it already traded
            return Priced(where, held.symbol)
        after = np.flatnonzero(known[first : None if new else first + wait + 1])
        if not len(after):
            return Priced(where, held.symbol)
        entry = first + int(after[0])
        back = max(0, first - PRICE_BACK)
        earlier = np.flatnonzero(known[back:first])
        price = float(held.close[back + earlier[-1] if len(earlier) and not new else entry])
        path = np.cumsum(np.nan_to_num(held.growth))
        facts = _reported(stated, event.filed.isoformat(), price)
        if not new:
            span = slice(max(0, first - TRADED_SESSIONS), first)
            closes = np.where(known[span], held.close[span], price)
            traded = closes * held.volume[span]
            facts["traded"] = float(np.nanmean(traded)) if np.isfinite(traded).any() else 0.0
        facts |= _moved(held, path, known, first, MIN_CHANGES[where])
        peers = self._peers(self._companies[event.cik].sic)
        paths = {}
        for horizon in horizons:
            end = entry + horizon
            if end < self.n and known[entry + 1 : end + 1].any():
                growth = float(path[end] - path[entry])
                paths[horizon] = HorizonPath(
                    end=self.sessions[end],
                    growth=growth,
                    own=growth - float(peers[end] - peers[entry]),
                    stopped=not known[max(entry + 1, end - wait) : end + 1].any(),
                )
        return Priced(where, held.symbol, price, self.sessions[entry], facts, paths)


def _reported(
    stated: Mapping[str, Sequence[Stated]], filed: str, price: float
) -> dict[ReadingFact, float]:
    """The value and the equity over it, from what the company had reported by ``filed``: the best
    share count it gives, the newest."""
    facts: dict[ReadingFact, float] = {}
    for tag, rows in stated.items():
        counts = [row for row in rows if row[0] <= filed and row[2] > 0]
        if tag != EQUITY and counts and "value" not in facts:
            newest = max(counts)[:2]
            facts["value"] = max(row[2] for row in counts if row[:2] == newest) * price
    equity = [row for row in stated.get(EQUITY, ()) if row[0] <= filed]
    if equity and facts.get("value"):
        facts["book"] = max(equity)[2] / facts["value"]
    return facts


def _moved(
    held: Share, path: Floats, known: npt.NDArray[np.bool_], first: int, least: int
) -> dict[ReadingFact, float]:
    """The returns and the volatility up to the session before ``first``."""
    facts: dict[ReadingFact, float] = {}
    last = first - 1
    if last < MONTH_SESSIONS:
        return facts
    facts["last_month"] = float(path[last] - path[last - MONTH_SESSIONS])
    facts["filing_day"] = float(path[last] - path[last - 1])
    if last >= YEAR_SESSIONS and known[last - YEAR_SESSIONS : last - YEAR_SLACK].any():
        facts["momentum"] = float(path[last - MONTH_SESSIONS] - path[last - YEAR_SESSIONS])
    daily = held.growth[max(0, first - VOLATILITY_SESSIONS) : first]
    daily = daily[np.isfinite(daily)]
    if len(daily) >= least:
        facts["volatility"] = float(daily.std() * math.sqrt(YEAR_SESSIONS))
    return facts
