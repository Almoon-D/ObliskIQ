"""The ISIN of a share, as the funds registered with the SEC state it (``stock_isins``; DECISIONS
D248).

Every fund reports its holdings on Form N-PORT, and the SEC publishes each quarter's reports as one
archive of tables, free (``stocks.isins.url_template``). A fund states a holding's ISIN and, many
of them, its ticker too: :func:`read_data_set` counts, for each ticker and the currency it is held
in, the registrants that state each ISIN. It holds US shares and shares abroad alike. A ticker is
not an identity (``SAN`` in euros is Sanofi and Banco Santander), so nothing here names a share's
ISIN: the broker's contract search does, among what two or more registrants state
(``decision/share_isin.py``).

A run asks for the newest quarter that has ended, and for the one before it while the SEC has not
published that one (HTTP 404). A data set already held is not asked for again. The archive, some
440 MB, goes to a temporary file and is read row by row, off the event loop; one that cannot be
read whole stores nothing.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import asyncio
import re
import tempfile
import zipfile
import zlib
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from collections.abc import Collection as Names
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Final

import httpx

from ...config.schema import ObliskConfig
from ...domain.stocks import FiledIsin, IsinDataSet
from ...domain.tax import isin_check_digit_holds
from ...errors import DataSourceError, UpstreamError
from ...store import stocks as stocks_repo
from ...store.worker import StoreWorker
from ...util.http import RetryPolicy
from ..market.plumbing import Collection, Sleep, failure_text
from ..sec import sec_download

SOURCE: Final = "stock_isins"
HTTP_OK: Final = 200
HTTP_NOT_FOUND: Final = 404
#: The archive's tables and the columns read of each.
REGISTRANTS: Final = ("REGISTRANT.tsv", ("ACCESSION_NUMBER", "CIK"))
IDENTIFIERS: Final = ("IDENTIFIERS.tsv", ("HOLDING_ID", "IDENTIFIER_ISIN", "IDENTIFIER_TICKER"))
HOLDINGS: Final = (
    "FUND_REPORTED_HOLDING.tsv",
    ("HOLDING_ID", "ACCESSION_NUMBER", "CURRENCY_CODE", "ASSET_CAT"),
)
QUARTERS: Final = 4
MONTHS_A_QUARTER: Final = 3
#: A currency's code; a holding stated without one (``N/A``) is left out.
CURRENCY: Final = re.compile(r"[A-Z]{3}")
#: The letters of the country code some filers write after a ticker (``PRY IM``).
COUNTRY_CODE: Final = 2


def filed_ticker(text: str) -> str:
    """A ticker as every filer and broker writes it alike: without its country code, punctuation
    or case (``BRK/B US``, ``BRK B`` and ``BRK.B`` are ``BRKB``)."""
    words = text.upper().split()
    if len(words) > 1 and len(words[-1]) == COUNTRY_CODE:
        words = words[:-1]
    return re.sub(r"[^A-Z0-9]", "", "".join(words))


def quarter_before(day: date) -> tuple[int, int, date]:
    """The newest quarter that ended before ``day``: its year, its number and its last day."""
    first = date(day.year, MONTHS_A_QUARTER * ((day.month - 1) // MONTHS_A_QUARTER) + 1, 1)
    ended = first - timedelta(days=1)
    return ended.year, (ended.month - 1) // MONTHS_A_QUARTER + 1, ended


def _rows(archive: zipfile.ZipFile, table: tuple[str, Sequence[str]]) -> Iterator[list[str]]:
    """Each row of a table, as the columns asked for; a row cut short is left out."""
    name, wanted = table
    with archive.open(name) as lines:
        header = lines.readline().decode("utf-8-sig").rstrip("\r\n").split("\t")
        missing = [column for column in wanted if column not in header]
        if missing:
            raise DataSourceError(f"{name} has no column {', '.join(missing)}")
        places = [header.index(column) for column in wanted]
        last = max(places) + 1
        for line in lines:
            cells = line.decode("utf-8", "replace").rstrip("\r\n").split("\t", last)
            if len(cells) >= last:
                yield [cells[place].strip() for place in places]


def read_data_set(path: Path, *, asset_categories: Names[str]) -> list[FiledIsin]:
    """What the archive's funds state of the shares they hold: each ticker's ISINs, by the currency
    it is held in, and how many registrants state each. Every currency is kept, so one the book
    takes later needs no new quarter. An ISIN whose form or check digit fails is left out. The rows
    of one holding's identifiers stand together in the archive."""
    try:
        with zipfile.ZipFile(path) as archive:
            registrant = dict(_rows(archive, REGISTRANTS))
            named: dict[str, tuple[str, str]] = {}
            at, isin, ticker = "", "", ""
            for holding, stated, called in _rows(archive, IDENTIFIERS):
                if holding != at:
                    at, isin, ticker = holding, "", ""
                isin, ticker = stated or isin, filed_ticker(called) or ticker
                if isin and ticker:
                    named[holding] = (ticker, isin)
            filers: defaultdict[tuple[str, str, str], set[str]] = defaultdict(set)
            for holding, accession, currency, category in _rows(archive, HOLDINGS):
                found = named.get(holding)
                filer = registrant.get(accession)
                if found is None or filer is None or category not in asset_categories:
                    continue
                if CURRENCY.fullmatch(currency):
                    filers[found[0], currency, found[1]].add(filer)
    except (KeyError, zipfile.BadZipFile, zlib.error, EOFError) as exc:
        raise DataSourceError(f"the N-PORT data set cannot be read: {exc}") from None
    return [
        FiledIsin(ticker=ticker, currency=currency, isin=isin, filers=len(ciks))
        for (ticker, currency, isin), ciks in sorted(filers.items())
        if isin_check_digit_holds(isin)
    ]


class IsinsCollector:
    """Keeps the newest quarter's ISINs, as the funds state them."""

    def __init__(
        self,
        settings: ObliskConfig,
        *,
        client: httpx.AsyncClient,
        policy: RetryPolicy,
        worker: StoreWorker,
        user_agent: str | None,
        sleep: Sleep,
        now: Callable[[], datetime],
    ) -> None:
        self._config = settings.sources.stocks.isins
        self._spacing = settings.sources.insiders.request_spacing_seconds
        self._client = client
        self._policy = policy
        self._worker = worker
        self._user_agent = user_agent
        self._sleep = sleep
        self._now = now

    async def run(self, *, dry_run: bool = False) -> Collection:
        collection = Collection(SOURCE)
        held = await self._worker.run(stocks_repo.isin_data_sets)
        day = self._now().date()
        for _ in range(2):
            year, quarter, day = quarter_before(day)
            name = f"{year}q{quarter}"
            if name in held:
                collection.succeeded(name, 0, held=True)
                return collection
            try:
                found = await self._read(year, quarter)
            except (DataSourceError, UpstreamError) as exc:
                collection.failed(name, failure_text(exc))
                return collection
            if found is None:  # not published yet
                continue
            if not dry_run:
                data_set = IsinDataSet(data_set=name, ended_on=day, known_at=self._now())
                await self._worker.run(stocks_repo.save_filed_isins, data_set, found)
            collection.succeeded(name, len(found))
            return collection
        collection.failed(name, "the SEC publishes neither of the last two quarters' data sets")
        return collection

    async def _read(self, year: int, quarter: int) -> list[FiledIsin] | None:
        """One quarter's data set; ``None`` while the SEC has not published it."""
        url = self._config.url_template.format(year=year, quarter=quarter)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nport.zip"
            status = await sec_download(
                self._client,
                url,
                path,
                policy=self._policy,
                user_agent=self._user_agent,
                spacing=self._spacing,
                sleep=self._sleep,
            )
            if status == HTTP_NOT_FOUND:
                return None
            if status != HTTP_OK:
                raise UpstreamError(f"{url} answered HTTP {status}")
            found = await asyncio.to_thread(
                read_data_set, path, asset_categories=self._config.asset_categories
            )
        if not found:
            raise DataSourceError(f"{url} states no ISIN")
        return found
