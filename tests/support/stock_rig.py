"""A store with the stock screen's inputs: four companies and one that fails the floors.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from datetime import UTC, date, datetime, timedelta

from obliskiq.domain.stocks import StockBar, StockFact, StockListing
from obliskiq.store import Store
from obliskiq.store import stocks as stocks_repo

AS_OF = date(2026, 11, 17)
START = datetime(2025, 10, 1, 22, 0, tzinfo=UTC)
#: Four companies: ticker, cik, SIC, EPS, gross profit, assets, daily change, close, volume.
COMPANIES = (
    ("AAA", 1, 3571, 5.0, 40.0, 100.0, 0.001, 50.0, 1_000_000.0),
    ("BBB", 2, 3571, 1.0, 10.0, 100.0, 0.001, 50.0, 1_000_000.0),
    ("CCC", 3, 6021, 2.0, 30.0, 100.0, -0.001, 50.0, 1_000_000.0),
    ("DDD", 4, 6021, 3.0, None, 100.0, -0.001, 50.0, 1_000_000.0),  # no gross profit
    ("EEE", 5, 3571, 9.0, 90.0, 100.0, 0.001, 50.0, 10.0),  # fails the traded-value floor
)


def weekdays(first: date, last: date) -> list[date]:
    days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
    return [d for d in days if d.weekday() < 5]


def seed_screen(
    store: Store, *, since: date = date(2025, 10, 1), collected: datetime | None = None
) -> None:
    """Bars from ``since``; with ``collected``, everything was first read then (a first read
    loads the bars' history), otherwise each bar was collected on its own day."""
    listed_at = collected or START
    listings = [
        StockListing(cik=cik, ticker=t, name=f"{t} Corp", exchange="NYSE", venue="XNYS")
        for t, cik, *_ in COMPANIES
    ]
    stocks_repo.save_snapshot(store, listings, known_at=listed_at, content_sha256="0" * 64)
    for t, cik, sic, eps, profit, assets, change, close, volume in COMPANIES:
        stocks_repo.save_company(store, cik, sic, known_at=listed_at)
        facts = [("earnings_per_share", "CY2025", eps), ("assets", "CY2026Q3I", assets)]
        if profit is not None:
            facts.append(("gross_profit", "CY2025", profit))
        stocks_repo.save_facts(
            store,
            [
                StockFact(
                    cik=cik,
                    input=name,
                    period=period,
                    period_end=date(2026, 9, 30),
                    value=value,
                    accession="0000000000-26-000001",
                    known_at=listed_at,
                )
                for name, period, value in facts
            ],
        )
        days = weekdays(since, AS_OF - timedelta(days=1))
        stocks_repo.save_bars(
            store,
            [
                StockBar(
                    symbol=t,
                    session=d,
                    close=close,
                    volume=volume,
                    change=None if n == 0 else change,
                    known_at=collected
                    or datetime.combine(d, datetime.min.time(), tzinfo=UTC) + timedelta(hours=23),
                )
                for n, d in enumerate(days)
            ],
        )
