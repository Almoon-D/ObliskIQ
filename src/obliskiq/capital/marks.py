"""Marks from the store: what one unit was worth in the base currency on a day, by the closes the
collectors stored and the rates recorded. The scoreboard grades on them, H13's record is valued on
them and the loss brake reads the ideas on them.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from ..config.schema import ObliskConfig
from ..domain.market import Bar
from ..store import fx as fx_repo
from ..store import repos
from ..store import thesis_options as link_repo
from ..store.db import Store


class StoreMarks:
    """Closes in the base currency from the collected bars and the ledger's rates: the last close
    on or before a day, and the rate on or before that close, each at most ``max_age_days`` old."""

    def __init__(self, store: Store, *, base: str, max_age_days: int, as_of: date) -> None:
        self._store = store
        self._base = base
        self._age = timedelta(days=max_age_days)
        self._as_of = as_of
        self._currency: dict[int, str | None] = {}
        self._rates: dict[tuple[str, date], Decimal | None] = {}
        self._read: dict[int, tuple[date, list[date], tuple[Bar, ...]]] = {}

    def currency(self, conid: int) -> str | None:
        if conid not in self._currency:
            found = repos.get_instrument(self._store, conid, as_of=self._as_of)
            option = None if found is not None else link_repo.held_terms(self._store, conid)
            described = found or option
            self._currency[conid] = None if described is None else described.currency
        return self._currency[conid]

    def rate(self, currency: str, on: date) -> Decimal | None:
        if currency == self._base:
            return Decimal(1)
        if (currency, on) not in self._rates:
            found = fx_repo.rate_on_or_before(self._store, currency, on)
            self._rates[currency, on] = (
                None if found is None or on - found.on > self._age else found.rate_to_base
            )
        return self._rates[currency, on]

    def read_from(self, conid: int, since: date) -> None:
        """Read ``conid``'s closes for every day from ``since`` at once, for a caller that asks
        for many of them; the answers are the same."""
        first = since - self._age
        bars = repos.bar_series(self._store, conid, as_of=self._as_of, since=first)
        self._read[conid] = (since, [bar.session_date for bar in bars], bars)

    def _last_bar(self, conid: int, on: date) -> Bar | None:
        held = self._read.get(conid)
        if held is not None and on >= held[0]:
            _, days, bars = held
            place = bisect_right(days, on)
            return bars[place - 1] if place else None
        found = repos.bar_series(self._store, conid, as_of=on, limit=1)
        return found[-1] if found else None

    def price(self, conid: int, on: date) -> Decimal | None:
        if on > self._as_of:
            return None
        bar = self._last_bar(conid, on)
        currency = self.currency(conid)
        if bar is None or currency is None or on - bar.session_date > self._age:
            return None
        fx = self.rate(currency, bar.session_date)
        return None if fx is None else Decimal(str(bar.close)) * fx

    def mark(self, conid: int, on: date) -> float | None:
        found = self.price(conid, on)
        return None if found is None else float(found)


def store_marks(store: Store, settings: ObliskConfig, *, as_of: date) -> StoreMarks:
    """The marks a report reads: at most ``scoreboard.max_mark_age_days`` old."""
    return StoreMarks(
        store,
        base=settings.account.base_currency,
        max_age_days=settings.scoreboard.max_mark_age_days,
        as_of=as_of,
    )


@dataclass(frozen=True, slots=True)
class LastPrice:
    """The newest price the store holds of one security, in its own currency and by the unit its
    price is quoted in (its multiplier is not applied)."""

    price: Decimal
    on: date


def last_price(
    store: Store, settings: ObliskConfig, conid: int, *, as_of: date
) -> LastPrice | None:
    """What ``conid`` was last worth: its newest close, or for an option the middle of its newest
    collected chain; ``None`` when neither is at most ``scoreboard.max_mark_age_days`` old."""
    oldest = as_of - timedelta(days=settings.scoreboard.max_mark_age_days)
    bars = repos.bar_series(store, conid, as_of=as_of, since=oldest, limit=1)
    if bars:
        return LastPrice(Decimal(str(bars[-1].close)), bars[-1].session_date)
    option = link_repo.held_terms(store, conid)
    if option is None:
        return None
    for row in repos.chain_rows(store, as_of=as_of, underlying_conid=option.underlying_conid):
        if row.option_conid == conid and row.snapshot_date >= oldest and row.bid and row.ask:
            middle = (Decimal(str(row.bid)) + Decimal(str(row.ask))) / 2
            return LastPrice(middle, row.snapshot_date)
    return None
