"""The shares listed abroad and their annual accounts (``stocks_abroad``; DECISIONS D241, D244).

A run downloads the funds' holdings files that are due (``data/candidates.py``), which say what is
listed abroad (``abroad.py``), and the lists of board lots that are (``lots.py``; one that cannot
be read leaves the lots held). It then reads the accounts of at most
``stocks.abroad.accounts_per_run`` of those names and of the companies with a line in New York
(``receipts.py``), never read first, then those last read ``refresh_days`` ago or more: one Yahoo
request each, stored as read (``stock_accounts``). A name with no accounts is ``unresolved`` until
its next turn. Once the names that were refused or answered nothing exceed ``stocks.bars.
max_empty_share`` of the run, the run stops as ``throttled`` and nothing is recorded about them, so
the next run asks for them again.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import asyncio
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Final

from ...config.schema import ObliskConfig
from ...domain.stocks import StockAccount
from ...errors import DataSourceError
from ...research.data import YahooJson
from ...store import sources as source_repo
from ...store import stocks as stocks_repo
from ...store.worker import StoreWorker
from ..candidates import CandidateCollector, Fetch
from ..market.plumbing import Collection, Sleep, failure_text
from .abroad import shares_abroad
from .bars import THROTTLED, UNRESOLVED, read_order
from .lots import parse_lots
from .receipts import receipts

SOURCE: Final = "stocks_abroad"
#: A name's target in the source's bookkeeping (``source_targets``).
TARGET_PREFIX: Final = "accounts:"
LOTS_PREFIX: Final = "lots:"


def parse_accounts(
    body: Any, *, symbol: str, series: Mapping[str, str], known_at: datetime
) -> list[StockAccount]:
    """The values of Yahoo's answer for ``symbol``, each under the input its series is configured
    as; an answer of another shape is refused, an empty one gives none."""
    inputs = {name: account for account, name in series.items()}
    found = []
    try:
        for result in body["timeseries"]["result"] or []:
            name = result["meta"]["type"][0]
            for point in result.get(name) or []:
                if point is None or name not in inputs:  # Yahoo leaves a year it lacks null
                    continue
                found.append(
                    StockAccount(
                        symbol=symbol,
                        input=inputs[name],
                        period_end=date.fromisoformat(point["asOfDate"]),
                        currency=point["currencyCode"],
                        value=float(point["reportedValue"]["raw"]),
                        known_at=known_at,
                    )
                )
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise DataSourceError(f"{symbol}: Yahoo's accounts are not as expected: {exc!r}") from exc
    return found


class AbroadCollector:
    """Refreshes what is listed abroad and reads the accounts of the names whose turn it is."""

    def __init__(
        self,
        settings: ObliskConfig,
        *,
        holdings: CandidateCollector,
        fetch: YahooJson,
        download: Fetch,
        worker: StoreWorker,
        sleep: Sleep,
        now: Callable[[], datetime],
    ) -> None:
        self._settings = settings
        self._config = settings.sources.stocks.abroad
        self._bars = settings.sources.stocks.bars
        self._holdings = holdings
        self._fetch = fetch
        self._download = download
        self._worker = worker
        self._sleep = sleep
        self._now = now

    async def run(self, *, dry_run: bool = False, force: bool = False) -> Collection:
        collection = Collection(SOURCE)
        await self._holdings.refresh(collection, dry_run=dry_run, force=force)
        now = self._now()
        await self._lots(collection, now, dry_run=dry_run, force=force)
        abroad = await self._worker.run(shares_abroad, self._settings, as_of=now.date())
        named = await self._worker.run(receipts, self._settings, as_of=now.date())
        # A line elsewhere is read on its company's accounts, at home.
        companies = set(abroad) - set(named)
        companies |= {line.accounts for line in named.values() if line.sector}
        attempted = await self._worker.run(source_repo.target_attempts, SOURCE, TARGET_PREFIX)
        fresh = now - timedelta(days=self._config.refresh_days)
        due = [s for s in sorted(companies) if s not in attempted or attempted[s] <= fresh]
        chosen = read_order(due, attempted, self._config.accounts_per_run)
        refused: dict[str, str] = {}
        empty: list[str] = []
        most = self._bars.max_empty_share * len(chosen)
        for symbol in chosen:
            try:
                accounts = await self._read(symbol, now)
            except Exception as exc:  # one name never stops the others
                refused[symbol] = failure_text(exc)
            else:
                if accounts:
                    saved = (
                        len(accounts)
                        if dry_run
                        else await self._worker.run(stocks_repo.save_accounts, accounts)
                    )
                    collection.succeeded(symbol, saved)
                    if not dry_run:
                        await self._record(symbol, now, rows=saved, detail=None)
                else:
                    empty.append(symbol)
            if len(refused) + len(empty) > most:
                last = next(reversed(refused.values()), "empty answers")
                collection.run_failure = (
                    f"{THROTTLED}: {len(refused)} names refused and {len(empty)} empty, above "
                    f"{self._bars.max_empty_share:.0%} of {len(chosen)} ({last}); nothing is "
                    "recorded about them"
                )
                break
            await self._sleep(self._bars.request_spacing_seconds)
        else:
            for symbol, why in refused.items():
                collection.failed(symbol, why)
            for symbol in empty:
                reason = f"{UNRESOLVED}: Yahoo holds no accounts of it"
                collection.succeeded(symbol, 0, degraded=True, reason=reason, status=UNRESOLVED)
                if not dry_run:
                    await self._record(symbol, now, rows=0, detail=reason, ok=False)
        collection.notes |= {"abroad": len(companies), "asked": len(chosen), "empty": len(empty)}
        return collection

    async def _lots(
        self, collection: Collection, now: datetime, *, dry_run: bool, force: bool
    ) -> None:
        """Read each exchange's list of board lots last read ``refresh_days`` ago or more."""
        attempted = await self._worker.run(source_repo.target_attempts, SOURCE, LOTS_PREFIX)
        for exchange, config in sorted(self._settings.sources.stocks.lots.items()):
            last = attempted.get(exchange)
            if not force and last is not None and last > now - timedelta(days=config.refresh_days):
                continue
            target = f"{LOTS_PREFIX}{exchange}"
            try:
                contents = [await self._download(url) for url in config.urls]
                found = await asyncio.to_thread(
                    parse_lots, contents, config, exchange=exchange, known_at=now
                )
            except DataSourceError as exc:
                collection.failed(target, failure_text(exc))
                continue
            if dry_run:
                collection.succeeded(target, len(found))
                continue
            saved = await self._worker.run(stocks_repo.save_board_lots, found)
            collection.succeeded(target, saved)
            await self._worker.run(
                source_repo.record_target, SOURCE, target, at=now, ok=True, rows=saved, detail=None
            )

    async def _read(self, symbol: str, now: datetime) -> list[StockAccount]:
        start = datetime.combine(
            now.date() - timedelta(days=self._config.accounts_days), time(), UTC
        )
        body = await asyncio.to_thread(
            self._fetch,
            self._config.accounts_url_template.format(symbol=symbol),
            {
                "symbol": symbol,
                "type": ",".join(self._config.inputs.values()),
                "period1": str(int(start.timestamp())),
                "period2": str(int(now.timestamp())),
            },
        )
        return parse_accounts(body, symbol=symbol, series=self._config.inputs, known_at=now)

    async def _record(
        self, symbol: str, now: datetime, *, rows: int, detail: str | None, ok: bool = True
    ) -> None:
        await self._worker.run(
            source_repo.record_target,
            SOURCE,
            f"{TARGET_PREFIX}{symbol}",
            at=now,
            ok=ok,
            rows=rows,
            detail=detail,
        )
