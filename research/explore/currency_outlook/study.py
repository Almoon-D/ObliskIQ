"""How well a currency's inflation and interest-rate gaps forecast what it loses against the euro.

    uv run python research/explore/currency_outlook/study.py <directory>

The directory holds three bulk files of the BIS as downloaded (https://data.bis.org/bulkdownload):
``WS_LONG_CPI_csv_col.zip``, ``WS_CBPOL_csv_col.zip`` and ``WS_XRU_csv_col.zip``. The forecast is
the one ``engines/fx/outlook.py`` makes: the mean of the two log gaps against the euro area (Germany
before it existed), with inflation as published two months earlier. Exploration, never evidence.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import csv
import hashlib
import io
import itertools
import math
import re
import statistics
import sys
import zipfile
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

CPI, POLICY, FX = "WS_LONG_CPI_csv_col", "WS_CBPOL_csv_col", "WS_XRU_csv_col"
MONTH = re.compile(r"^\d{4}-\d{2}$")
CURRENCIES = {
    "US": "USD", "GB": "GBP", "CH": "CHF", "JP": "JPY", "CA": "CAD", "AU": "AUD", "NZ": "NZD",
    "HK": "HKD", "IL": "ILS", "MX": "MXN", "CN": "CNY", "KR": "KRW", "BR": "BRL", "IN": "INR",
    "CL": "CLP", "SE": "SEK", "NO": "NOK", "DK": "DKK", "PL": "PLN", "CZ": "CZK", "HU": "HUF",
    "TR": "TRY", "ZA": "ZAR", "RO": "RON", "ID": "IDR", "MY": "MYR", "PH": "PHP", "TH": "THB",
    "CO": "COP", "PE": "PEN", "IS": "ISK", "RU": "RUB", "AR": "ARS", "RS": "RSD", "SA": "SAR",
}  # fmt: skip
#: Months between a reference month and the day its inflation is known.
LAG = 2
#: Yearly gaps, in log points: the table's rows, and then all of them on each side of ``HIGH``.
EDGES = (0.0, 0.02, 0.04, 0.06, 0.08, 0.10, 0.12, 0.20, 9.0)
#: The yearly gap the outlook counts from (``fx_inflation.outlook.min_gap``).
HIGH = 0.10

type Series = dict[int, float]


@dataclass(frozen=True)
class Case:
    """One currency, one month: the gap known and what the currency then did, in log points."""

    area: str
    month: int
    gap: float
    inflation_gap: float
    rate_gap: float
    realised: float


def month_of(text: str) -> int:
    return int(text[:4]) * 12 + int(text[5:]) - 1


def rows(folder: Path, name: str) -> Iterator[tuple[dict[str, str], Series]]:
    """Every monthly series of a bulk file: its attributes and its values."""
    with zipfile.ZipFile(folder / f"{name}.zip") as archive:
        text = io.TextIOWrapper(archive.open(f"{name}.csv"), encoding="utf-8-sig", newline="")
        reader = csv.reader(text)
        head = next(reader)
        months = [(i, month_of(column)) for i, column in enumerate(head) if MONTH.match(column)]
        first = months[0][0]
        for row in reader:
            named = dict(zip(head[:first], row[:first], strict=True))
            if named["FREQ"] == "M":
                yield named, {m: float(row[i]) for i, m in months if row[i] not in ("", "NaN")}


def load(folder: Path) -> tuple[dict[str, Series], dict[str, Series], dict[str, Series]]:
    csv.field_size_limit(10**9)
    cpi = {n["REF_AREA"]: s for n, s in rows(folder, CPI) if n["UNIT_MEASURE"] == "771"}
    policy = {n["REF_AREA"]: s for n, s in rows(folder, POLICY)}
    fx = {
        n["CURRENCY"]: s
        for n, s in rows(folder, FX)
        if n["COLLECTION"] == "E"
        and (CURRENCIES | {"XM": "EUR"}).get(n["REF_AREA"]) == n["CURRENCY"]
    }
    for series in (cpi, policy):
        series["EUR"] = {**series["DE"], **series["XM"]}
    return cpi, policy, fx


def log_rate(percent: float) -> float:
    return math.log1p(percent / 100)


def cases(folder: Path, horizon: int, start: int) -> list[Case]:
    cpi, policy, fx = load(folder)
    euro = fx["EUR"]
    found: list[Case] = []
    for area, currency in CURRENCIES.items():
        rate, prices = fx.get(currency, {}), cpi.get(area, {})
        for month in sorted(rate):
            then, known = month + horizon, month - LAG
            if month < start or then not in rate or then not in euro or month not in euro:
                continue
            if known not in prices or known not in cpi["EUR"]:
                continue
            local, base = policy.get(area, {}).get(month), policy["EUR"].get(month)
            if local is None or base is None:
                continue
            inflation = log_rate(prices[known]) - log_rate(cpi["EUR"][known])
            rates = log_rate(local) - log_rate(base)
            moved = math.log(euro[then] / rate[then]) - math.log(euro[month] / rate[month])
            gap = (inflation + rates) / 2
            found.append(Case(area, month, gap, inflation, rates, moved * 12 / horizon))
    return found


def rmse(errors: Sequence[float]) -> float:
    return math.sqrt(statistics.fmean(e * e for e in errors))


def by_gap(found: Sequence[Case]) -> Iterator[str]:
    yield (
        f"{'yearly gap':>14} {'cases':>6} {'ccys':>4} {'forecast':>8} {'realised':>8} "
        f"{'error':>6} {'no change':>9} {'closer':>6}"
    )
    spans = [*itertools.pairwise(EDGES), (0.0, HIGH), (HIGH, EDGES[-1])]
    for low, high in spans:
        chosen = [c for c in found if low <= c.gap < high]
        if not chosen:
            continue
        closer = statistics.fmean(abs(c.realised + c.gap) < abs(c.realised) for c in chosen)
        name = f"{low:.0%} to {high:.0%}" if high < EDGES[-1] else f"from {low:.0%}"
        yield (
            f"{name:>14} {len(chosen):>6} {len({c.area for c in chosen}):>4} "
            f"{math.expm1(-statistics.fmean(c.gap for c in chosen)):>8.1%} "
            f"{math.expm1(statistics.fmean(c.realised for c in chosen)):>8.1%} "
            f"{rmse([c.realised + c.gap for c in chosen]):>6.3f} "
            f"{rmse([c.realised for c in chosen]):>9.3f} {closer:>6.0%}"
        )


def cash(found: Sequence[Case]) -> Iterator[str]:
    """Calendar years of cash at the policy rate, left open, over euro cash, where inflation was
    ``HIGH`` above the euro's when the year began."""
    years = [c for c in found if c.month % 12 == 11 and c.inflation_gap > HIGH]
    excess = sorted((math.expm1(c.realised + c.rate_gap), c.area, c.month // 12 + 1) for c in years)
    values = [e for e, _, _ in excess]
    logs = [math.log1p(e) for e in values]
    yield (
        f"{len(values)} years: mean {statistics.fmean(values):+.1%}, compounded "
        f"{math.expm1(statistics.fmean(logs)):+.1%}, deviation {statistics.pstdev(values):.0%}, "
        f"below euro cash in {statistics.fmean(v < 0 for v in values):.0%}"
    )
    for name, chosen in (("worst", excess[:4]), ("best", excess[-4:])):
        yield f"  {name}: " + ", ".join(f"{a} {y} {e:+.0%}" for e, a, y in chosen)
    turkey = defaultdict(float, {y: e for e, a, y in excess if a == "TR"})
    yield "  Turkey: " + ", ".join(f"{y} {turkey[y]:+.0%}" for y in sorted(turkey))


def main(folder: Path) -> None:
    for name in (CPI, POLICY, FX):
        digest = hashlib.sha256((folder / f"{name}.zip").read_bytes()).hexdigest()
        print(f"{name}.zip sha256 {digest}")
    for horizon in (6, 12):
        for start in (1995, 2005, 2011):
            found = cases(folder, horizon, start * 12)
            print(f"\n{horizon} months ahead, from {start}: {len(found)} cases")
            print("\n".join(by_gap(found)))
    print(f"\nCash at the policy rate, inflation over {HIGH:.0%} above the euro's, from 1995:")
    print("\n".join(cash(cases(folder, 12, 1994 * 12 + 11))))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
