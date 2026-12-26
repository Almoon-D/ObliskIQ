"""The special situations in the SEC's filings since 2023, one row an event, by fixed rules.

Exploration (DECISIONS D64): outside the coverage floor and never evidence. No model is asked and no
price is read here. An event is public on its filing date, and is of a company that files periodic
reports, is no blank-cheque company (SIC 6770) and no fund.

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

Usage: python -I events.py <data dir>   (two minutes)
"""

import csv
import gzip
import io
import json
import pickle
import sys
import zipfile
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime
from pathlib import Path

PERIODIC = {"10-K", "10-Q", "10-KT", "10-QT", "20-F", "40-F", "10-12B"}
FORMS = {*PERIODIC, "S-4", "F-4", "425", "SC TO-I", "SC 14D9", "8-K"}
SHARES = (
    "EntityCommonStockSharesOutstanding",
    "CommonStockSharesOutstanding",
    "WeightedAverageNumberOfDilutedSharesOutstanding",
)
FIRST = "2022-06-01"
BLANK_CHEQUE, FUNDS = {"6770"}, {"6189", "6221", "6722", "6726"}
REAL_ESTATE = {"6512", "6513", "6519", "6531", "6552", "6798", "7011"}
GAP = {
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
CLUSTER, WINDOW, SMALLEST = 3, 30, 1000.0


def filers(folder: Path) -> list[int]:
    found = set()
    for path in sorted((folder / "index").glob("*.gz")):
        with gzip.open(path, "rt", encoding="latin-1") as lines:
            for line in lines:
                parts = line.split("|", 4)
                if len(parts) == 5 and parts[2] in PERIODIC:
                    found.add(int(parts[0]))
    return sorted(found)


def read(folder: Path, ciks: list[int]) -> tuple[dict, list]:
    """Each company's record with its reported share counts and equity, and its filings."""
    companies, filings = {}, []
    with (
        zipfile.ZipFile(folder / "submissions.zip") as submissions,
        zipfile.ZipFile(folder / "companyfacts.zip") as facts,
    ):
        for cik in ciks:
            try:
                record = json.loads(submissions.read(f"CIK{cik:010d}.json"))
            except KeyError:
                continue
            blocks = [record["filings"]["recent"]]
            for older in record["filings"]["files"]:
                if older["filingTo"] >= FIRST:
                    blocks.append(json.loads(submissions.read(older["name"])))
            for block in blocks:
                columns = zip(
                    block["form"],
                    block["filingDate"],
                    block["items"],
                    block["accessionNumber"],
                    strict=True,
                )
                filings += [
                    (cik, form, day, items, accession)
                    for form, day, items, accession in columns
                    if form in FORMS and day >= FIRST
                ]
            try:
                reported = json.loads(facts.read(f"CIK{cik:010d}.json")).get("facts", {})
            except KeyError:
                reported = {}
            stated = {}
            for space, tag in (
                ("dei", SHARES[0]),
                *(("us-gaap", tag) for tag in (*SHARES[1:], "StockholdersEquity")),
            ):
                units = reported.get(space, {}).get(tag, {}).get("units", {})
                rows = {
                    (row["filed"], row["end"], row["val"])
                    for unit in units.values()
                    for row in unit
                    if row["filed"] >= FIRST
                }
                if rows:
                    stated[tag] = sorted(rows)
            companies[cik] = {
                "name": record["name"],
                "names": [record["name"], *(old["name"] for old in record["formerNames"])],
                "sic": record.get("sic") or "",
                "tickers": record["tickers"],
                "investment": record.get("entityType") == "investment",
                "stated": stated,
            }
    return companies, filings


def table(archive: zipfile.ZipFile, name: str) -> csv.DictReader:
    text = io.TextIOWrapper(archive.open(name), "utf-8", errors="replace")
    return csv.DictReader(text, delimiter="\t")


def insiders(folder: Path) -> tuple[dict, dict]:
    """The ticker each issuer gave, by month, and every officer's or director's purchase."""
    symbols: dict[int, Counter] = defaultdict(Counter)
    buys: dict[int, set] = defaultdict(set)
    for path in sorted((folder / "insiders").glob("*.zip")):
        with zipfile.ZipFile(path) as archive:
            forms, spent = {}, Counter()
            for row in table(archive, "SUBMISSION.tsv"):
                day = datetime.strptime(row["FILING_DATE"], "%d-%b-%Y").date()
                forms[row["ACCESSION_NUMBER"]] = (int(row["ISSUERCIK"]), day)
                symbol = row["ISSUERTRADINGSYMBOL"].upper().strip()
                if symbol not in ("", "NONE", "N/A", "NA"):
                    symbols[int(row["ISSUERCIK"])][symbol, day.strftime("%Y-%m")] += 1
            for row in table(archive, "NONDERIV_TRANS.tsv"):
                if row["TRANS_CODE"] == "P":
                    shares, price = row["TRANS_SHARES"], row["TRANS_PRICEPERSHARE"]
                    spent[row["ACCESSION_NUMBER"]] += float(shares or 0) * float(price or 0)
            for row in table(archive, "REPORTINGOWNER.tsv"):
                accession, role = row["ACCESSION_NUMBER"], row["RPTOWNER_RELATIONSHIP"]
                if spent[accession] >= SMALLEST and ("Officer" in role or "Director" in role):
                    cik, day = forms[accession]
                    buys[cik].add((day, row["RPTOWNERCIK"], accession))
    return dict(symbols), buys


def of_an_8k(kind: str, items: set[str], sic: str) -> str | None:
    if kind == "buyback":
        if "2.02" in items:
            return "buyback_results"
        return "buyback" if items & {"1.01", "7.01", "8.01"} else None
    if kind == "exit":
        return "exit" if "1.03" in items and items & {"3.03", "5.01"} else None
    if sic in REAL_ESTATE:
        return None
    closed = kind == "sale_closed" and "2.01" in items
    agreed = kind == "sale_agreed" and "1.01" in items and "2.02" not in items
    return "sale" if closed or agreed else None


def main() -> None:
    folder = Path(sys.argv[1])
    ciks = filers(folder)
    companies, filings = {}, []
    with ProcessPoolExecutor(4) as pool:
        for some, theirs in pool.map(read, [folder] * 64, [ciks[n::64] for n in range(64)]):
            companies |= some
            filings += theirs
    symbols, buys = insiders(folder)
    periodic = {cik for cik, form, *_ in filings if form in PERIODIC}

    def counts(cik: int) -> bool:
        held = companies.get(cik)
        return (
            held is not None
            and cik in periodic
            and not held["investment"]
            and held["sic"] not in BLANK_CHEQUE | FUNDS
        )

    found: dict[str, set] = defaultdict(set)
    spoke = defaultdict(list)
    for cik, form, day, _, _ in filings:
        if form == "425":
            spoke[cik].append(date.fromisoformat(day))
    plain = {"10-12B": "spin", "SC TO-I": "tender_own", "SC 14D9": "tender_target"}
    for cik, form, stated, _, accession in filings:
        day = date.fromisoformat(stated)
        if form in plain:
            found[plain[form]].add((day, cik, accession))
        elif form in ("S-4", "F-4") and any(-10 <= (day - s).days <= 180 for s in spoke[cik]):
            found["merger"].add((day, cik, accession))
    for kind, accession, whose, stated, items, document in pickle.loads(
        (folder / "search.pkl").read_bytes()
    ):
        if document.startswith(("8-K", "EX-99")) and whose[0] in companies:
            event = of_an_8k(kind, set(items), companies[whose[0]]["sic"])
            if event:
                found[event].add((date.fromisoformat(stated), whose[0], accession))
    for cik, bought in buys.items():
        ordered = sorted(bought)
        for n, (day, _, accession) in enumerate(ordered):
            near = {who for when, who, _ in ordered[: n + 1] if (day - when).days <= WINDOW}
            if len(near) >= CLUSTER:
                found["cluster"].add((day, cik, accession))
    events = []
    for kind, rows in found.items():
        latest: dict[int, date] = {}
        for day, cik, accession in sorted(rows):
            if day < date(2023, 1, 1) or not counts(cik):
                continue
            waits = cik in latest and (day - latest[cik]).days < GAP[kind]
            if not waits:
                events.append({"kind": kind, "cik": cik, "day": day, "accession": accession})
            if not waits or kind == "cluster":
                latest[cik] = day
    kept = {row["cik"] for row in events}
    (folder / "events.pkl").write_bytes(
        pickle.dumps(
            {
                "events": sorted(events, key=lambda r: (r["day"], r["kind"], r["cik"])),
                "companies": {cik: companies[cik] for cik in kept},
                "symbols": {cik: symbols[cik] for cik in kept if cik in symbols},
            }
        )
    )
    print(len(events), Counter(row["kind"] for row in events))


if __name__ == "__main__":
    main()
