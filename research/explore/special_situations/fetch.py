"""Fetch the free public files the special-situations count reads.

Exploration (DECISIONS D64): outside the coverage floor and never evidence. No model is asked.

Every source is free and keeps what later disappeared: the SEC's whole-company files (every filer's
filings and reported facts), its quarterly form index, its insider data sets (the ticker each issuer
gave on each Form 4), its fails-to-deliver files (a close of any share that failed to settle that
day, listed today or not), its full-text search, and FINRA's daily volume by share. Two euro series
come from Yahoo through ``yfinance``.

A file already there is not asked for again. The SEC wants ``SEC_USER_AGENT`` (a contact string)
and at most ten requests a second.

Usage: python -I fetch.py <data dir> <last day, YYYY-MM-DD>   (about 4 GB, five minutes)
"""

import json
import os
import pickle
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

SEC = "https://www.sec.gov"
BULK = {
    "submissions.zip": f"{SEC}/Archives/edgar/daily-index/bulkdata/submissions.zip",
    "companyfacts.zip": f"{SEC}/Archives/edgar/daily-index/xbrl/companyfacts.zip",
}
INDEX = SEC + "/Archives/edgar/full-index/{}/QTR{}/master.gz"
FAILS = f"{SEC}/data-research/sec-markets-data/fails-deliver-data"
INSIDERS = f"{SEC}/data-research/sec-markets-data/insider-transactions-data-sets"
VOLUME = "https://cdn.finra.org/equity/regsho/daily/CNMSshvol{}.txt"
SEARCH = "https://efts.sec.gov/LATEST/search-index?"
FIRST = date(2023, 1, 3)
PAUSE = 0.13
#: The phrases of an 8-K that announce each situation.
PHRASES = {
    "buyback": (
        "new share repurchase program",
        "new stock repurchase program",
        "approved a share repurchase program",
        "approved a stock repurchase program",
        "authorized a share repurchase program",
        "authorized a stock repurchase program",
        "authorized the repurchase of up to",
        "approved the repurchase of up to",
        "new share repurchase authorization",
        "new stock repurchase authorization",
        "authorized a new share repurchase",
        "authorized a new stock repurchase",
        "share buyback program",
        "stock buyback program",
    ),
    "sale_closed": (
        "completed the sale of",
        "completed the divestiture of",
        "completed the previously announced sale of",
        "completed the disposition of",
        "closing of the sale of",
        "completed its sale of",
        "completed its previously announced sale of",
        "consummated the sale of",
    ),
    "sale_agreed": (
        "agreement to sell its",
        "definitive agreement to sell",
        "agreed to sell its",
    ),
    "exit": (
        "emerged from chapter 11",
        "emergence from chapter 11",
        "plan became effective",
        "successfully emerged",
        "effective date of the plan",
    ),
}
_lock = threading.Lock()
_last = [0.0]


def get(url: str, agent: str) -> bytes:
    for attempt in range(6):
        with _lock:
            wait = _last[0] + PAUSE - time.time()
            if wait > 0:
                time.sleep(wait)
            _last[0] = time.time()
        try:
            request = urllib.request.Request(url, headers={"User-Agent": agent})
            with urllib.request.urlopen(request, timeout=600) as answer:
                return answer.read()
        except urllib.error.HTTPError as error:
            if error.code in (403, 404):
                raise
            time.sleep(2**attempt)
        except urllib.error.URLError, TimeoutError:
            time.sleep(2**attempt)
    raise RuntimeError(f"gave up on {url}")


def keep(url: str, path: Path, agent: str) -> None:
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            body = get(url, agent)
        except urllib.error.HTTPError:  # a day without a session, a quarter not begun
            return
        path.write_bytes(body)


def links(page: str, pattern: str, agent: str) -> list[str]:
    return sorted(set(re.findall(pattern, get(page, agent).decode("utf-8", "replace"))))


def quarters(last: date) -> list[tuple[date, date]]:
    starts = [date(y, m, 1) for y in range(FIRST.year, last.year + 1) for m in (1, 4, 7, 10)]
    ends = [*(s - timedelta(1) for s in starts[1:]), date(last.year, 12, 31)]
    return [(s, min(e, last)) for s, e in zip(starts, ends, strict=True) if s <= last]


def search(kind: str, phrase: str, start: date, end: date, agent: str) -> list[tuple]:
    """Every 8-K hit of a phrase: its kind, accession, companies, day, items and document."""
    found: list[tuple] = []
    while True:
        query = {
            "q": f'"{phrase}"',
            "forms": "8-K",
            "dateRange": "custom",
            "startdt": start,
            "enddt": end,
            "from": len(found),
        }
        hits = json.loads(get(SEARCH + urllib.parse.urlencode(query), agent))["hits"]
        for hit in hits["hits"]:
            of = hit["_source"]
            companies = tuple(int(c) for c in of["ciks"])
            items = tuple(of["items"] or ())
            found.append((kind, of["adsh"], companies, of["file_date"], items, of["file_type"]))
        if len(found) >= hits["total"]["value"] or not hits["hits"]:
            return found


def main() -> None:
    out, last = Path(sys.argv[1]), date.fromisoformat(sys.argv[2])
    agent = os.environ["SEC_USER_AGENT"]
    out.mkdir(parents=True, exist_ok=True)
    jobs = [(url, out / name, agent) for name, url in BULK.items()]
    spans = quarters(last)
    for start, _ in spans:
        name = f"index/master_{start.year}_{(start.month + 2) // 3}.gz"
        jobs.append((INDEX.format(start.year, (start.month + 2) // 3), out / name, agent))
    years = "|".join(str(y) for y in range(FIRST.year, last.year + 1))
    for link in links(FAILS, rf'href="([^"]*cnsfails(?:{years})[^"]*\.zip)"', agent):
        jobs.append((SEC + link, out / "fails" / Path(link).name, agent))
    for link in links(INSIDERS, rf'href="([^"]*(?:{years})q\d_form345\.zip)"', agent):
        jobs.append((SEC + link, out / "insiders" / Path(link).name, agent))
    for n in range((last - FIRST).days + 1):
        day = FIRST + timedelta(n)
        if day.weekday() < 5:
            url = VOLUME.format(day.strftime("%Y%m%d"))
            jobs.append((url, out / "volume" / f"{day:%Y%m%d}.txt", "research-script/1.0"))
    asked = [
        (kind, phrase, start, end, agent)
        for kind, phrases in PHRASES.items()
        for phrase in phrases
        for start, end in spans
    ]
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda job: keep(*job), jobs))
        if not (out / "search.pkl").exists():
            rows = [row for found in pool.map(lambda a: search(*a), asked) for row in found]
            (out / "search.pkl").write_bytes(pickle.dumps(rows))
    import yfinance

    for symbol, name in (("EUNL.DE", "world_fund"), ("EURUSD=X", "eurusd")):
        path = out / f"{name}.csv"
        if not path.exists():
            held = yfinance.Ticker(symbol).history(start="2022-12-01", auto_adjust=False)
            path.write_text(
                "".join(f"{day:%Y-%m-%d},{close}\n" for day, close in held["Adj Close"].items())
            )
    for folder in ("index", "fails", "insiders", "volume"):
        print(folder, len(list((out / folder).iterdir())))


if __name__ == "__main__":
    main()
