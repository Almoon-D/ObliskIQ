"""The special situations in the SEC's filings (H20): one row an event, by the registered rules.

The rules are those of ``research/explore/special_situations/events.py``, whose hash the
registration fixes; a test holds the two to the same events. An event is public on its filing date,
and is of a company that files periodic reports, is no blank-cheque company (SIC 6770) and no fund.

- ``spin``: the first Form 10-12B of a company, the registration of shares that did not trade.
- ``merger``: a Form S-4 or F-4 of a company that filed merger communications (Form 425) from 180
  days before to 10 days after it: shares offered as payment.
- ``tender_own``: a company's offer for its own securities (Schedule TO-I). ``tender_target``: its
  answer to an offer by somebody else (Schedule 14D-9).
- ``exit``: an 8-K with item 1.03 (bankruptcy) and item 3.03 or 5.01 (the holders' rights or the
  control changed) that says the plan took effect.
- ``sale``: an 8-K that says a sale was closed, with item 2.01, or agreed, with item 1.01 and no
  results; companies in real estate are left out, since they sell buildings and not divisions.
- ``buyback``: an 8-K that says a purchase of own shares was approved, with item 1.01, 7.01 or 8.01
  and no results. ``buyback_results``: the same, in an 8-K that also gives results (item 2.02).
- ``cluster``: the third officer or director of a company to buy its shares on the market (Form 4,
  code P, USD 1,000 or more each) inside 30 days of filings.

A phrase counts in the 8-K itself or in a press release (exhibit 99), never in a contract. After an
event, another of its kind at the same company waits ``GAP`` days.

Everything here reads files already fetched (``read_sources.py``) and no price.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import csv
import gzip
import io
import json
import zipfile
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Final, Literal

from ...errors import DataSourceError
from ..prereg_reading import EventKind

#: What a phrase of the full-text search says happened (:data:`PHRASES`).
type Announced = Literal["buyback", "sale_closed", "sale_agreed", "exit"]
#: A reported value of a company: the day it was filed, the end of its period, the value.
type Stated = tuple[str, str, float]

PERIODIC: Final = frozenset({"10-K", "10-Q", "10-KT", "10-QT", "20-F", "40-F", "10-12B"})
FORMS: Final = PERIODIC | {"S-4", "F-4", "425", "SC TO-I", "SC 14D9", "8-K"}
CURRENT_REPORT: Final = "8-K"
#: A current report's item that gives results.
RESULTS: Final = "2.02"
#: The share counts a company reports, the best first, and its equity.
SHARES: Final = (
    "EntityCommonStockSharesOutstanding",
    "CommonStockSharesOutstanding",
    "WeightedAverageNumberOfDilutedSharesOutstanding",
)
EQUITY: Final = "StockholdersEquity"
#: Filings and reported values are read from here, events from ``EVENTS_FROM``.
FIRST: Final = "2022-06-01"
EVENTS_FROM: Final = date(2023, 1, 1)
BLANK_CHEQUE: Final = frozenset({"6770"})
FUNDS: Final = frozenset({"6189", "6221", "6722", "6726"})
REAL_ESTATE: Final = frozenset({"6512", "6513", "6519", "6531", "6552", "6798", "7011"})
GAP: Final[Mapping[EventKind, int]] = {
    "spin": 9999,
    "merger": 180,
    "tender_own": 180,
    "tender_target": 180,
    "exit": 365,
    "sale": 120,
    "buyback": 180,
    "buyback_results": 180,
    "cluster": 180,
}
#: Merger communications from this many days before a registration to this many after it.
SPOKE_BEFORE: Final = 180
SPOKE_AFTER: Final = 10
#: The buyers a cluster needs, the days of filings they are counted in, and the least each spends.
CLUSTER: Final = 3
WINDOW: Final = 30
SMALLEST: Final = 1000.0
#: The forms that are an event by themselves.
PLAIN: Final[Mapping[str, EventKind]] = {
    "10-12B": "spin",
    "SC TO-I": "tender_own",
    "SC 14D9": "tender_target",
}
#: The phrases of an 8-K that announce each situation (as counted for the registration).
PHRASES: Final[Mapping[Announced, tuple[str, ...]]] = {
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
#: The fields of a row of the SEC's form index before the file's name.
INDEX_FIELDS: Final = 5
INDEX_DAY: Final = 3
INSIDER_DATE: Final = "%d-%b-%Y"
#: What a Form 4 says when its issuer has no ticker.
NO_SYMBOL: Final = frozenset({"", "NONE", "N/A", "NA"})
BOUGHT: Final = "P"


@dataclass(frozen=True, slots=True)
class Event:
    kind: EventKind
    cik: int
    filed: date
    accession: str


@dataclass(frozen=True, slots=True)
class Filed:
    """A filing of a kept form, with its items (an 8-K's)."""

    cik: int
    form: str
    filed: date
    items: frozenset[str]
    accession: str


@dataclass(frozen=True, slots=True)
class Company:
    """A filer as the SEC's records give it today, with the names it had and until when."""

    name: str
    former: tuple[tuple[str, date | None], ...]
    sic: str
    industry: str
    tickers: tuple[str, ...]
    investment: bool

    @property
    def names(self) -> tuple[str, ...]:
        return (self.name, *(name for name, _ in self.former))

    def name_on(self, day: date) -> str:
        """The name it had on ``day``: the former one it dropped first after it, else today's."""
        later = [(until, name) for name, until in self.former if until is not None and until >= day]
        return min(later)[1] if later else self.name


@dataclass(frozen=True, slots=True)
class Found:
    """A document the full-text search found a phrase in."""

    announced: Announced
    accession: str
    ciks: tuple[int, ...]
    filed: date
    items: frozenset[str]
    document_type: str


@dataclass(frozen=True, slots=True)
class Purchase:
    """One purchase on the market an officer or a director reported (no name is kept)."""

    filed: date
    role: str
    shares: float | None
    price: float | None


@dataclass(slots=True)
class Insiders:
    """What the Forms 4 say: the tickers each issuer gave by day, who bought when (the day filed,
    the buyer, the filing), and each filing's purchases."""

    symbols: dict[int, Counter[tuple[str, date]]] = field(
        default_factory=lambda: defaultdict(Counter)
    )
    buys: dict[int, set[tuple[date, str, str]]] = field(default_factory=lambda: defaultdict(set))
    purchases: dict[str, list[Purchase]] = field(default_factory=lambda: defaultdict(list))


# ── reading the files ──


def indexed(paths: Iterable[Path], forms: frozenset[str]) -> Iterator[tuple[int, str, date]]:
    """The company, form and day of every filing of ``forms`` the SEC's form indexes list."""
    for path in paths:
        with gzip.open(path, "rt", encoding="latin-1") as lines:
            for line in lines:
                parts = line.split("|", INDEX_FIELDS - 1)
                if len(parts) == INDEX_FIELDS and parts[2] in forms:
                    yield int(parts[0]), parts[2], date.fromisoformat(parts[INDEX_DAY])


def _company(record: Mapping[str, Any]) -> Company:
    former = []
    for old in record["formerNames"]:
        until = old.get("to")
        former.append((str(old["name"]), datetime.fromisoformat(until).date() if until else None))
    return Company(
        name=record["name"],
        former=tuple(former),
        sic=record.get("sic") or "",
        industry=record.get("sicDescription") or "",
        tickers=tuple(record["tickers"]),
        investment=record.get("entityType") == "investment",
    )


def _filings(cik: int, block: Mapping[str, Sequence[str]]) -> Iterator[Filed]:
    for form, day, items, accession in zip(
        block["form"],
        block["filingDate"],
        block["items"],
        block["accessionNumber"],
        strict=True,
    ):
        if form in FORMS and day >= FIRST:
            held = frozenset(part.strip() for part in items.split(",") if part.strip())
            yield Filed(cik, form, date.fromisoformat(day), held, accession)


def read_companies(path: Path, ciks: Iterable[int]) -> tuple[dict[int, Company], list[Filed]]:
    """Each company's record in the SEC's bulk submissions, and its filings of the kept forms."""
    companies: dict[int, Company] = {}
    filings: list[Filed] = []
    with zipfile.ZipFile(path) as archive:
        held = set(archive.namelist())
        for cik in ciks:
            name = f"CIK{cik:010d}.json"
            if name not in held:
                continue
            try:
                record = json.loads(archive.read(name))
                companies[cik] = _company(record)
                filings += _filings(cik, record["filings"]["recent"])
                for older in record["filings"]["files"]:
                    if older["filingTo"] >= FIRST:
                        filings += _filings(cik, json.loads(archive.read(older["name"])))
            except (KeyError, TypeError, ValueError) as exc:
                raise DataSourceError(f"{name} is not a company's submissions: {exc!r}") from None
    return companies, filings


def read_stated(path: Path, ciks: Iterable[int]) -> dict[int, dict[str, list[Stated]]]:
    """The share counts and the equity each company reported, every value with the day it was
    filed, from the SEC's bulk company facts."""
    wanted = (("dei", SHARES[0]), *(("us-gaap", tag) for tag in (*SHARES[1:], EQUITY)))
    found: dict[int, dict[str, list[Stated]]] = {}
    with zipfile.ZipFile(path) as archive:
        held = set(archive.namelist())
        for cik in ciks:
            name = f"CIK{cik:010d}.json"
            reported = json.loads(archive.read(name)).get("facts", {}) if name in held else {}
            stated = {}
            for space, tag in wanted:
                units = reported.get(space, {}).get(tag, {}).get("units", {})
                rows = {
                    (row["filed"], row["end"], row["val"])
                    for unit in units.values()
                    for row in unit
                    if row["filed"] >= FIRST
                }
                if rows:
                    stated[tag] = sorted(rows)
            found[cik] = stated
    return found


def _table(archive: zipfile.ZipFile, name: str) -> csv.DictReader[str]:
    text = io.TextIOWrapper(archive.open(name), "utf-8", errors="replace")
    return csv.DictReader(text, delimiter="\t")


def _role(row: Mapping[str, str]) -> str:
    relation, title = row["RPTOWNER_RELATIONSHIP"].strip(), row["RPTOWNER_TITLE"].strip()
    return f"{relation} ({title})" if title else relation


def read_insiders(paths: Iterable[Path]) -> Insiders:
    """The SEC's insider data sets: tickers, and the purchases of officers and directors whose
    filing adds up to :data:`SMALLEST` or more."""
    found = Insiders()
    for path in paths:
        with zipfile.ZipFile(path) as archive:
            forms: dict[str, tuple[int, date]] = {}
            for row in _table(archive, "SUBMISSION.tsv"):
                day = datetime.strptime(row["FILING_DATE"], INSIDER_DATE).date()
                forms[row["ACCESSION_NUMBER"]] = (int(row["ISSUERCIK"]), day)
                symbol = row["ISSUERTRADINGSYMBOL"].upper().strip()
                if symbol not in NO_SYMBOL:
                    found.symbols[int(row["ISSUERCIK"])][symbol, day] += 1
            bought: dict[str, list[tuple[float | None, float | None]]] = defaultdict(list)
            for row in _table(archive, "NONDERIV_TRANS.tsv"):
                if row["TRANS_CODE"] == BOUGHT:
                    shares, price = row["TRANS_SHARES"], row["TRANS_PRICEPERSHARE"]
                    bought[row["ACCESSION_NUMBER"]].append(
                        (float(shares) if shares else None, float(price) if price else None)
                    )
            for row in _table(archive, "REPORTINGOWNER.tsv"):
                accession, relation = row["ACCESSION_NUMBER"], row["RPTOWNER_RELATIONSHIP"]
                spent = sum((s or 0) * (p or 0) for s, p in bought.get(accession, ()))
                if spent < SMALLEST or not ("Officer" in relation or "Director" in relation):
                    continue
                cik, day = forms[accession]
                found.buys[cik].add((day, row["RPTOWNERCIK"], accession))
                if accession not in found.purchases:  # a joint filing reports its trades once
                    found.purchases[accession] = [
                        Purchase(day, _role(row), shares, price)
                        for shares, price in bought[accession]
                    ]
    return found


# ── the rules ──


def of_an_8k(announced: Announced, items: frozenset[str], sic: str) -> EventKind | None:
    """The kind of event an 8-K with a phrase of ``announced`` is, by its items."""
    if announced == "buyback":
        if RESULTS in items:
            return "buyback_results"
        return "buyback" if items & {"1.01", "7.01", "8.01"} else None
    if announced == "exit":
        return "exit" if "1.03" in items and items & {"3.03", "5.01"} else None
    if sic in REAL_ESTATE:
        return None
    closed = announced == "sale_closed" and "2.01" in items
    agreed = announced == "sale_agreed" and "1.01" in items and RESULTS not in items
    return "sale" if closed or agreed else None


def _clusters(buys: Mapping[int, set[tuple[date, str, str]]]) -> set[tuple[date, int, str]]:
    found = set()
    for cik, bought in buys.items():
        ordered = sorted(bought)
        for n, (day, _, accession) in enumerate(ordered):
            near = {who for when, who, _ in ordered[: n + 1] if (day - when).days <= WINDOW}
            if len(near) >= CLUSTER:
                found.add((day, cik, accession))
    return found


def events_of(
    companies: Mapping[int, Company],
    filings: Sequence[Filed],
    searched: Iterable[Found],
    buys: Mapping[int, set[tuple[date, str, str]]],
) -> list[Event]:
    """Every event since :data:`EVENTS_FROM`, in the order of its day, its kind and its company."""
    periodic = {filing.cik for filing in filings if filing.form in PERIODIC}
    counts = {
        cik
        for cik, company in companies.items()
        if cik in periodic and not company.investment and company.sic not in BLANK_CHEQUE | FUNDS
    }
    found: dict[EventKind, set[tuple[date, int, str]]] = defaultdict(set)
    spoke: dict[int, list[date]] = defaultdict(list)
    for filing in filings:
        if filing.form == "425":
            spoke[filing.cik].append(filing.filed)
    for filing in filings:
        row = (filing.filed, filing.cik, filing.accession)
        if filing.form in PLAIN:
            found[PLAIN[filing.form]].add(row)
        elif filing.form in ("S-4", "F-4") and any(
            -SPOKE_AFTER <= (filing.filed - day).days <= SPOKE_BEFORE for day in spoke[filing.cik]
        ):
            found["merger"].add(row)
    for hit in searched:
        company = companies.get(hit.ciks[0])
        if company is not None and hit.document_type.startswith((CURRENT_REPORT, "EX-99")):
            kind = of_an_8k(hit.announced, hit.items, company.sic)
            if kind is not None:
                found[kind].add((hit.filed, hit.ciks[0], hit.accession))
    found["cluster"] |= _clusters(buys)
    events = []
    for kind, rows in found.items():
        latest: dict[int, date] = {}
        for day, cik, accession in sorted(rows):
            if day < EVENTS_FROM or cik not in counts:
                continue
            waits = cik in latest and (day - latest[cik]).days < GAP[kind]
            if not waits:
                events.append(Event(kind, cik, day, accession))
            if not waits or kind == "cluster":
                latest[cik] = day
    return sorted(events, key=lambda e: (e.filed, e.kind, e.cik))
