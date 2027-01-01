"""The ISINs the funds state to the SEC (``data/stocks/isins.py``): the archive's reading, the
collector's run and the store. The archives are made here, in the tables and columns of the data
set ``2026q3`` (read 2027-01-01); no row of the SEC's is kept in the repository.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import io
import sqlite3
import zipfile
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from obliskiq.config import ObliskConfig
from obliskiq.data.stocks.isins import (
    IsinsCollector,
    filed_ticker,
    quarter_before,
    read_data_set,
)
from obliskiq.domain.stocks import FiledIsin, IsinDataSet
from obliskiq.errors import DataSourceError, StoreError
from obliskiq.store import Store
from obliskiq.store import stocks as stocks_repo
from obliskiq.store.worker import StoreWorker
from obliskiq.util.http import RetryPolicy

ONE, TWO, TOYOTA = "US0378331005", "US5949181045", "JP3633400001"
#: The first of January 2027: the fourth quarter has ended and is not published yet.
NEW_YEAR = datetime(2027, 1, 1, 9, 0, tzinfo=UTC)
Q3 = "https://www.sec.gov/files/dera/data/form-n-port-data-sets/2026q3_nport.zip"
Q4 = "https://www.sec.gov/files/dera/data/form-n-port-data-sets/2026q4_nport.zip"

#: Each report's registrant.
REGISTRANTS = {"A-1": "11", "A-2": "11", "B-1": "22", "C-1": "33"}
#: holding, report, currency, category, then its identifier rows (ISIN, ticker).
Row = tuple[str, str, str, str, list[tuple[str, str]]]
ROWS: list[Row] = [
    ("1", "A-1", "USD", "EC", [(ONE, "AAA")]),
    ("2", "A-2", "USD", "EC", [(ONE, "AAA US")]),  # the same registrant's second fund
    ("3", "B-1", "USD", "EC", [(ONE, ""), ("", "aaa")]),  # the two stated on separate rows
    ("4", "C-1", "USD", "EC", [(TWO, "AAA")]),  # one dissents
    ("5", "B-1", "JPY", "EC", [(TOYOTA, "7203 JP")]),
    ("6", "C-1", "JPY", "EP", [(TOYOTA, "7203")]),
    ("7", "A-1", "USD", "DBT", [(TWO, "BBB")]),  # a bond
    ("8", "A-1", "N/A", "EC", [(TWO, "BBB")]),  # no currency stated
    ("9", "A-1", "USD", "EC", [("US0378331006", "BAD")]),  # its check digit does not hold
    ("10", "A-1", "USD", "EC", [("N/A", "BAD")]),
    ("11", "A-1", "USD", "EC", [(TWO, "")]),  # no ticker
    ("13", "A-1", "INR", "EC", [(TWO, "CCC IN")]),  # one the account does not trade in yet
    ("12", "Z-9", "USD", "EC", [(TWO, "BBB")]),  # a report without a registrant
]


def archive(rows: list[Row] = ROWS, **changed: str | None) -> bytes:
    """An N-PORT data set of ``rows``; ``changed`` replaces a table's text, or drops it."""
    tables: dict[str, str | None] = {
        "REGISTRANT": "ACCESSION_NUMBER\tCIK\tREGISTRANT_NAME\n"
        + "".join(f"{report}\t{cik}\tx\n" for report, cik in REGISTRANTS.items()),
        "IDENTIFIERS": "HOLDING_ID\tIDENTIFIERS_ID\tIDENTIFIER_ISIN\tIDENTIFIER_TICKER\tOTHER\n"
        + "".join(
            f"{holding}\t0\t{isin}\t{ticker}\t\n"
            for holding, _, _, _, stated in rows
            for isin, ticker in stated
        ),
        "FUND_REPORTED_HOLDING": "ACCESSION_NUMBER\tHOLDING_ID\tCURRENCY_CODE\tASSET_CAT\n"
        + "".join(
            f"{report}\t{holding}\t{currency}\t{category}\n"
            for holding, report, currency, category, _ in rows
        )
        + "A-1\t1\n",  # a row cut short
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as made:
        for name, text in {**tables, **changed}.items():
            if text is not None:
                made.writestr(f"{name}.tsv", text)
    return out.getvalue()


def read(path: Path, content: bytes) -> list[FiledIsin]:
    path.write_bytes(content)
    return read_data_set(path, asset_categories={"EC", "EP"})


def no_retry(settings: ObliskConfig) -> RetryPolicy:
    return RetryPolicy.from_settings(settings.http.model_copy(update={"retries": 0}))


async def run(
    settings: ObliskConfig,
    worker: StoreWorker,
    *,
    at: datetime = NEW_YEAR,
    user_agent: str | None = "test agent",
    dry_run: bool = False,
) -> Any:
    async def no_sleep(_seconds: float) -> None:
        return None

    async with httpx.AsyncClient() as client:
        collector = IsinsCollector(
            settings,
            client=client,
            policy=no_retry(settings),
            worker=worker,
            user_agent=user_agent,
            sleep=no_sleep,
            now=lambda: at,
        )
        return await collector.run(dry_run=dry_run)


# ── reading ──


def test_each_ticker_and_currency_counts_the_registrants_that_state_each_isin(
    tmp_path: Path,
) -> None:
    found = {(f.ticker, f.currency, f.isin): f.filers for f in read(tmp_path / "a.zip", archive())}
    assert found == {
        ("AAA", "USD", ONE): 2,  # two registrants, however many funds
        ("AAA", "USD", TWO): 1,
        ("7203", "JPY", TOYOTA): 2,
        ("CCC", "INR", TWO): 1,
    }


@pytest.mark.parametrize(
    ("written", "read_as"),
    [
        ("BRK/B US", "BRKB"),
        ("BRK B", "BRKB"),
        ("BRK.B", "BRKB"),
        ("prysmian im", "PRYSMIAN"),
        ("7203", "7203"),
        ("US", "US"),
        ("", ""),
    ],
)
def test_a_ticker_reads_alike_whoever_writes_it(written: str, read_as: str) -> None:
    # A class of two letters would read as a country; no share class has two.
    assert filed_ticker(written) == read_as


def test_an_archive_that_cannot_be_read_whole_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "a.zip"
    with pytest.raises(DataSourceError, match="cannot be read"):
        read(path, b"<html>busy</html>")
    with pytest.raises(DataSourceError, match="IDENTIFIERS"):
        read(path, archive(IDENTIFIERS=None))
    with pytest.raises(DataSourceError, match="has no column CIK"):
        read(path, archive(REGISTRANT="ACCESSION_NUMBER\tNAME\nA-1\tx\n"))


@pytest.mark.parametrize(
    ("day", "quarter"),
    [
        (date(2027, 1, 1), (2026, 4, date(2026, 12, 31))),
        (date(2026, 12, 31), (2026, 3, date(2026, 9, 30))),
        (date(2026, 4, 1), (2026, 1, date(2026, 3, 31))),
        (date(2026, 9, 30), (2026, 2, date(2026, 6, 30))),
    ],
)
def test_the_newest_quarter_that_ended(day: date, quarter: tuple[int, int, date]) -> None:
    assert quarter_before(day) == quarter


# ── the collector ──


@respx.mock
async def test_a_quarter_not_published_yet_leaves_the_one_before_it(
    shipped_settings: ObliskConfig, store_worker: StoreWorker, store: Store
) -> None:
    newest = respx.get(Q4).mock(return_value=httpx.Response(404))
    before = respx.get(Q3).mock(return_value=httpx.Response(200, content=archive()))
    collection = await run(shipped_settings, store_worker)
    assert collection.status == "ok"
    assert [(o.target, o.rows) for o in collection.outcomes] == [("2026q3", 4)]
    assert before.calls.last.request.headers["User-Agent"] == "test agent"
    found = stocks_repo.filed_isins(store, ticker="AAA", currency="USD", as_of=NEW_YEAR.date())
    assert found is not None
    data_set, isins = found
    assert (data_set.data_set, data_set.ended_on) == ("2026q3", date(2026, 9, 30))
    assert [(f.isin, f.filers) for f in isins] == [(ONE, 2), (TWO, 1)]
    # The next run asks whether the newest is out, and not for the one held.
    again = await run(shipped_settings, store_worker)
    assert (again.status, newest.call_count, before.call_count) == ("ok", 2, 1)
    assert again.outcomes[0].detail == {"held": True}
    # Once it is published it is read, and it is what an idea asks.
    newest.mock(return_value=httpx.Response(200, content=archive(ROWS[:1])))
    await run(shipped_settings, store_worker)
    found = stocks_repo.filed_isins(store, ticker="AAA", currency="USD", as_of=NEW_YEAR.date())
    assert found is not None
    assert (found[0].data_set, [f.filers for f in found[1]]) == ("2026q4", [1])


@respx.mock
async def test_what_cannot_be_read_fails_the_run_and_keeps_nothing(
    shipped_settings: ObliskConfig, store_worker: StoreWorker, store: Store
) -> None:
    route = respx.get(Q4)
    older = respx.get(Q3).mock(return_value=httpx.Response(404))

    async def failure() -> str:
        collection = await run(shipped_settings, store_worker)
        assert collection.status == "error"
        assert stocks_repo.isin_data_sets(store) == frozenset()
        return str(collection.outcomes[0].reason)

    route.mock(return_value=httpx.Response(403))
    assert "answered HTTP 403" in await failure()
    route.mock(side_effect=httpx.ConnectError("down"))
    assert "ConnectError" in await failure()
    route.mock(return_value=httpx.Response(200, content=b"cut off"))
    assert "cannot be read" in await failure()
    route.mock(return_value=httpx.Response(200, content=archive([])))
    assert "states no ISIN" in await failure()
    assert older.call_count == 0  # a failure is not a quarter that is missing
    route.mock(return_value=httpx.Response(404))
    assert "neither of the last two quarters" in await failure()
    calls = route.call_count
    unnamed = await run(shipped_settings, store_worker, user_agent=None)
    assert unnamed.status == "error"
    assert route.call_count == calls  # nothing is asked of the SEC without a User-Agent


@respx.mock
async def test_a_dry_run_reads_and_keeps_nothing(
    shipped_settings: ObliskConfig, store_worker: StoreWorker, store: Store
) -> None:
    respx.get(Q4).mock(return_value=httpx.Response(200, content=archive()))
    collection = await run(shipped_settings, store_worker, dry_run=True)
    assert (collection.status, collection.outcomes[0].rows) == ("ok", 4)
    assert stocks_repo.isin_data_sets(store) == frozenset()


# ── the store ──


def quarter(store: Store, name: str, ended: date, known: datetime, *filed: FiledIsin) -> None:
    data_set = IsinDataSet(data_set=name, ended_on=ended, known_at=known)
    stocks_repo.save_filed_isins(store, data_set, filed)


def test_a_quarter_is_read_from_the_day_it_was_collected(store: Store) -> None:
    def newest(as_of: date) -> str | None:
        found = stocks_repo.filed_isins(store, ticker="AAA", currency="USD", as_of=as_of)
        return None if found is None else found[0].data_set

    old = FiledIsin(ticker="AAA", currency="USD", isin=ONE, filers=3)
    quarter(store, "2026q3", date(2026, 9, 30), datetime(2026, 10, 20, 9, 0, tzinfo=UTC), old)
    quarter(store, "2026q4", date(2026, 12, 31), datetime(2027, 1, 20, 9, 0, tzinfo=UTC))
    assert newest(date(2026, 10, 19)) is None
    assert newest(date(2026, 10, 20)) == "2026q3"
    assert newest(date(2027, 1, 19)) == "2026q3"
    assert newest(date(2027, 1, 20)) == "2026q4"
    # The newest quarter alone answers: a name it lacks is not taken from an older one.
    assert stocks_repo.filed_isins(
        store, ticker="AAA", currency="USD", as_of=date(2027, 1, 20)
    ) == (IsinDataSet(
        data_set="2026q4",
        ended_on=date(2026, 12, 31),
        known_at=datetime(2027, 1, 20, 9, 0, tzinfo=UTC),
    ), ())  # fmt: skip


def test_a_quarter_is_kept_whole_and_never_changed(store: Store) -> None:
    filed = FiledIsin(ticker="AAA", currency="USD", isin=ONE, filers=3)
    known = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)
    with pytest.raises(StoreError, match="UNIQUE"):
        quarter(store, "2026q3", date(2026, 9, 30), known, filed, filed)
    assert stocks_repo.isin_data_sets(store) == frozenset()
    quarter(store, "2026q3", date(2026, 9, 30), known, filed)
    for statement in (
        "UPDATE filed_isins SET filers = 9",
        "DELETE FROM filed_isins",
        "UPDATE isin_data_sets SET ended_on = '2026-12-31'",
        "DELETE FROM isin_data_sets",
    ):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            store.execute(statement)
