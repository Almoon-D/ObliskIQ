"""How much of a line in New York's premium over its share at home goes, and how fast.

    uv run python research/explore/receipt_premium/study.py

The pairs are the ones ``sources.stocks.receipts`` declares with a home share, closes and exchange
rates from Yahoo since 2018. The premium is the one ``engines/fx/premium.py`` reads: the mean of the
last closes of each side. Yahoo leaves some events adjusted on one side only, and the premium then
carries a step that nobody paid: a pair that ever left ``PLAUSIBLE`` (a new ratio, a spin-off) is
out of both tables, and ``BONUS_ISSUES`` (Brazil's bonus shares and a spin-off) out of the second.
Exploration, never evidence.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import statistics
from collections import Counter
from datetime import date
from pathlib import Path

import pandas as pd
import yfinance

from obliskiq.config import load_config

CONFIG = Path(__file__).resolve().parents[3] / "config"
SINCE = date(2018, 1, 1)
PLAUSIBLE = (-0.25, 0.60)
BONUS_ISSUES = {"BBD", "BBDO", "CIG", "ITUB", "SBS", "SID", "VIV"}
MONTHS = (3, 6, 12)
BANDS = ((-0.25, -0.05), (-0.05, 0.05), (0.05, 0.10), (0.10, 0.20), (0.20, 0.60))
#: A close still stands for a side that does not trade that day, this many sessions.
STALE = 4


def premiums() -> dict[str, pd.Series]:
    """Each pair's premium a day, in the line's own name."""
    receipts = load_config(CONFIG).settings.sources.stocks.receipts
    pairs = [
        (ticker, line.home, float(line.shares), f"{market.currency}=X")
        for market in receipts.countries.values()
        for ticker, line in market.lines.items()
        if line.home is not None
    ]
    wanted = sorted({name for ticker, home, _, rate in pairs for name in (ticker, home, rate)})
    closes = yfinance.download(wanted, start=SINCE, auto_adjust=False, progress=False, threads=4)[
        "Close"
    ].ffill(limit=STALE)
    return {
        ticker: (closes[ticker] * closes[rate] / (closes[home] * shares) - 1)
        .rolling(receipts.premium.sessions)
        .mean()
        .dropna()
        for ticker, home, shares, rate in pairs
    }


def table(pairs: dict[str, pd.Series]) -> None:
    """The line's price against its home share's, this many months after each month's premium."""
    print(f"{'months':>6}  {'premium':>12}  {'cases':>5}  {'mean':>6}  {'median':>6}  {'gone':>5}")
    for months in MONTHS:
        for floor, ceiling in BANDS:
            cases = [
                (name, now, later)
                for name, found in pairs.items()
                for now, later in zip(found[:-months], found[months:], strict=True)
                if floor <= now < ceiling
            ]
            if not cases:
                continue
            moved = [(1 + later) / (1 + now) - 1 for _, now, later in cases]
            gone = 1 - sum(later for *_, later in cases) / sum(now for _, now, _ in cases)
            named = Counter(name for name, *_ in cases)
            shown = ", ".join(f"{name} {count}" for name, count in named.most_common(4))
            print(
                f"{months:>6}  {floor:>+5.0%}..{ceiling:<+5.0%}  {len(cases):>5}  "
                f"{statistics.mean(moved):>+6.1%}  {statistics.median(moved):>+6.1%}  "
                f"{f'{gone:.0%}' if floor >= 0.05 else '-':>5}  {len(named)}: {shown}"
            )


def main() -> None:
    daily = premiums()
    monthly = {name: found.resample("ME").last().dropna() for name, found in daily.items()}
    low, high = PLAUSIBLE
    apart = sorted(n for n, found in monthly.items() if found.min() < low or found.max() > high)
    kept = {name: found for name, found in monthly.items() if name not in apart and len(found)}
    last = max(daily[name].index[-1] for name in kept).date()
    print(f"{len(kept)} pairs to {last}; out: {', '.join(apart)}\n\nall of them:")
    table(kept)
    print(f"\nwithout {', '.join(sorted(BONUS_ISSUES))}:")
    table({name: found for name, found in kept.items() if name not in BONUS_ISSUES})
    print("\ntoday, beyond 3 %:")
    for name, found in sorted(kept.items(), key=lambda pair: -pair[1].iloc[-1]):
        if abs(found.iloc[-1]) > 0.03:
            print(f"  {name:<6} {found.iloc[-1]:+.1%}")


if __name__ == "__main__":
    main()
