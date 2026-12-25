"""Form 4 filings of the US stock candidates, collected forward from EDGAR's daily index.

Each run reads the day's form index (``form.YYYYMMDD.idx``) for every day of the last
``lookback_days`` not read whole yet (:func:`days_to_read`), keeps the Form 4 lines of the issuers
it follows, and fetches each new filing's full submission once (the accession is the key; a filing
held is never fetched again). The issuers followed are the stock candidates of
``insiders.country`` (holdings lines) and the universe's shares listed on ``insiders.venues``,
mapped to their CIKs through the SEC's ticker file. Every SEC request carries ``SEC_USER_AGENT`` and
keeps to its fair-access pace.

A day is read whole when its index was read after the day ended and every filing it lists answered;
until then the next run asks it again, for what is not held. A day whose index is absent (a weekend,
a holiday, one EDGAR has not posted yet) is not a failure: two days on it is recorded as closed. A
filing that does not parse fails alone, with its day degraded, and is not asked again.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import functools
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from ...config.schema import ObliskConfig
from ...domain.enums import AssetClass
from ...domain.universe import Holding
from ...errors import UpstreamError
from ...store import sources as source_repo
from ...store import universe as universe_repo
from ...store.worker import StoreWorker
from ...util.http import RetryPolicy
from ..market.plumbing import Collection, Pacer, failure_text
from ..market.targets import venue_of
from ..sec import sec_get
from .form4 import parse_submission

STEP = "sec_edgar"
SOURCE = "sec_edgar"
HTTP_OK = 200
HTTP_NOT_FOUND = 404
HTTP_FORBIDDEN = 403
#: What EDGAR's storage answers, with a 403, for a file that does not exist (2026-10-23).
STORAGE_DENIAL = "<Code>AccessDenied</Code>"
INDEX_PREFIX = "index:"
#: Weekday numbers of Saturday and Sunday: EDGAR posts no index for them.
WEEKEND = frozenset({5, 6})
#: An index still absent this long after its day was never posted: EDGAR was closed.
POSTED_BY = timedelta(days=1)
#: Months in a quarter, for the index's QTRn folder.
MONTHS_PER_QUARTER = 3
#: One line of a form index: form type, company, CIK, date filed, file name.
_INDEX_LINE = re.compile(
    r"^(?P<form>\S+(?: \S+)*?)\s{2,}(?P<company>.+?)\s{2,}(?P<cik>\d+)\s{2,}"
    r"(?P<filed>\d{8})\s{2,}(?P<path>edgar/\S+\.txt)\s*$"
)
_ACCESSION = re.compile(r"(\d{10}-\d{2}-\d{6})\.txt$")


@dataclass(frozen=True, slots=True)
class IndexLine:
    form: str
    cik: int
    path: str
    company: str = ""

    @property
    def accession(self) -> str | None:
        found = _ACCESSION.search(self.path)
        return None if found is None else found.group(1)


def parse_index(text: str) -> list[IndexLine]:
    """The filings a daily form index lists (the lines after its dashed rule)."""
    lines = text.splitlines()
    start = next((i + 1 for i, line in enumerate(lines) if set(line.strip()) == {"-"}), None)
    if start is None:
        raise UpstreamError("the form index has no dashed rule before its lines")
    found: list[IndexLine] = []
    for line in lines[start:]:
        match = _INDEX_LINE.match(line)
        if match is not None:
            found.append(
                IndexLine(match["form"], int(match["cik"]), match["path"], match["company"].strip())
            )
    return found


def normalised_ticker(ticker: str) -> str:
    """A ticker without punctuation or case: holdings write BRKB, the SEC BRK-B."""
    return re.sub(r"[^A-Z0-9]", "", ticker.upper())


def ticker_ciks(body: Any) -> dict[str, int]:
    """The SEC's ticker file (``{"0": {"cik_str": 320193, "ticker": "AAPL"}, ...}``)."""
    if not isinstance(body, dict):
        raise UpstreamError("the SEC's ticker file is not a mapping")
    found: dict[str, int] = {}
    for entry in body.values():
        if isinstance(entry, dict) and entry.get("ticker") and entry.get("cik_str"):
            found.setdefault(normalised_ticker(str(entry["ticker"])), int(entry["cik_str"]))
    return found


def followed_tickers(settings: ObliskConfig, holdings: Iterable[Holding]) -> set[str]:
    """The tickers of the candidates whose filings are read."""
    insiders = settings.sources.insiders
    tickers = {line.ticker for line in holdings if line.country == insiders.country}
    tickers |= {
        instrument.symbol
        for instrument in settings.universe.instruments
        if instrument.asset_class is AssetClass.STOCK
        and venue_of(settings, instrument.listing_exchange) in insiders.venues
    }
    return tickers


def absent(response: httpx.Response) -> bool:
    """Whether EDGAR says a file does not exist: a 404, or the 403 its storage answers for a
    missing key (an XML ``AccessDenied``). A 403 page refusing the client is not absence."""
    if response.status_code == HTTP_NOT_FOUND:
        return True
    return response.status_code == HTTP_FORBIDDEN and STORAGE_DENIAL in response.text


def index_url(template: str, day: date) -> str:
    quarter = (day.month - 1) // MONTHS_PER_QUARTER + 1
    return template.format(year=day.year, quarter=quarter, day=day.strftime("%Y%m%d"))


def days_to_read(read: Iterable[str], *, today: date, lookback_days: int) -> list[date]:
    """The weekdays of the last ``lookback_days``, today's included, that no target of ``read``
    names, oldest first: a day that failed, or that no run reached, is asked until it answers."""
    held = set(read)
    days = (today - timedelta(days=back) for back in range(lookback_days, -1, -1))
    return [d for d in days if d.weekday() not in WEEKEND and f"{INDEX_PREFIX}{d}" not in held]


class Form4Collector:
    """Reads the daily indexes and stores the new Form 4 filings of the issuers followed."""

    def __init__(
        self,
        settings: ObliskConfig,
        *,
        client: httpx.AsyncClient,
        policy: RetryPolicy,
        worker: StoreWorker,
        pacer: Pacer,
        user_agent: str | None,
        now: Callable[[], datetime],
        sleep: Callable[[float], Any],
    ) -> None:
        self._settings = settings
        self._config = settings.sources.insiders
        self._zone = ZoneInfo(self._config.timezone)
        self._client = client
        self._policy = policy
        self._worker = worker
        self._pacer = pacer
        self._user_agent = user_agent
        self._now = now
        self._sleep = sleep

    async def _get(self, url: str) -> httpx.Response:
        return await sec_get(
            self._client,
            url,
            policy=self._policy,
            user_agent=self._user_agent,
            spacing=self._config.request_spacing_seconds,
            sleep=self._sleep,
        )

    async def run(self, *, dry_run: bool = False) -> Collection:
        collection = Collection(STEP)
        try:
            ciks = await self._issuers()
        except Exception as exc:  # without the issuers there is nothing to follow
            collection.failed("issuers", failure_text(exc))
            return collection
        if not ciks:
            collection.empty_reason = (
                f"no stock candidate of {self._config.country} maps to an SEC CIK"
            )
            return collection
        today = self._now().astimezone(self._zone).date()
        read = await self._worker.run(source_repo.succeeded_targets, SOURCE, INDEX_PREFIX)
        for day in days_to_read(read, today=today, lookback_days=self._config.lookback_days):
            try:
                await self._pacer.retry(
                    day.isoformat(),
                    functools.partial(self._day, day, today, ciks, collection, dry_run),
                )
            except Exception as exc:  # one day never stops the next
                collection.failed(f"{INDEX_PREFIX}{day}", failure_text(exc))
        collection.notes["issuers"] = len(ciks)
        return collection

    async def _issuers(self) -> dict[int, str]:
        response = await self._get(self._config.tickers_url)
        if response.status_code != HTTP_OK:
            raise UpstreamError(f"the SEC's ticker file answered HTTP {response.status_code}")
        by_ticker = ticker_ciks(response.json())
        holdings = await self._worker.run(
            universe_repo.candidate_holdings, as_of=self._now().date()
        )
        return {
            cik: ticker
            for ticker in sorted(followed_tickers(self._settings, holdings))
            if (cik := by_ticker.get(normalised_ticker(ticker))) is not None
        }

    async def _day(
        self,
        day: date,
        today: date,
        ciks: Mapping[int, str],
        collection: Collection,
        dry_run: bool,
    ) -> None:
        target = f"{INDEX_PREFIX}{day}"
        response = await self._get(index_url(self._config.daily_index_url_template, day))
        if absent(response):
            if day < today - POSTED_BY and not dry_run:
                await self._record(target, ok=True, rows=0, detail="no index: EDGAR was closed")
            return
        if response.status_code != HTTP_OK:
            raise UpstreamError(f"the index of {day} answered HTTP {response.status_code}")
        lines = [
            line
            for line in parse_index(response.text)
            if line.form in self._config.forms and line.cik in ciks
        ]
        saved = 0
        unanswered: list[str] = []
        unread: list[str] = []
        seen: set[str] = set()
        for line in lines:
            accession = line.accession
            if accession is None or accession in seen:
                continue
            seen.add(accession)
            if await self._worker.run(source_repo.has_insider_filing, accession):
                continue
            try:
                submission = await self._submission(line)
            except Exception as exc:  # one filing never stops its day; asked again
                unanswered.append(f"{accession}: {failure_text(exc)}")
                continue
            try:
                filing = parse_submission(submission, zone=self._zone, collected_at=self._now())
            except Exception as exc:  # it would read the same tomorrow
                unread.append(f"{accession}: {failure_text(exc)}")
                continue
            if filing.issuer_cik not in ciks:
                continue  # listed under a followed owner's CIK, about another issuer
            if not dry_run:
                await self._worker.run(source_repo.save_insider_filing, filing)
            saved += 1
        reason = "; ".join([*unanswered, *unread])
        if not dry_run:
            whole = day < today and not unanswered
            await self._record(target, ok=whole, rows=saved, detail=reason or None)
        collection.succeeded(target, saved, degraded=bool(reason), reason=reason, listed=len(seen))

    async def _submission(self, line: IndexLine) -> str:
        response = await self._get(f"{self._config.archive_url}/{line.path}")
        if response.status_code != HTTP_OK:
            raise UpstreamError(f"{line.path} answered HTTP {response.status_code}")
        return response.text

    async def _record(self, target: str, *, ok: bool, rows: int, detail: str | None) -> None:
        await self._worker.run(
            source_repo.record_target,
            SOURCE,
            target,
            at=self._now(),
            ok=ok,
            rows=rows,
            detail=detail,
        )
