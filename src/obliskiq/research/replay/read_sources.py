"""What the exam on companies' filings reads (H20): public files kept in a folder, and today's names
and closes added to the replay's store.

Every source is free and keeps what later disappeared:

* the SEC's **form index** by quarter (who files periodic reports), its bulk **submissions** (every
  company's filings, names and industry) and **company facts** (what each reported and when);
* its files of **failed deliveries** (a close of any share that failed to settle that day, listed
  today or not), and its **insider data sets** (Forms 3, 4 and 5 by quarter, out about a week after
  it ends);
* its **full-text search**: the 8-Ks that say one of the registered phrases;
* FINRA's **daily volume** by share, and Yahoo's closes of the world fund and of the euro.

A file whose content is final (a past quarter's, a day's) is read once. One that changes is read
again when what is held was read on or before the last day it has to cover. The store's names and
closes are brought up to yesterday: today's listed names join those held, each new company gets its
industry, and every share still trading gets its new sessions as quoted on their day.

:func:`fix_parts` then writes each part of the exam whose window is over, once, before any of its
questions; and :meth:`ReadingSources.texts` reads the filings it will show.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import asyncio
import functools
import hashlib
import json
import math
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Final
from urllib.parse import urlencode, urljoin

from ...data.stocks.parse import chain, parse_listings
from ...errors import DataSourceError, ReplayRefusedError, UpstreamError
from ...grid.stock_screen import months_before
from ...store import reading as reading_repo
from ...store import sources as source_repo
from ...store import stocks as stocks_repo
from ...store.db import Store
from ...store.reading import MemoryQuestion, Part, ReadingEvent
from ...util.http import get_with_retry
from ..data import YahooBar, yahoo_sessions
from ..prereg_reading import AnalystReadingSpec
from .probe import draw_of, quarter_of
from .read_events import (
    PERIODIC,
    PHRASES,
    Company,
    Event,
    Filed,
    Found,
    Insiders,
    Stated,
    events_of,
    indexed,
    read_companies,
    read_insiders,
    read_stated,
)
from .read_panel import FIRST_SESSION, NEW, Priced, Prices
from .read_sheet import CHECK_FIRST, CHECK_LAST, check_events, chosen, tradeable
from .read_text import CLUSTER_KIND, filing_text, purchase_lines, results_before
from .sources import (
    HTTP_OK,
    MONTHS_PER_QUARTER,
    MONTHS_PER_YEAR,
    SOURCE,
    Loaded,
    ReplaySources,
    Span,
    end_of,
    failure_text,
    quarters_between,
)

#: The files are read from this day on (the events' rules were counted on them).
FILES_FROM: Final = date(2023, 1, 3)
#: FINRA and the SEC answer this for a day or a quarter without a file.
NO_FILE: Final = frozenset({403, 404})
SATURDAY: Final = 5
#: The euro in dollars at Yahoo, and the first session read of it and of the fund.
FX_SYMBOL: Final = "{currency}USD=X"
FUND_FROM: Final = date(2022, 12, 1)
CLOSES_FILE: Final = "closes/{symbol}.csv"
#: The ending of a file not whole yet (``sources.http_download``).
PARTIAL: Final = ".part"
#: The store's record of what was read, by name.
FILE_TARGET: Final = "reading:file:"
BARS_TARGET: Final = "reading:bars:"
CLOSES_TARGET: Final = "reading:closes"
#: A share without a session for this long before the newest one held no longer trades.
SILENT: Final = timedelta(days=30)
#: How often the reading of the texts says where it is.
TOLD_EVERY: Final = 200
#: Sessions read again, so that the first new one has the one before it.
OVERLAP: Final = timedelta(days=10)


@dataclass(frozen=True, slots=True)
class Files:
    """The folder of the files."""

    folder: Path

    def __post_init__(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)

    def path(self, name: str) -> Path:
        found = self.folder / name
        found.parent.mkdir(parents=True, exist_ok=True)
        return found

    def every(self, name: str) -> list[Path]:
        return sorted(p for p in self.path(f"{name}/_").parent.iterdir() if p.suffix != PARTIAL)

    def keep(self, name: str, content: bytes) -> None:
        """Write a file whole or not at all."""
        path = self.path(name)
        partial = path.with_suffix(path.suffix + PARTIAL)
        partial.write_bytes(content)
        partial.replace(path)

    @property
    def submissions(self) -> Path:
        return self.path("submissions.zip")

    @property
    def companyfacts(self) -> Path:
        return self.path("companyfacts.zip")

    def closes(self, symbol: str) -> Path:
        """The closes of the fund or of the euro."""
        return self.path(CLOSES_FILE.format(symbol=symbol))


def quarter_end(year: int, quarter: int) -> date:
    month = quarter * MONTHS_PER_QUARTER
    first_after = date(year + month // MONTHS_PER_YEAR, month % MONTHS_PER_YEAR + 1, 1)
    return first_after - timedelta(days=1)


def windows(spec: AnalystReadingSpec) -> dict[Part, tuple[date, date]]:
    """The filing dates of each part, both ends included."""
    first, second = spec.group("all").last_filed, spec.group("small").last_filed
    return {
        "check": (CHECK_FIRST, CHECK_LAST),
        "first": (spec.events.first, first),
        "second": (first + timedelta(days=1), second),
    }


def insider_quarter(day: date) -> str:
    """The name the insider data set of a day's quarter carries."""
    return quarter_of(day).lower()


class ReadingSources(ReplaySources):
    """Reads the files and brings the store up to date, step by step, each step resumable."""

    def bind(self, spec: AnalystReadingSpec) -> Files:
        self._spec = spec
        self._reading = self._settings.llm.replay.reading
        self._files = Files(self._work_dir / self._reading.files_dir)
        return self._files

    async def refresh(self, *, today: date) -> list[Loaded]:
        """Every file and the store, up to yesterday."""
        until = today - timedelta(days=1)
        over = [last for _, last in windows(self._spec).values() if last < today]
        done = [
            await self._bulk(max(over)),
            await self._indexes(until),
            await self._pages(until),
            await self._volumes(until),
            await self._search(until),
            await self._fund(until),
        ]
        span = Span(date.fromisoformat(FIRST_SESSION), (), until)
        done += [await self._names_today(span), await self._companies(span)]
        done += [await self._closes(span), await self._fx(span)]
        return done

    # ── the files ──

    async def _covers(self, name: str, path: Path, day: date) -> bool:
        """Whether the file is held and was read after ``day``, the last one it has to cover."""
        read = await self._worker.run(
            source_repo.target_succeeded_at, SOURCE, f"{FILE_TARGET}{name}"
        )
        return path.exists() and read is not None and read.date() > day

    async def _bulk(self, day: date) -> Loaded:
        """The two files of every company, written anew each night."""
        read = 0
        for url, path in (
            (self._reading.submissions_zip_url, self._files.submissions),
            (self._replay.companyfacts_zip_url, self._files.companyfacts),
        ):
            if not await self._covers(path.name, path, day):
                await self._download(url, path)
                await self._mark(f"{FILE_TARGET}{path.name}", rows=1)
                read += 1
        return Loaded("bulk files", read, "the SEC's submissions and company facts")

    async def _indexes(self, until: date) -> Loaded:
        read = 0
        for year, quarter in quarters_between(FILES_FROM, until):
            name = f"index/master_{year}_{quarter}.gz"
            path = self._files.path(name)
            day = min(quarter_end(year, quarter), until)
            if await self._covers(name, path, day):
                continue
            url = self._reading.form_index_url_template.format(year=year, quarter=quarter)
            self._files.keep(name, (await self._sec(url)).content)
            await self._mark(f"{FILE_TARGET}{name}", rows=1)
            read += 1
        return Loaded("form indexes", read, "by quarter")

    async def _pages(self, until: date) -> Loaded:
        """The files two of the SEC's pages list: a file held is final."""
        years = "|".join(str(year) for year in range(FILES_FROM.year, until.year + 1))
        read = 0
        for page, folder, pattern in (
            (self._reading.fails_page_url, "fails", rf"[^\"]*cnsfails(?:{years})[^\"]*\.zip"),
            (self._reading.insiders_page_url, "insiders", rf"[^\"]*(?:{years})q\d_form345\.zip"),
        ):
            links = sorted(set(re.findall(rf'href="({pattern})"', (await self._sec(page)).text)))
            if not links:
                raise DataSourceError(f"{page} lists no file")
            for link in links:
                path = self._files.path(f"{folder}/{Path(link).name}")
                if not path.exists():
                    await self._download(urljoin(page, link), path)
                    await self._sleep(self._spacing)
                    read += 1
        return Loaded("failed deliveries and insiders", read, "files not held yet")

    async def _volumes(self, until: date) -> Loaded:
        read = 0
        for n in range((until - FILES_FROM).days + 1):
            day = FILES_FROM + timedelta(days=n)
            name = f"volume/{day:%Y%m%d}.txt"
            if day.weekday() >= SATURDAY or self._files.path(name).exists():
                continue
            url = self._reading.volume_url_template.format(day=f"{day:%Y%m%d}")
            response = await get_with_retry(self._client, url, policy=self._policy)
            if response.status_code in NO_FILE:  # no session that day
                continue
            if response.status_code != HTTP_OK:
                raise UpstreamError(f"{url} answered HTTP {response.status_code}")
            self._files.keep(name, response.content)
            read += 1
        return Loaded("volume", read, "days not held yet")

    async def _search(self, until: date) -> Loaded:
        """Every hit of the registered phrases, a file a quarter."""
        read = 0
        for year, quarter in quarters_between(FILES_FROM, until):
            name = f"search/{year}_{quarter}.json"
            path = self._files.path(name)
            last = min(quarter_end(year, quarter), until)
            if await self._covers(name, path, last):
                continue
            start = max(FILES_FROM, date(year, (quarter - 1) * MONTHS_PER_QUARTER + 1, 1))
            hits = []
            for announced, phrases in PHRASES.items():
                for phrase in phrases:
                    hits += [[announced, *hit] for hit in await self._hits(phrase, start, last)]
            self._files.keep(name, json.dumps(hits).encode())
            await self._mark(f"{FILE_TARGET}{name}", rows=len(hits))
            read += len(hits)
        return Loaded("phrases", read, "documents of 8-Ks that say one, in the quarters read now")

    async def _hits(self, phrase: str, start: date, end: date) -> list[list[object]]:
        found: list[list[object]] = []
        while True:
            query = {
                "q": f'"{phrase}"',
                "forms": "8-K",
                "dateRange": "custom",
                "startdt": start.isoformat(),
                "enddt": end.isoformat(),
                "from": len(found),
            }
            body = (await self._sec(f"{self._reading.search_url}?{urlencode(query)}")).json()
            try:
                total, hits = body["hits"]["total"]["value"], body["hits"]["hits"]
                for hit in hits:
                    of = hit["_source"]
                    items = list(of["items"] or ())
                    ciks = [int(cik) for cik in of["ciks"]]
                    found.append([of["adsh"], ciks, of["file_date"], items, of["file_type"]])
            except (KeyError, TypeError, ValueError) as exc:
                raise UpstreamError(f"the SEC's search answered another shape: {exc!r}") from None
            if len(found) >= total or not hits:
                return found

    async def _fund(self, until: date) -> Loaded:
        fund = self._spec.yardsticks.fund
        rows = 0
        for symbol in (fund.symbol, FX_SYMBOL.format(currency=fund.currency)):
            answer = await self._asked(symbol, FUND_FROM, until)
            if not answer:
                raise DataSourceError(f"Yahoo answered no close of {symbol}")
            text = "".join(
                f"{bar.session.isoformat()},{bar.adj_close!r}\n"
                for bar in answer
                if bar.session <= until
            )
            self._files.keep(CLOSES_FILE.format(symbol=symbol), text.encode())
            rows += len(answer)
        return Loaded("the world fund and the euro", rows, "closes")

    async def _asked(self, symbol: str, start: date, end: date) -> tuple[YahooBar, ...]:
        frame = await self._retry(
            functools.partial(asyncio.to_thread, self._yahoo, symbol, start, end)
        )
        return yahoo_sessions(frame, symbol)

    # ── the store ──

    async def _names_today(self, span: Span) -> Loaded:
        """Today's listed shares of the companies that filed a periodic report lately."""
        target = f"reading:names:{span.until.isoformat()}"
        if await self._done(target):
            return Loaded("names", 0, "held")
        since = months_before(span.until, self._replay.filer_lookback_months)
        filing = {
            cik for cik, _, day in indexed(self._files.every("index"), PERIODIC) if day > since
        }
        config = self._settings.sources.stocks.listings
        response = await self._sec(config.url)
        kept = [s for s in parse_listings(response.json(), config) if s.cik in filing]
        await self._worker.run(
            stocks_repo.save_snapshot,
            kept,
            known_at=end_of(span.until),
            content_sha256=hashlib.sha256(response.content).hexdigest(),
        )
        await self._mark(target, rows=len(kept))
        return Loaded("names", len(kept), "listed today")

    async def _closes(self, span: Span) -> Loaded:
        """The new sessions of every share still trading, and all of a new one's."""
        config = self._settings.sources.stocks.bars
        held = await self._worker.run(stocks_repo.last_sessions)
        alive = max(held.values(), default=span.history_start) - SILENT
        wanted = []
        for symbol in sorted(await self._listed(span)):
            last = held.get(symbol)
            gone = await self._done(f"bars:{symbol}") if last is None else last < alive
            if not gone and (last is None or last < span.until):
                read = await self._worker.run(
                    source_repo.target_succeeded_at, SOURCE, f"{BARS_TARGET}{symbol}"
                )
                if read is None or read.date() <= span.until:
                    wanted.append(symbol)
        rows = failed = 0
        for first in range(0, len(wanted), config.max_symbols_per_run):
            answers: list[tuple[str, tuple[YahooBar, ...]]] = []
            for symbol in wanted[first : first + config.max_symbols_per_run]:
                last = held.get(symbol)
                start = span.history_start if last is None else last - OVERLAP
                try:
                    answers.append((symbol, await self._asked(symbol, start, span.until)))
                except Exception as exc:  # one name never stops the others
                    await self._mark(
                        f"{BARS_TARGET}{symbol}", rows=0, ok=False, detail=failure_text(exc)
                    )
                    failed += 1
                await self._sleep(config.request_spacing_seconds)
            empty = sum(1 for _, answer in answers if not answer)
            if answers and empty / len(answers) > config.max_empty_share:
                raise DataSourceError(
                    f"throttled: {empty} of {len(answers)} names answered nothing; nothing of this "
                    "batch is recorded (load again later)"
                )
            for symbol, answer in answers:
                chained = chain(
                    answer,
                    symbol=symbol,
                    after=held.get(symbol),
                    until=span.until,
                    known_at=end_of(span.until),
                )
                bars = [bar.model_copy(update={"known_at": end_of(bar.session)}) for bar in chained]
                saved = await self._worker.run(stocks_repo.save_bars, bars)
                await self._mark(f"{BARS_TARGET}{symbol}", rows=saved)
                if symbol not in held:
                    await self._mark(f"bars:{symbol}", rows=saved)
                rows += saved
        if failed > len(wanted) * float(config.max_empty_share):
            raise DataSourceError(f"{failed} of {len(wanted)} shares could not be read: load again")
        await self._mark(CLOSES_TARGET, rows=rows)
        return Loaded("closes", rows, f"{len(wanted)} shares asked for, {failed} not read")

    # ── the texts ──

    async def texts(self, events: Sequence[ReadingEvent], *, tell: Callable[[str], None]) -> int:
        """Read the text of every event not held yet; the count that could not be read."""
        held = await self._worker.run(reading_repo.with_text)
        owed = [event for event in events if event.event_id not in held]
        failed = 0
        for done, event in enumerate(owed, start=1):
            try:
                text = await filing_text(
                    event, self._document, characters=self._spec.question.characters
                )
            except Exception as exc:  # one filing never stops the others
                tell(f"{event.accession}: {failure_text(exc)}")
                failed += 1
                continue
            await self._worker.run(reading_repo.save_text, event.event_id, text)
            if done % TOLD_EVERY == 0:
                tell(f"{done} of {len(owed)} filings read")
        return failed

    async def _document(self, cik: int, accession: str, name: str) -> str:
        template = self._settings.sources.filings.document_url_template
        url = template.format(cik=cik, folder=accession.replace("-", ""), name=name)
        return (await self._sec(url)).text


# ── the parts of the exam, fixed ──


def closes_until(store: Store) -> date | None:
    """The last day the store's closes are whole to."""
    read = source_repo.target_succeeded_at(store, SOURCE, CLOSES_TARGET)
    return None if read is None else read.date() - timedelta(days=1)


def not_ready(files: Files, last: date, *, until: date | None) -> str | None:
    """Why a part whose last filing is of ``last`` cannot be fixed yet; ``None`` when it can."""
    if until is None or until < last:
        return f"its last filings are of {last.isoformat()}, and the closes held end before"
    wanted = insider_quarter(last)
    if not any(path.name.startswith(wanted) for path in files.every("insiders")):
        return (
            f"the SEC has not published its insiders' file of {wanted} yet (about a week after the "
            "quarter ends)"
        )
    return None


@dataclass(frozen=True, slots=True)
class World:
    """Every company, filing and price the events are worked out from."""

    companies: Mapping[int, Company]
    filings: Mapping[int, Sequence[Filed]]
    insiders: Insiders
    events: Sequence[Event]


def _found(files: Files) -> list[Found]:
    return [
        Found(announced, accession, tuple(ciks), date.fromisoformat(day), frozenset(items), kind)
        for path in files.every("search")
        for announced, accession, ciks, day, items, kind in json.loads(path.read_text("utf-8"))
    ]


def read_world(files: Files) -> World:
    ciks = sorted({cik for cik, _, _ in indexed(files.every("index"), PERIODIC)})
    companies, filings = read_companies(files.submissions, ciks)
    insiders = read_insiders(files.every("insiders"))
    by_company: dict[int, list[Filed]] = {}
    for filing in filings:
        by_company.setdefault(filing.cik, []).append(filing)
    events = events_of(companies, filings, _found(files), insiders.buys)
    return World(companies, by_company, insiders, events)


def open_prices(
    store: Store, files: Files, companies: Mapping[int, Company], insiders: Insiders, *, until: date
) -> Prices:
    return Prices(
        store,
        fails=files.every("fails"),
        volume=files.every("volume"),
        companies=companies,
        symbols={cik: insiders.symbols[cik] for cik in companies if cik in insiders.symbols},
        until=until,
    )


def ticker_on(insiders: Insiders, cik: int, day: date, otherwise: str | None) -> str | None:
    """The ticker on the company's newest Form 4 filed by ``day``; else ``otherwise``."""
    given = [(when, symbol) for symbol, when in insiders.symbols.get(cik, ()) if when <= day]
    return max(given)[1] if given else otherwise


def _row(event: Event, priced: Priced, world: World) -> ReadingEvent:
    company = world.companies[event.cik]
    cluster = event.kind == CLUSTER_KIND
    today = company.tickers[0] if company.tickers else priced.symbol
    return ReadingEvent(
        kind=event.kind,
        cik=event.cik,
        filed=event.filed,
        accession=event.accession,
        company=company.name_on(event.filed),
        ticker=ticker_on(world.insiders, event.cik, event.filed, today),
        industry=company.industry,
        sic=company.sic,
        source=priced.source,
        price=priced.price,
        facts={str(fact): value for fact, value in priced.facts.items()},
        purchases=purchase_lines(world.insiders, event.cik, event.filed) if cluster else None,
        results=(
            results_before(world.filings.get(event.cik, ()), event.filed) if cluster else None
        ),
    )


def memory_questions(
    rows: Iterable[tuple[ReadingEvent, Priced]], spec: AnalystReadingSpec
) -> list[MemoryQuestion]:
    """The probe's questions: companies with an event in the quarter, each once, whose share already
    traded and has an outcome; the date is the event's."""
    probe = spec.probe
    asked = {*probe.quarters, *probe.control_quarters}
    pools: dict[date, dict[str, float]] = {}
    names: dict[date, dict[str, str]] = {}
    seen: set[tuple[str, int]] = set()
    for event, priced in rows:
        quarter, path = quarter_of(event.filed), priced.paths.get(probe.sessions)
        if (
            quarter not in asked
            or (quarter, event.cik) in seen
            or path is None
            or event.ticker is None
            or event.kind in NEW
            or not tradeable(event, spec)
        ):
            continue
        seen.add((quarter, event.cik))
        pools.setdefault(event.filed, {})[event.ticker] = math.exp(path.growth)
        names.setdefault(event.filed, {})[event.ticker] = event.company
    drawn = draw_of(
        pools, names, seed=probe.seed, questions_per_quarter=probe.questions_per_quarter
    )
    short = {
        quarter
        for quarter in asked
        if sum(q.quarter == quarter for q in drawn) < probe.questions_per_quarter
    }
    if short:
        raise ReplayRefusedError(
            f"too few companies for the memory questions of {', '.join(sorted(short))}: load again"
        )
    return [
        MemoryQuestion(q.quarter, q.seq, q.sheet_date, q.ticker, q.company, q.rose) for q in drawn
    ]


def fix_parts(
    store: Store,
    files: Files,
    spec: AnalystReadingSpec,
    *,
    now: datetime,
    tell: Callable[[str], None],
) -> list[Part]:
    """Fix every part whose window is over and whose files are whole; those fixed now. A part fixed
    is never worked out again. The first reading's and the first check's are fixed together, with
    the memory questions."""
    held = reading_repo.fixed_parts(store, spec.id)
    until = closes_until(store)
    dates = windows(spec)
    due: list[Part] = []
    for part in ("first", "second"):
        if part in held:
            continue
        reason = not_ready(files, dates[part][1], until=until)
        if reason is not None:
            tell(f"the events of the {part} reading are not fixed yet: {reason}")
            break
        due += ["check", "first"] if part == "first" else ["second"]
    if not due or until is None:
        return []
    world = read_world(files)
    spans = [dates[part] for part in due]
    events = [
        event
        for event in world.events
        if any(first <= event.filed <= last for first, last in spans)
    ]
    companies = {event.cik: world.companies[event.cik] for event in events}
    stated: Mapping[int, Mapping[str, Sequence[Stated]]] = read_stated(
        files.companyfacts, companies
    )
    prices = open_prices(store, files, companies, world.insiders, until=until)
    horizon = spec.outcome.horizon_sessions
    rows = []
    for event in events:
        priced = prices.priced(
            event,
            stated[event.cik],
            horizons=(horizon,),
            wait=spec.outcome.gone_waits_sessions,
        )
        rows.append((_row(event, priced, world), priced))
    questions = memory_questions(rows, spec) if "first" in due else []
    for part in due:
        first, last = dates[part]
        mine = [row for row, _ in rows if first <= row.filed <= last]
        asked = check_events(mine, spec) if part == "check" else chosen(mine, spec)
        reading_repo.fix_part(
            store, spec.id, part, mine, questions if part == "first" else (), at=now
        )
        tell(f"{part}: {len(mine)} events fixed, {len(asked)} to be asked")
    return due


def asked_events(store: Store, spec: AnalystReadingSpec) -> list[ReadingEvent]:
    """Every event fixed so far that the exam asks about: the ones whose text is needed."""
    found = check_events(reading_repo.events(store, spec.id, "check"), spec)
    first = chosen(reading_repo.events(store, spec.id, "first"), spec)
    held = {event.event_id for event in first}
    small = chosen(reading_repo.events(store, spec.id, "first", "second"), spec, "small")
    if "second" not in reading_repo.fixed_parts(store, spec.id):
        small = []
    return [*found, *first, *(event for event in small if event.event_id not in held)]


# ── what the reading reads ──


def outcomes(
    store: Store, files: Files, spec: AnalystReadingSpec, events: Sequence[ReadingEvent]
) -> tuple[dict[int, Priced], Prices]:
    """Each event's outcomes on the closes held now, by its id."""
    until = closes_until(store)
    if until is None:
        raise ReplayRefusedError("no closes are held (obliskiq research replay read --load)")
    wanted = {event.cik: event for event in events}
    companies, _ = read_companies(files.submissions, sorted(wanted))
    companies = {cik: replace(held, sic=wanted[cik].sic) for cik, held in companies.items()}
    insiders = read_insiders(files.every("insiders"))
    prices = open_prices(store, files, companies, insiders, until=until)
    horizons = (spec.outcome.horizon_sessions, *spec.outcome.beside_sessions)
    found = {}
    for row in events:
        kind = next(kind for kind in spec.events.kinds if kind == row.kind)
        event = Event(kind, row.cik, row.filed, row.accession)
        found[row.event_id] = prices.priced(
            event, {}, horizons=horizons, wait=spec.outcome.gone_waits_sessions
        )
    return found, prices
