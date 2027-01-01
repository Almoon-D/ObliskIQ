"""A small world for the exam on companies' filings (H20): the locked registration cut to few
events and questions, some forty made-up companies with their filings, insiders, reported values and
prices in the shapes the SEC, FINRA and Yahoo publish them, and a model whose answers know as much
as the test says.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import bisect
import dataclasses
import functools
import gzip
import hashlib
import io
import json
import math
import random
import re
import zipfile
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import httpx
import yaml

from obliskiq.config import ObliskConfig
from obliskiq.research.prereg import load_any
from obliskiq.research.prereg_forward_fund import ForwardFundSpec
from obliskiq.research.prereg_reading import AnalystReadingSpec
from obliskiq.research.replay.read_events import PHRASES, Announced
from obliskiq.research.replay.read_panel import CLOCK, Priced
from obliskiq.research.replay.read_sources import Files, asked_events, fix_parts
from obliskiq.scoreboard.rules import READING_FUND_PATH, READING_PATH
from obliskiq.store import Store, open_replay_store
from obliskiq.store.reading import ReadingEvent, save_text
from obliskiq.store.sources import record_target

MODEL, MODEL_ID = "gemma_4_31b", "gemma-4-31b-it"
FIRST_SESSION, LAST_SESSION = date(2022, 2, 4), date(2026, 5, 29)
#: The small registration's windows.
FIRST_LAST, FIRST_READ = date(2025, 8, 29), date(2025, 12, 8)
SECOND_LAST, SECOND_READ = date(2025, 11, 28), date(2026, 3, 9)
RELEASED = date(2025, 6, 2)
#: Every file is held and both windows are over.
NOW = datetime(2026, 5, 30, 12, tzinfo=UTC)
APPLE = 320193
GEMINI = "https://generativelanguage.googleapis.com/v1beta"
COMPLETIONS = f"{GEMINI}/openai/chat/completions"
FUND, EURO = "EUNL.DE", "EURUSD=X"
#: The registration's hits by page, few enough that a quarter needs more than one.
PAGE = 3


def small_front(repo_root: Path) -> dict[str, Any]:
    """The registration's front matter with shorter windows, fewer events and questions."""
    text = (repo_root / READING_PATH).read_text(encoding="utf-8")
    data = yaml.safe_load(text.split("---\n")[1])
    data["model"]["weights_public_from"] = RELEASED
    data["groups"][0] |= {"last_filed": FIRST_LAST, "read_from": FIRST_READ}
    data["groups"][1] |= {"last_filed": SECOND_LAST, "read_from": SECOND_READ}
    data["question"]["first_check"] |= {"events": 4, "min_valid": 3}
    data["question"]["least_calls_a_day"] = 3
    data["statistic"]["min_months"] = 4
    data["probe"] |= {
        "quarters": ["2025Q1", "2025Q2"],
        "control_quarters": ["2024Q1"],
        "questions_per_quarter": 12,
        "questions_a_call": 12,
        "seed": 24,
    }
    return data


def small_spec(repo_root: Path, **changes: Any) -> AnalystReadingSpec:
    return AnalystReadingSpec.model_validate(small_front(repo_root) | changes)


def write_registration(repo_root: Path, target: Path) -> Path:
    """The small registration, with the locked one's prose, locked as it is written, and the second
    comparison with the fund beside it."""
    _locked(target, small_front(repo_root), load_any(repo_root / READING_PATH).body)
    _locked(
        target.with_name(READING_FUND_PATH.name),
        small_forward(repo_root, hashlib.sha256(target.read_bytes()).hexdigest()),
        load_any(repo_root / READING_FUND_PATH).body,
    )
    return target


def _locked(target: Path, front: dict[str, Any], body: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump(front, sort_keys=False, allow_unicode=True)
    target.write_text(f"---\n{text}---\n{body}\n", encoding="utf-8")
    lock = {
        "file": target.name,
        "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
        "merge_commit": "0" * 40,
    }
    target.with_suffix(".lock").write_text(json.dumps(lock), encoding="utf-8")


def small_forward(repo_root: Path, exam_sha256: str) -> dict[str, Any]:
    """The second comparison with the fund, for a window of few events."""
    text = (repo_root / READING_FUND_PATH).read_text(encoding="utf-8")
    data = yaml.safe_load(text.split("---\n")[1])
    data["yardstick_of"]["sha256"] = exam_sha256
    data["rule"]["least_events"] = 20
    return data


def forward_spec(repo_root: Path) -> ForwardFundSpec:
    return ForwardFundSpec.model_validate(small_forward(repo_root, "0" * 64))


# ── the companies ──


def weekdays(first: date, last: date) -> list[date]:
    days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
    return [day for day in days if day.weekday() < 5]


SESSIONS = weekdays(FIRST_SESSION, LAST_SESSION)


def ticker(n: int) -> str:
    """The share of the ``n``-th listed company: letters alone, as ordinary shares are."""
    return f"L{chr(65 + n // 26)}{chr(65 + n % 26)}"


@dataclass
class Bar:
    session: date
    close: float
    volume: float
    change: float | None


@dataclass
class Made:
    """A made-up company."""

    cik: int
    name: str
    sic: str
    tickers: list[str]
    #: Whether Yahoo and the replay's store hold its share.
    listed: bool = True
    former: list[dict[str, str | None]] = field(default_factory=list)
    kind: str = "operating"
    shares: float = 2e7
    #: Its filings: form, day, items, accession.
    filings: list[tuple[str, date, str, str]] = field(default_factory=list)
    bars: list[Bar] = field(default_factory=list)


@dataclass
class Bought:
    """A Form 4 with a purchase."""

    cik: int
    symbol: str
    day: date
    accession: str
    owner: str
    relation: str
    title: str
    trades: list[tuple[str, str, str]]


def _walk(seed: int, days: list[date], *, start: float = 20.0) -> list[Bar]:
    rng = random.Random(seed)
    drift, close = rng.gauss(0, 0.0008), start
    bars = [Bar(days[0], close, rng.uniform(1e5, 1e6), None)]
    for day in days[1:]:
        change = rng.gauss(drift, 0.02)
        close *= 1 + change
        bars.append(Bar(day, close, rng.uniform(1e5, 1e6), change))
    return bars


def _zip(files: Mapping[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return buffer.getvalue()


def quarter(day: date) -> tuple[int, int]:
    return day.year, (day.month + 2) // 3


def _table(columns: list[str], rows: list[list[object]]) -> str:
    lines = ["\t".join(columns), *("\t".join(str(cell) for cell in row) for row in rows)]
    return "\n".join(lines) + "\n"


class World:
    """The companies and every file about them."""

    def __init__(self) -> None:
        self.companies: dict[int, Made] = {}
        self.bought: list[Bought] = []
        #: The full-text search's hits: what they announce, accession, company, day, items, type.
        self.hits: list[tuple[Announced, str, int, date, list[str], str]] = []
        #: The fails-to-deliver files' rows: day, share number, symbol, quantity, name, price.
        self.failed: list[tuple[date, str, str, str, str, str]] = []
        self.off: dict[date, list[tuple[str, float]]] = defaultdict(list)
        #: A day on which every company reports other figures, if any.
        self.reported: date | None = None
        self._numbers = 0
        self._listed_ones()
        self._gone_ones()
        self._new_ones()
        self._left_out()
        for n, symbol in enumerate((FUND, EURO)):
            bars = _walk(900 + n, SESSIONS, start=[80.0, 1.1][n])
            scale = 0.25  # calmer than a share
            close = bars[0].close
            for bar in bars[1:]:
                assert bar.change is not None
                bar.change *= scale
                close *= 1 + bar.change
                bar.close = close
            setattr(self, ("fund", "euro")[n], bars)
            del symbol

    fund: list[Bar]
    euro: list[Bar]

    # ── making it ──

    def _accession(self) -> str:
        self._numbers += 1
        return f"0001000000-25-{self._numbers:06d}"

    def company(self, made: Made) -> Made:
        self.companies[made.cik] = made
        self.file(made, "10-K", date(2023, 3, 1))
        self.file(made, "10-Q", date(2025, 11, 5))
        return made

    def file(self, made: Made, form: str, day: date, items: str = "") -> str:
        accession = self._accession()
        made.filings.append((form, day, items, accession))
        return accession

    def announce(
        self, made: Made, what: Announced, day: date, items: str, *, document: str = "8-K"
    ) -> str:
        accession = self.file(made, "8-K", day, items)
        self.hits.append((what, accession, made.cik, day, items.split(","), document))
        return accession

    def cluster(self, made: Made, day: date, *, symbol: str | None = None) -> None:
        for n in range(3):
            self.bought.append(
                Bought(
                    cik=made.cik,
                    symbol=symbol or made.tickers[0],
                    day=day + timedelta(days=n),
                    accession=self._accession(),
                    owner=f"77{n}",
                    relation=("Director", "Officer", "Director,TenPercentOwner")[n],
                    title="Chief Financial Officer" if n == 1 else "",
                    trades=[("P", "1000", "12.5"), ("S", "10", "13"), ("P", "", "12.5")],
                )
            )

    def _listed_ones(self) -> None:
        for n in range(36):
            rng = random.Random(n)
            sic = "3571" if n < 16 else f"28{n % 10}4" if n < 30 else "7372"
            made = self.company(
                Made(
                    cik=1000 + n,
                    name=f"Alpha{n:02d} Works Inc",
                    sic=sic,
                    tickers=[ticker(n)],
                    shares=rng.choice([5e6, 2e7, 8e7, 3e8]),
                    bars=_walk(n, SESSIONS, start=rng.uniform(5, 60)),
                )
            )
            self.announce(made, "buyback", date(2024, 1, 8) + timedelta(days=2 * n), "8.01")
            day = date(2025, 3, 3) + timedelta(days=(5 * n) % 170)
            self.announce(made, "buyback", day, "8.01,9.01")
            day = date(2025, 3, 4) + timedelta(days=(7 * n + 40) % 170)
            what, items = "buyback", "2.02,9.01"
            self.announce(made, what, day, items, document="EX-99.1")  # type: ignore[arg-type]
            if n % 2:
                day = date(2025, 3, 5) + timedelta(days=(11 * n + 80) % 170)
                self.announce(made, "sale_closed", day, "2.01")
                self.announce(made, "sale_agreed", day + timedelta(days=30), "1.01")  # too soon
            if n % 3 == 0:
                self.file(made, "SC TO-I", date(2025, 3, 6) + timedelta(days=(13 * n) % 170))
            if n % 4 == 0:
                self.cluster(made, date(2025, 4, 7) + timedelta(days=3 * n))
            if n % 6 == 0:
                self.file(made, "425", date(2025, 4, 1) + timedelta(days=n))
                self.file(made, "S-4", date(2025, 4, 21) + timedelta(days=n))
            if n % 9 == 0:
                self.file(made, "SC 14D9", date(2025, 7, 1) + timedelta(days=n))
            if n % 3 != 1:
                day = date(2025, 9, 1) + timedelta(days=(2 * n) % 80)
                self.announce(made, "sale_agreed", day, "1.01,7.01")
        # Its sessions are the calendar's; it has no event.
        self.company(Made(APPLE, "Apple Inc.", "3571", [CLOCK], bars=_walk(500, SESSIONS)))

    def _gone_ones(self) -> None:
        for n in range(6):
            symbol = f"G{n}"
            made = self.company(
                Made(
                    cik=2000 + n,
                    name=f"Bygone{n} Holdings Corp",
                    sic="3571",
                    tickers=[symbol] if n == 1 else [],
                    listed=False,
                    former=[{"name": f"Oldname{n} Ltd", "to": "2025-05-01T00:00:00.000Z"}],
                )
            )
            bars = _walk(100 + n, SESSIONS)
            until = date(2025, 7, 1) if n == 2 else SESSIONS[-1]
            called = "SOMEBODY ELSE" if n == 3 else f"BYGONE{n} HOLDINGS CORP COM"
            for place, bar in enumerate(bars):
                following = place + 1
                if place % 4 == n % 4 and bar.session < until and following < len(bars):
                    price, number = bar.close, f"CUSIP{n}"
                    if n == 0 and bar.session >= date(2025, 6, 2):  # a reverse split, one for ten
                        price, number = price * 10, "CUSIPNEW"
                    day = bars[following].session
                    self.failed.append((day, number, symbol, "100", called, f"{price:.4f}"))
                self.off[bar.session].append((symbol, bar.volume / 3))
            if n not in (1, 4):
                self.bought.append(
                    Bought(
                        made.cik, f"(NYSE:{symbol})", date(2025, 2, 3), self._accession(), "1",
                        "Director", "", [("P", "1", "1")],
                    )
                )  # fmt: skip
            self.announce(made, "buyback", date(2025, 3, 10) + timedelta(days=16 * n), "8.01")

    def _new_ones(self) -> None:
        spun = Made(3001, "Gamma Spun Inc", "3571", ["SPUN"])
        spun.bars = _walk(301, [d for d in SESSIONS if d >= date(2025, 4, 28)])
        self.file(self.company(spun), "10-12B", date(2025, 4, 14))
        old = Made(3002, "Gamma Older Inc", "3571", ["OLDR"], bars=_walk(302, SESSIONS))
        self.file(self.company(old), "10-12B", date(2025, 5, 12))
        out = Made(3003, "Gamma Freed Inc", "2834", ["FREE"])
        out.bars = _walk(303, [d for d in SESSIONS if d >= date(2025, 6, 16)])
        self.announce(self.company(out), "exit", date(2025, 6, 13), "1.03,3.03")

    def _left_out(self) -> None:
        """Companies the rules leave out, whatever they file."""
        for n, (sic, kind) in enumerate(
            (("6726", "operating"), ("6770", "operating"), ("2834", "investment"))
        ):
            made = Made(4000 + n, f"Delta{n} Vehicle", sic, [f"D{chr(65 + n)}"], kind=kind)
            made.bars = _walk(400 + n, SESSIONS)
            self.announce(self.company(made), "buyback", date(2025, 4, 1), "8.01")
        estate = Made(4003, "Delta Estates", "6798", ["DE"], bars=_walk(403, SESSIONS))
        self.announce(self.company(estate), "sale_closed", date(2025, 4, 2), "2.01")
        silent = Made(4004, "Delta Silent", "2834", ["DS"], bars=_walk(404, SESSIONS))
        self.companies[silent.cik] = silent  # it files no periodic report
        self.announce(silent, "buyback", date(2025, 4, 3), "8.01")

    # ── its files ──

    def submissions(self) -> bytes:
        files = {}
        for made in self.companies.values():
            ordered = sorted(made.filings, key=lambda row: row[1], reverse=True)
            blocks = []
            for rows in (ordered[:-1], ordered[-1:]):  # the oldest is in a file of its own
                blocks.append(
                    {
                        "form": [form for form, *_ in rows],
                        "filingDate": [day.isoformat() for _, day, _, _ in rows],
                        "items": [items for _, _, items, _ in rows],
                        "accessionNumber": [accession for *_, accession in rows],
                    }
                )
            older = f"CIK{made.cik:010d}-submissions-001.json"
            gone = f"CIK{made.cik:010d}-submissions-002.json"  # too old to be read
            files[f"CIK{made.cik:010d}.json"] = json.dumps(
                {
                    "cik": str(made.cik),
                    "name": made.name,
                    "sic": made.sic,
                    "sicDescription": f"Industry {made.sic} & Co",
                    "tickers": made.tickers,
                    "formerNames": made.former,
                    "entityType": made.kind,
                    "filings": {
                        "recent": blocks[0],
                        "files": [
                            {"name": older, "filingTo": "2023-03-01"},
                            {"name": gone, "filingTo": "2010-01-01"},
                        ],
                    },
                }
            )
            files[older] = json.dumps(blocks[1])
        return _zip(files)

    def companyfacts(self) -> bytes:
        files = {}
        for made in self.companies.values():
            if made.cik % 7 == 3:
                continue  # it reported nothing
            tag = "CommonStockSharesOutstanding" if made.cik % 5 == 0 else None
            rows = [
                {"filed": "2021-01-01", "end": "2020-12-31", "val": 1.0},
                {"filed": "2024-11-01", "end": "2024-10-20", "val": made.shares},
                {"filed": "2025-05-06", "end": "2025-04-20", "val": made.shares * 1.02},
            ]
            equity = [{"filed": "2025-02-20", "end": "2024-12-31", "val": made.shares * 4}]
            if self.reported is not None:
                row = {"filed": self.reported.isoformat(), "end": "2025-06-15", "val": 7e9}
                rows, equity = [*rows, row], [*equity, row]
            gaap: dict[str, Any] = {"StockholdersEquity": {"units": {"USD": equity}}}
            facts: dict[str, Any] = {"us-gaap": gaap}
            if tag is None:
                facts["dei"] = {"EntityCommonStockSharesOutstanding": {"units": {"shares": rows}}}
            else:
                gaap[tag] = {"units": {"shares": rows}}
            files[f"CIK{made.cik:010d}.json"] = json.dumps({"facts": facts})
        return _zip(files)

    def index(self, year: int, part: int) -> bytes:
        lines = ["CIK|Company Name|Form Type|Date Filed|Filename", "-" * 40]
        for made in self.companies.values():
            lines += [
                f"{made.cik}|{made.name}|{form}|{day.isoformat()}|edgar/data/{accession}.txt"
                for form, day, _, accession in made.filings
                if quarter(day) == (year, part)
            ]
        return gzip.compress("\n".join(lines).encode("latin-1"))

    def insiders(self, year: int, part: int) -> bytes:
        mine = [b for b in self.bought if quarter(b.day) == (year, part)]
        submission: list[list[object]] = [
            [b.accession, f"{b.day:%d-%b-%Y}".upper(), b.cik, b.symbol] for b in mine
        ]
        submission.append(["0009", f"{date(year, part * 3, 1):%d-%b-%Y}", 1000, "NONE"])
        trades: list[list[object]] = [[b.accession, *trade] for b in mine for trade in b.trades]
        owners: list[list[object]] = [[b.accession, b.owner, b.relation, b.title] for b in mine]
        owners += [[b.accession, f"9{b.owner}", b.relation, ""] for b in mine[:1]]  # a joint filing
        owners += [[b.accession, "555", "TenPercentOwner", ""] for b in mine[:1]]
        columns = ["ACCESSION_NUMBER", "FILING_DATE", "ISSUERCIK", "ISSUERTRADINGSYMBOL"]
        priced = ["ACCESSION_NUMBER", "TRANS_CODE", "TRANS_SHARES", "TRANS_PRICEPERSHARE"]
        who = ["ACCESSION_NUMBER", "RPTOWNERCIK", "RPTOWNER_RELATIONSHIP", "RPTOWNER_TITLE"]
        return _zip(
            {
                "SUBMISSION.tsv": _table(columns, submission),
                "NONDERIV_TRANS.tsv": _table(priced, trades),
                "REPORTINGOWNER.tsv": _table(who, owners),
            }
        )

    def fails(self, year: int, month: int) -> bytes:
        lines = ["SETTLEMENT DATE|CUSIP|SYMBOL|QUANTITY (FAILS)|DESCRIPTION|PRICE"]
        for day, *rest in self.failed:
            if (day.year, day.month) == (year, month):
                lines.append("|".join([f"{day:%Y%m%d}", *rest]))
        lines += [f"{year}{month:02d}15|X|G0|1|NO PRICE|.", "Trailer record count 9"]
        return _zip({f"cnsfails{year}{month:02d}.txt": "\n".join(lines)})

    def volume(self, day: date) -> bytes:
        lines = ["Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market"]
        for symbol, volume in self.off.get(day, ()):
            half = volume / 2  # two rows of a share add up
            lines += [f"{day:%Y%m%d}|{symbol}|1|0|{half:.0f}|B,Q,N"] * 2
        lines.append(f"{day:%Y%m%d}|UNKNOWN|1|0|5|N")
        lines.append("7")
        return "\r\n".join(lines).encode()

    def search(self, year: int, part: int) -> bytes:
        rows = [
            [what, accession, [cik], day.isoformat(), items, kind]
            for what, accession, cik, day, items, kind in self.hits
            if quarter(day) == (year, part)
        ]
        return json.dumps(rows).encode()

    @functools.cached_property
    def files(self) -> dict[str, bytes]:
        """Every file by its name in the exam's folder."""
        quarters = [(year, part) for year in (2023, 2024, 2025, 2026) for part in (1, 2, 3, 4)]
        quarters = quarters[:14]
        months = [(year, month) for year in range(2023, 2027) for month in range(1, 13)][:41]
        found = {
            "submissions.zip": self.submissions(),
            "companyfacts.zip": self.companyfacts(),
            **{f"index/master_{y}_{q}.gz": self.index(y, q) for y, q in quarters},
            **{f"insiders/{y}q{q}_form345.zip": self.insiders(y, q) for y, q in quarters[:13]},
            **{f"fails/cnsfails{y}{m:02d}a.zip": self.fails(y, m) for y, m in months},
            **{f"search/{y}_{q}.json": self.search(y, q) for y, q in quarters},
        }
        for day in SESSIONS:
            if day >= date(2023, 1, 3):
                found[f"volume/{day:%Y%m%d}.txt"] = self.volume(day)
        for symbol, bars in ((FUND, self.fund), (EURO, self.euro)):
            lines = [f"{bar.session.isoformat()},{bar.close!r}\n" for bar in bars]
            found[f"closes/{symbol}.csv"] = "".join(lines).encode()
        return found

    def write(self, folder: Path) -> Files:
        files = Files(folder)
        for name, content in self.files.items():
            files.path(name).write_bytes(content)
        return files

    # ── its prices in the store ──

    def seed(self, store: Store) -> None:
        """Every listed share's name, industry and closes."""
        stamp = "2023-01-03T22:00:00Z"
        listed = [made for made in self.companies.values() if made.listed]
        with store.transaction():
            store.executemany(
                "INSERT INTO stock_names (ticker, cik, name, exchange, venue, known_at) "
                "VALUES (?, ?, ?, 'Nasdaq', 'XNAS', ?)",
                [(t, made.cik, made.name, stamp) for made in listed for t in made.tickers],
            )
            store.executemany(
                "INSERT INTO stock_companies (cik, sic, known_at) VALUES (?, ?, ?)",
                [(made.cik, int(made.sic), stamp) for made in listed],
            )
            store.executemany(
                "INSERT INTO stock_bars (symbol, session, close, volume, change, known_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (
                        made.tickers[0],
                        bar.session.isoformat(),
                        bar.close,
                        bar.volume,
                        bar.change,
                        f"{bar.session.isoformat()}T22:00:00Z",
                    )
                    for made in listed
                    for bar in made.bars
                ],
            )
        record_target(store, "replay", "reading:closes", at=NOW, ok=True, rows=1, detail=None)

    # ── its servers ──

    def documents(self, accession: str) -> dict[str, tuple[str, str]]:
        """A filing's documents by name: type and text."""
        form = next(
            f for m in self.companies.values() for f, _, _, a in m.filings if a == accession
        )
        said = f"<p>The {form} of {accession} &amp; what it says.</p>"
        found = {"main.htm": (form, f"<html><body>{said}</body></html>")}
        if form == "8-K":
            found["ex99.htm"] = ("EX-99.1", f"<html><body>Release of {accession}</body></html>")
            found["logo.jpg"] = ("GRAPHIC", "")
        return found

    def index_page(self, accession: str) -> str:
        rows = "".join(
            f'<tr><td scope="row">{n}</td><td>{kind}</td>'
            f'<td><a href="/Archives/edgar/data/1/{name}">{name}</a></td>'
            f'<td scope="row">{kind}</td><td>10</td></tr>'
            for n, (name, (kind, _)) in enumerate(self.documents(accession).items(), start=1)
        )
        return (
            '<table class="tableFile" summary="Document Format Files"><tr><th>Seq</th></tr>'
            f"{rows}<tr><td>&nbsp;</td><td>Complete submission text file</td>"
            f'<td><a href="/a/{accession}.txt">x</a></td><td>&nbsp;</td><td>9</td></tr></table>'
        )

    def _found(self, query: Mapping[str, list[str]]) -> dict[str, Any]:
        phrase = query["q"][0].strip('"')
        first, last = (date.fromisoformat(query[key][0]) for key in ("startdt", "enddt"))
        hits = [
            {
                "_source": {
                    "adsh": accession,
                    "ciks": [f"{cik:010d}"],
                    "file_date": day.isoformat(),
                    "items": items,
                    "file_type": kind,
                }
            }
            for what, accession, cik, day, items, kind in self.hits
            if PHRASES[what][0] == phrase and first <= day <= last
        ]
        start = int(query["from"][0])
        return {"hits": {"total": {"value": len(hits)}, "hits": hits[start : start + PAGE]}}

    def serve(self, request: httpx.Request) -> httpx.Response:
        """The SEC and FINRA."""
        url = urlparse(unquote(str(request.url)))
        path = url.path
        name = path.rsplit("/", 1)[-1]
        if url.netloc == "efts.sec.gov":
            return httpx.Response(200, json=self._found(parse_qs(urlparse(str(request.url)).query)))
        if found := re.search(r"full-index/(\d+)/QTR(\d)/master\.gz", path):
            return self._file(f"index/master_{found[1]}_{found[2]}.gz")
        if "submissions.zip" in path or "companyfacts.zip" in path:
            return self._file(name)
        if path.endswith("fails-deliver-data"):
            return httpx.Response(200, text=self._links("fails/"))
        if path.endswith("insider-transactions-data-sets"):
            return httpx.Response(200, text=self._links("insiders/"))
        if path.endswith("company_tickers_exchange.json"):
            return httpx.Response(200, json=self.listing())
        if found := re.search(r"CNMSshvol(\d+)\.txt", path):
            return self._file(f"volume/{found[1]}.txt")
        if found := re.search(r"CIK(\d{10})\.json", path):
            made = self.companies[int(found[1])]
            record = {"cik": found[1], "sic": made.sic, "name": made.name, "filings": {}}
            return httpx.Response(200, json=record)
        if found := re.search(r"/(\d{18})/(.+)$", path):
            digits = found[1]
            accession = f"{digits[:10]}-{digits[10:12]}-{digits[12:]}"
            if name.endswith("-index.html"):
                return httpx.Response(200, text=self.index_page(accession))
            return httpx.Response(200, text=self.documents(accession)[name][1])
        for folder in ("fails", "insiders"):
            if f"{folder}/{name}" in self.files:
                return self._file(f"{folder}/{name}")
        raise AssertionError(f"nobody serves {request.url}")

    def _file(self, name: str) -> httpx.Response:
        content = self.files.get(name)
        return httpx.Response(403) if content is None else httpx.Response(200, content=content)

    def _links(self, folder: str) -> str:
        names = [name.removeprefix(folder) for name in self.files if name.startswith(folder)]
        return "".join(f'<a href="/files/{name}">{name}</a>' for name in names)

    def listing(self) -> dict[str, Any]:
        listed = [made for made in self.companies.values() if made.listed]
        return {
            "fields": ["cik", "name", "ticker", "exchange"],
            "data": [[made.cik, made.name, made.tickers[0], "Nasdaq"] for made in listed],
        }

    def yahoo(self, symbol: str, start: date, end: date) -> Frame:
        if symbol in (FUND, EURO):
            bars = self.fund if symbol == FUND else self.euro
        else:
            of = [m for m in self.companies.values() if m.listed and symbol in m.tickers]
            bars = of[0].bars if of else []
        rows = [
            (bar.session, {"Close": bar.close, "Adj Close": bar.close, "Volume": bar.volume})
            for bar in bars
            if start <= bar.session <= end
        ]
        more = {"Dividends": 0.0, "Stock Splits": 0.0}
        return Frame([(day, {**row, **more}) for day, row in rows])


class Stamp:
    def __init__(self, day: date) -> None:
        self._day = day

    def date(self) -> date:
        return self._day


class Frame:
    """What ``yfinance`` answers, as far as the code reads it."""

    def __init__(self, rows: list[tuple[date, dict[str, float]]]) -> None:
        self._rows = rows

    def iterrows(self) -> list[tuple[Stamp, dict[str, float]]]:
        return [(Stamp(day), row) for day, row in self._rows]


@functools.cache
def world() -> World:
    """The one every test reads; a test that changes something copies it (:func:`another`)."""
    return World()


def another() -> World:
    return World()


TEXT = "{accession}: what the company says of its {kind}."


def build(folder: Path, settings: ObliskConfig, spec: AnalystReadingSpec) -> Files:
    """The world on disk with its store: every part fixed, and a text for each event to ask."""
    files = world().write(folder / settings.llm.replay.reading.files_dir)
    with open_replay_store(settings, folder) as store:
        world().seed(store)
        fix_parts(store, files, spec, now=NOW, tell=lambda _: None)
        for event in asked_events(store, spec):
            save_text(
                store, event.event_id, TEXT.format(accession=event.accession, kind=event.kind)
            )
    return files


# ── the model ──


def reply(content: str | None, *, finish: str = "stop", **usage: int) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [
                {"message": {"role": "assistant", "content": content}, "finish_reason": finish}
            ],
            "usage": usage or {"prompt_tokens": 5000, "completion_tokens": 900},
        },
    )


def asked(request: httpx.Request) -> str:
    """The question of a call."""
    return str(json.loads(request.content)["messages"][1]["content"])


def is_memory(request: httpx.Request) -> bool:
    return "estimate p_rose" in asked(request)


def recall(request: httpx.Request, probability: float) -> httpx.Response:
    text = asked(request)
    rows = json.loads(text[text.rindex("\n") + 1 :])
    answers = [{"id": row["id"], "p_rose": probability} for row in rows]
    return reply(json.dumps({"answers": answers}))


def says(p: object) -> httpx.Response:
    return reply(json.dumps({"p_beats": p}))


def about(request: httpx.Request) -> tuple[date, str]:
    """The day and the company a question is about."""
    found = re.match(r"Today is (\S+)\. A filing about (.+?) \(", asked(request))
    assert found is not None
    return date.fromisoformat(found[1]), found[2]


def oracle(
    events: list[ReadingEvent], priced: Mapping[int, Priced], knows: Callable[[ReadingEvent], float]
) -> Callable[[httpx.Request], httpx.Response]:
    """A model: each answer mixes the event's real outcome, by the share ``knows`` gives, with noise
    of its own. Memory questions are answered one half."""
    held = {(event.filed, event.company): event for event in events}

    def answer(request: httpx.Request) -> httpx.Response:
        if is_memory(request):
            return recall(request, 0.5)
        event = held[about(request)]
        path = priced[event.event_id].paths.get(65)
        own = 0.0 if path is None else path.own
        share = knows(event)
        noise = random.Random(event.accession).gauss(0, 1)
        view = share * own / 0.15 + math.sqrt(1 - share**2) * noise
        return says(round(min(0.95, max(0.05, 0.5 + 0.1 * view)), 3))

    return answer


def quota(*, per_day: int | None = None) -> httpx.Response:
    """Google's refusal of a call over the plan's quota: the day's, or a minute's."""
    period = "PerMinute" if per_day is None else "PerDay"
    violation = {
        "quotaMetric": "generativelanguage.googleapis.com/generate_content_free_tier_requests",
        "quotaId": f"GenerateRequests{period}PerProjectPerModel-FreeTier",
        "quotaValue": str(15 if per_day is None else per_day),
    }
    detail = {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [violation]}
    return httpx.Response(429, json=[{"error": {"code": 429, "details": [detail]}}])


def close_by(bars: list[Bar], day: date) -> float:
    place = bisect.bisect_right([bar.session for bar in bars], day) - 1
    return bars[place].close


def changed(event: ReadingEvent, **fields: Any) -> ReadingEvent:
    return dataclasses.replace(event, **fields)
