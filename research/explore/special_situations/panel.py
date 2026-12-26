"""Price every event, today's companies and those that are gone, and count them.

Exploration (DECISIONS D64): outside the coverage floor and never evidence. No model is asked.

**Prices.** A company Yahoo still serves: the exam's store (closes as quoted that day and daily
total returns, D226). One it does not: the closes in the SEC's fails-to-deliver files, found by the
ticker the company itself gave on its Forms 4 at the time and accepted only if the file's name for
the share matches the company's. A file's price is the close of the session before its date; a
share has one about every fourth session. A new share number (CUSIP) with a price a whole number
of times the last is a reverse split and is undone. Dividends of such a company are not seen.

**Entry.** The close of the first session after the filing's date, for a new share the first close
it ever has, and for a gone company the first within ten sessions. **Outcome.** The log total
return over 20, 65 and 130 sessions from there; a share that stops trading keeps its last price.
``own`` is that less the equally weighted return of its industry's listed shares (three SIC digits
with fifteen names, else two with ten, else all) over the same sessions.

**Facts**, all known on the filing's date: company value (shares last reported times the last
price, a new share's first), average value traded a day over 20 sessions (none for a new share),
last month, twelve months to one month ago, volatility over 63 sessions, reported equity over
value, and the return of the filing's own session. A gone company's volume is FINRA's count times
``OFF_EXCHANGE``, the median ratio of all volume to it on the shares both sources have.

Usage: python -I panel.py <data dir> <store.sqlite3> <counts.json>   (half a minute)
"""

import bisect
import hashlib
import json
import math
import pickle
import re
import sqlite3
import sys
import zipfile
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

import numpy as np

HORIZONS = (20, 65, 130)
#: The account's floors for a share (``stocks.screen``, ``thesis.liquidity``, ``costs``).
LEAST_PRICE, LEAST_TRADED = 1.0, 70_000.0
SMALL = 2e9
SIZES = (("micro", 3e8), ("small", SMALL), ("mid", 1e10), ("large", math.inf))
OFF_EXCHANGE = 2.6
WAIT = 10
#: After Gemma 4's cutoff (January 2025) and after Gemini's (March 2026), H15's margin.
AFTER, LATER = date(2025, 3, 3), date(2026, 5, 4)
BEFORE = date(2024, 9, 24)
#: Words that say nothing of whose share it is.
COMMON = {"INC", "CORP", "LTD", "THE", "HOLDINGS", "GROUP", "COMPANY", "COM", "PLC", "TRUST"}


def plain(symbol: str) -> str:
    return re.sub("[^A-Z0-9]", "", symbol.upper())


class Prices:
    def __init__(self, folder: Path, store: Path, companies: dict, symbols: dict) -> None:
        self.db = sqlite3.connect(f"file:{store}?mode=ro", uri=True)
        read = "select session from stock_bars where symbol = 'AAPL' and session >= '2022-02-04'"
        self.sessions = [date.fromisoformat(s) for (s,) in self.db.execute(f"{read} order by 1")]
        self.at = {day: n for n, day in enumerate(self.sessions)}
        self.n = len(self.sessions)
        self.companies, self.symbols = companies, symbols
        self.tickers = defaultdict(list)
        for ticker, cik in self.db.execute("select ticker, cik from stock_names"):
            self.tickers[cik].append(ticker)
        self.held: dict = {}
        self._fails(folder)
        self._volume(folder)
        self._industries()

    def _fails(self, folder: Path) -> None:
        self.failed: dict[str, dict] = defaultdict(dict)
        self.called: dict[str, str] = defaultdict(str)
        for path in sorted((folder / "fails").glob("*.zip")):
            with zipfile.ZipFile(path) as archive:
                text = archive.read(archive.namelist()[0]).decode("latin-1")
            for line in text.splitlines()[1:]:
                parts = line.split("|")
                if len(parts) < 6 or not re.fullmatch(r"\d*\.?\d+", parts[5]):
                    continue
                price = float(parts[5])
                if price > 0:
                    self.failed[parts[2]][parts[0]] = (price, parts[1])
                    if parts[4] not in self.called[parts[2]]:
                        self.called[parts[2]] += " " + parts[4]

    def _volume(self, folder: Path) -> None:
        wanted = {plain(s) for given in self.symbols.values() for s, _ in given}
        wanted |= {plain(t) for held in self.companies.values() for t in held["tickers"]}
        self.off = defaultdict(lambda: np.zeros(self.n, np.float32))
        for path in (folder / "volume").iterdir():
            name = path.stem
            n = self.at.get(date(int(name[:4]), int(name[4:6]), int(name[6:])))
            if n is None:
                continue
            for line in path.read_text("latin-1").splitlines():
                parts = line.split("|")
                if len(parts) > 4 and parts[0] == name and plain(parts[1]) in wanted:
                    self.off[plain(parts[1])][n] += float(parts[4])

    def _industries(self) -> None:
        sic = dict(self.db.execute("select cik, sic from stock_companies"))
        names = [
            (ticker, int(sic[cik]))
            for cik, tickers in self.tickers.items()
            if sic.get(cik)
            for ticker in tickers
        ]
        place = {ticker: n for n, (ticker, _) in enumerate(names)}
        change = np.full((len(names), self.n), np.nan, np.float32)
        read = "select symbol, session, change from stock_bars where change is not null"
        for symbol, session, value in self.db.execute(read):
            row, column = place.get(symbol), self.at.get(date.fromisoformat(session))
            if row is not None and column is not None:
                change[row, column] = min(0.5, max(-0.5, value))

        def path(mask: np.ndarray) -> np.ndarray:
            return np.cumsum(np.log1p(np.nan_to_num(np.nanmean(change[mask], 0))))

        self.market = path(np.ones(len(names), bool))
        self.industry = {}
        for digits, least in ((3, 15), (2, 10)):
            code = np.array([s // 10 ** (4 - digits) for _, s in names])
            for value, count in zip(*np.unique(code, return_counts=True), strict=True):
                if count >= least:
                    self.industry[digits, int(value)] = path(code == value)

    def peers(self, sic: str) -> np.ndarray:
        code = int(sic or 0)
        three = self.industry.get((3, code // 10))
        return three if three is not None else self.industry.get((2, code // 100), self.market)

    def listed(self, cik: int) -> tuple | None:
        """Today's most traded share of the company, from the store."""
        if cik not in self.held:
            best = None
            for ticker in self.tickers.get(cik, ()):
                close, growth, volume = (np.full(self.n, np.nan) for _ in range(3))
                read = "select session, close, volume, change from stock_bars where symbol = ?"
                for session, price, traded, change in self.db.execute(read, (ticker,)):
                    n = self.at.get(date.fromisoformat(session))
                    if n is not None:
                        close[n] = price
                        volume[n] = np.nan if traded is None else traded
                        growth[n] = np.nan if change is None else math.log1p(change)
                value = np.nansum(close * volume)
                if np.isfinite(close).sum() >= 5 and (best is None or value > best[0]):
                    best = (value, close, growth, volume)
            self.held[cik] = best and best[1:]
        return self.held[cik]

    def gone(self, cik: int, day: date) -> tuple | None:
        """The share the company named at the time, from the SEC's fails-to-deliver files."""
        given = self.symbols.get(cik)
        if given:
            month = day.year * 12 + day.month

            def apart(key: tuple[str, str]) -> tuple[int, int]:
                return abs(int(key[1][:4]) * 12 + int(key[1][5:]) - month), -given[key]

            nearest = min(given, key=apart)[0]
            symbol = plain(re.split(r"[,;/ ]", nearest.split(":")[-1].strip('()" '))[0])
        elif self.companies[cik]["tickers"]:
            symbol = plain(self.companies[cik]["tickers"][0])
        else:
            return None
        names = " ".join(self.companies[cik]["names"]).upper()
        words = set(re.findall(r"\w{3,}", names))
        if symbol not in self.failed or not any(
            word[:4] in self.called[symbol] for word in words - COMMON
        ):
            return None
        if symbol not in self.held:
            close, growth = np.full(self.n, np.nan), np.full(self.n, np.nan)
            before = None
            for stated, (price, cusip) in sorted(self.failed[symbol].items()):
                on = date(int(stated[:4]), int(stated[4:6]), int(stated[6:]))
                n = bisect.bisect_left(self.sessions, on) - 1
                if n < 0:
                    continue
                close[n] = price
                if before is not None:
                    times = price / before[0]
                    whole = round(times)
                    if cusip != before[1] and whole >= 2 and abs(times / whole - 1) < 0.35:
                        times /= whole
                    growth[n] = math.log(times)
                before = (price, cusip)
            volume = self.off[symbol] * OFF_EXCHANGE
            self.held[symbol] = (close, growth, np.where(volume > 0, volume, np.nan))
        return self.held[symbol]


def priced(event: dict, prices: Prices) -> dict:
    row = dict(event)
    company = prices.companies[event["cik"]]
    first = bisect.bisect_right(prices.sessions, event["day"])
    new = event["kind"] in ("spin", "exit")
    held, row["source"] = prices.listed(event["cik"]), "listed"
    if held is not None and not new:
        near = held[0][max(0, first - WAIT) : first + WAIT]
        held = held if np.isfinite(near).any() else None
    if held is None:
        held, row["source"] = prices.gone(event["cik"], event["day"]), "gone"
    if held is None:
        return row | {"source": None}
    close, growth, volume = held
    known = np.isfinite(close)
    if event["kind"] == "spin" and known[:first].sum() > 20:  # it already traded: no spin-off
        return row
    after = np.flatnonzero(known[first : None if new else first + WAIT + 1])
    if not len(after):
        return row
    entry = first + int(after[0])
    path = np.cumsum(np.nan_to_num(growth))
    peers = prices.peers(company["sic"])
    earlier = np.flatnonzero(known[max(0, first - 40) : first])
    shown = close[max(0, first - 40) + earlier[-1]] if len(earlier) and not new else close[entry]
    row |= {"entry": prices.sessions[entry], "price": float(shown), "sic": company["sic"]}
    if not new:
        span = slice(max(0, first - 20), first)
        traded = np.where(np.isfinite(close[span]), close[span], shown) * volume[span]
        row["traded"] = float(np.nanmean(traded)) if np.isfinite(traded).any() else 0.0
    filed = event["day"].isoformat()
    for tag in (t for t in company["stated"] if t != "StockholdersEquity"):
        rows = [r for r in company["stated"][tag] if r[0] <= filed and r[2] > 0]
        if rows and "value" not in row:
            row["value"] = max(r[2] for r in rows if r[:2] == max(rows)[:2]) * row["price"]
    equity = [r for r in company["stated"].get("StockholdersEquity", ()) if r[0] <= filed]
    if equity and row.get("value"):
        row["book"] = max(equity)[2] / row["value"]
    if first > 21:
        last = first - 1
        row["month"] = float(path[last] - path[last - 21])
        row["filing_day"] = float(path[last] - path[last - 1])
        if last >= 252 and known[last - 252 : last - 200].any():
            row["momentum"] = float(path[last - 21] - path[last - 252])
        daily = growth[max(0, last - 62) : last + 1]
        daily = daily[np.isfinite(daily)]
        if len(daily) >= (41 if row["source"] == "listed" else 8):
            row["volatility"] = float(daily.std() * math.sqrt(252))
    for horizon in HORIZONS:
        end = entry + horizon
        if end < prices.n and known[entry + 1 : end + 1].any():
            row[f"growth_{horizon}"] = float(path[end] - path[entry])
            row[f"own_{horizon}"] = row[f"growth_{horizon}"] - float(peers[end] - peers[entry])
            row[f"end_{horizon}"] = prices.sessions[end]
            row[f"stopped_{horizon}"] = not known[max(entry + 1, end - WAIT) : end + 1].any()
    return row


def size(row: dict) -> str:
    value = row.get("value")
    return next(name for name, top in SIZES if value < top) if value else "unknown"


def tradeable(row: dict) -> bool:
    """Above the account's floors; a new share has no average yet and passes on its price."""
    return row.get("price", 0) >= LEAST_PRICE and row.get("traded", LEAST_TRADED) >= LEAST_TRADED


def counted(rows: list[dict]) -> dict:
    kinds = sorted({row["kind"] for row in rows})
    table = {}
    for kind in [*kinds, "all"]:
        of = [row for row in rows if kind in (row["kind"], "all")]
        can = [row for row in of if tradeable(row)]
        table[kind] = {
            "events": len(of),
            "no_price_source": sum(row["source"] is None for row in of),
            "priced": sum("price" in row for row in of),
            "tradeable": len(can),
            "tradeable_no_longer_at_yahoo": sum(row["source"] == "gone" for row in can),
            "tradeable_by_size": dict(sorted(Counter(map(size, can)).items())),
            "graded_65": sum("growth_65" in row for row in can),
            "stopped_trading_within_65": sum(bool(row.get("stopped_65")) for row in can),
        }
    return table


def agreement(rows: list[dict], prices: Prices) -> dict:
    """How the gone companies' source does on companies both sources have."""
    ours, theirs, wait, ratio, missing = [], [], [], [], 0
    for row in rows:
        if row["source"] != "listed" or "growth_65" not in row or row["kind"] in ("spin", "exit"):
            continue
        other = prices.gone(row["cik"], row["day"])
        first = prices.at[row["entry"]]
        near = [] if other is None else np.flatnonzero(np.isfinite(other[0][first : first + 11]))
        if not len(near) or first + int(near[0]) + 65 >= prices.n:
            missing += 1
            continue
        entry, path = first + int(near[0]), np.cumsum(np.nan_to_num(other[1]))
        ours.append(row["growth_65"])
        theirs.append(path[entry + 65] - path[entry])
        wait.append(int(near[0]))
        listed = prices.listed(row["cik"])[2][first - 20 : first]
        ratio.append(np.nanmean(listed) / np.nanmean(other[2][first - 20 : first]) * OFF_EXCHANGE)
    gap = np.abs(np.array(ours) - np.array(theirs))
    return {
        "compared": len(ours),
        "without": missing,
        "correlation": round(float(np.corrcoef(ours, theirs)[0, 1]), 3),
        "median_gap": round(float(np.median(gap)), 3),
        "gap_90": round(float(np.quantile(gap, 0.9)), 3),
        "mean_wait_sessions": round(float(np.mean(wait)), 1),
        "volume_over_finra": round(float(np.nanmedian(ratio)), 2),
    }


def main() -> None:
    folder, store, out = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    held = pickle.loads((folder / "events.pkl").read_bytes())
    prices = Prices(folder, store, held["companies"], held["symbols"])
    rows = [priced(event, prices) for event in held["events"]]
    (folder / "panel.pkl").write_bytes(pickle.dumps(rows))
    last = prices.sessions[-1]
    listed = "\n".join(f"{r['day']},{r['kind']},{r['cik']},{r['accession']}" for r in rows)
    found = {
        "read_to": str(last),
        "events_sha256": hashlib.sha256(listed.encode()).hexdigest(),
        "after_january_2025": counted([r for r in rows if r["day"] >= AFTER]),
        "of_them_after_march_2026": counted([r for r in rows if r["day"] >= LATER]),
        "before_ended_by_december_2024": counted([r for r in rows if r["day"] <= BEFORE]),
        "price_source_of_the_gone": agreement([r for r in rows if r["day"] >= AFTER], prices),
        "months": round((last - AFTER) / timedelta(days=30.44), 1),
    }
    out.write_text(json.dumps(found, indent=1) + "\n", "utf-8")
    print(json.dumps(found["after_january_2025"]["all"]), found["price_source_of_the_gone"])


if __name__ == "__main__":
    main()
