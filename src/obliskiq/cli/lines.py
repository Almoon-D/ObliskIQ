"""``obliskiq universe lines [<symbol>]``: where a company with a line in New York or Europe can be
bought, and what each line costs (DECISIONS D244, D250).

With a symbol (the SEC's ticker, ``TSM``, or Yahoo's of another line, ``2330.TW``) it prints every
line of the company: its premium over the home share, what it costs to buy and sell a position of
``--usd`` (the stock screen's, by default), the line that costs least, and why a home share is not
bought. Without one it prints a row a company. It reads the store the collectors filled, writes
nothing and opens no connection.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import argparse
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Final, TextIO

from ..config.schema import ObliskConfig
from ..data.stocks.abroad import shares_abroad
from ..data.stocks.receipts import Receipt, receipt, receipts
from ..grid.stock_lines import LineCost, LinePricer, StockLine
from ..grid.stock_screen import USD
from ..store import open_store
from ..store import stocks as stocks_repo
from ..store.db import Store
from ..store.stocks import HeldBar
from ..util.timeutil import utc_now

if TYPE_CHECKING:
    from .app import Loaded

EXIT_OK: Final = 0
EXIT_INVALID: Final = 1
UNREAD: Final = "n/a"
NONE: Final = "-"


def _amount(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation:
        value = Decimal(0)
    if not value.is_finite() or value <= 0:
        raise argparse.ArgumentTypeError("an amount above zero, such as 1500")
    return value


@dataclass(frozen=True, slots=True)
class _Priced:
    """One line of a company: its cost, or why it is not bought or cannot be priced."""

    symbol: str
    line: StockLine | None
    cost: LineCost | None
    closed: str


class _Lines:
    def __init__(self, store: Store, settings: ObliskConfig, *, as_of: date, usd: Decimal) -> None:
        self._store = store
        self._settings = settings
        self._as_of = as_of
        self._usd = usd
        self.pricer = LinePricer(store, settings, as_of=as_of)
        snapshot = stocks_repo.snapshot_as_of(store, as_of=as_of)
        listed = () if snapshot is None else stocks_repo.listed(store, snapshot)
        self._listed = {listing.ticker: listing for listing in listed}
        self._abroad = shares_abroad(store, settings, as_of=as_of)

        self._lines: dict[str, list[Receipt]] = {}
        for line in receipts(store, settings, as_of=as_of).values():
            self._lines.setdefault(line.accounts, []).append(line)

    def companies(self) -> list[Receipt]:
        """Each company by its first line."""
        return [lines[0] for lines in self._lines.values()]

    def company(self, symbol: str) -> Receipt | None:
        """The company ``symbol`` is a line or the home share of, by its first line."""
        named = receipt(self._settings, symbol)
        lines = self._lines.get(symbol if named is None else named.accounts)
        return None if lines is None else lines[0]

    def name(self, company: Receipt) -> str:
        if company.listed is not None:
            return company.listed.name
        listing = self._listed.get(company.ticker)
        return company.ticker if listing is None else listing.name

    def _away(self, line: Receipt, traded: Decimal) -> _Priced:
        """A line away from home: in Europe, or in New York."""
        if line.listed is not None:
            share = self._abroad.get(line.ticker)
            if share is None:
                return _Priced(line.ticker, None, None, "no fund's holdings file names its company")
            lot = self._settings.venues[share.venue].board_lot or 1
            return self._priced(
                line.ticker, share.venue, line.quoted, line.country, lot, traded, receipt=True
            )
        listing = self._listed.get(line.ticker)
        if listing is None:
            return _Priced(line.ticker, None, None, "it is not on the SEC's newest list")
        return self._priced(line.ticker, listing.venue, USD, line.country, 1, traded, receipt=True)

    def of(self, company: Receipt) -> list[_Priced]:
        """Every line away from home, then the home share where there is one."""
        traded = self._traded(company)
        found = [self._away(line, traded) for line in self._lines[company.accounts]]
        if company.home is None:
            return found
        share = self._abroad.get(company.home)
        if company.home_closed is not None:
            found.append(_Priced(company.home, None, None, company.home_closed))
        elif share is None:
            why = "no fund's holdings file names it, or its board lot is not held"
            found.append(_Priced(company.home, None, None, why))
        else:
            lot = share.lot or self._settings.venues[share.venue].board_lot or 1
            found.append(
                self._priced(share.symbol, share.venue, share.currency, share.country, lot, traded)
            )
        return found

    def _bars(self, symbol: str) -> Sequence[HeldBar]:
        sessions = self._settings.thesis.liquidity.sessions
        return stocks_repo.bars_of(self._store, symbol, as_of=self._as_of)[-sessions:]

    def _traded(self, company: Receipt) -> Decimal:
        """What the company's lines trade a day together, in USD, the closed ones included."""
        lines = [(line.ticker, line.quoted) for line in self._lines[company.accounts]]
        if company.home is not None:
            lines.append((company.home, company.currency))
        total = Decimal(0)
        for symbol, currency in lines:
            rate, traded = self.pricer.exchange(currency, USD), daily_value(self._bars(symbol))
            if rate is not None and traded is not None:
                total += traded * rate
        return total

    def _priced(
        self,
        symbol: str,
        venue: str,
        currency: str,
        country: str,
        lot: int,
        company_traded: Decimal,
        *,
        receipt: bool = False,
    ) -> _Priced:
        bars = self._bars(symbol)
        rate = self.pricer.exchange(USD, currency)
        if not bars or rate is None:
            why = "no close of it is held" if not bars else f"no rate of {currency} is held"
            return _Priced(symbol, None, None, why)
        line = StockLine(
            symbol=symbol,
            venue=venue,
            currency=currency,
            country=country,
            lot=lot,
            close=Decimal(repr(bars[-1].close)),
            daily_value=daily_value(bars),
            company_daily_value=company_traded * rate,
            receipt=receipt,
        )
        return _Priced(symbol, line, self.pricer.cost(line, self._usd * rate), "")


def daily_value(bars: Sequence[HeldBar]) -> Decimal | None:
    """The average these sessions traded, in the share's currency; ``None`` without a volume."""
    traded = [bar.close * bar.volume for bar in bars if bar.volume is not None]
    return Decimal(repr(sum(traded) / len(traded))) if traded else None


def _cheapest(lines: Sequence[_Priced]) -> _Priced | None:
    priced = [
        (line.cost.share, line)
        for line in lines
        if line.cost is not None and line.cost.share is not None
    ]
    return min(priced, key=lambda pair: pair[0])[1] if priced else None


def _words(line: _Priced, pricer: LinePricer) -> list[str]:
    if line.line is None or line.cost is None:
        return [f"  {line.symbol}: not bought: {line.closed}"]
    held, cost = line.line, line.cost
    lot = f", in lots of {held.lot}" if held.lot > 1 else ""
    found = [
        f"  {held.symbol} on {held.venue} at {float(held.close):g} {held.currency}{lot}: "
        + (
            f"no cost: {cost.missing}"
            if cost.share is None
            else f"{cost.units:g} units cost {cost.share:.2%} to buy and sell"
        )
    ]
    premium = pricer.premiums.of(held.symbol) if held.receipt else None
    if premium is not None:
        counted = "" if cost.kept.share in (None, 1) else " (counted: part of it is expected to go)"
        found.append(f"    {premium.words}{counted}")
    return found


def company_lines(lines: _Lines, company: Receipt) -> list[str]:
    found = lines.of(company)
    words = [f"{lines.name(company)} ({company.country}):"]
    for line in found:
        words += _words(line, lines.pricer)
    best = _cheapest(found)
    words.append(
        "  none can be priced" if best is None else f"  the cheapest to hold: {best.symbol}"
    )
    return words


def _row(lines: _Lines, company: Receipt) -> str:
    found = lines.of(company)
    best = _cheapest(found)
    premium = lines.pricer.premiums.of(company.ticker)
    gap = UNREAD if premium is None or premium.value is None else f"{premium.value:+.1%}"
    if company.home is None:
        gap = NONE
    cost = UNREAD if best is None or best.cost is None else f"{best.cost.share:.2%}"
    return (
        f"  {company.country}  {company.ticker:<7} {company.home or NONE:<13} {gap:>7} "
        f"{cost:>7}  {NONE if best is None else best.symbol}"
    )


def _universe_lines(loaded: Loaded, out: TextIO) -> int:
    settings = loaded.config.settings
    data_dir = loaded.env.data_dir
    if data_dir is None or not (data_dir / settings.paths.database).exists():
        print("refused: no store to read the lines from", file=out)
        return EXIT_INVALID
    as_of = loaded.args.as_of or utc_now().date()
    usd = loaded.args.usd or settings.sources.stocks.screen.position_usd
    with open_store(settings, data_dir) as store:
        lines = _Lines(store, settings, as_of=as_of, usd=usd)
        if loaded.args.symbol is None:
            print(f"companies with a line away from home, {usd:g} USD on {as_of}:", file=out)
            print("      line    home          premium    cost  cheapest", file=out)
            for company in lines.companies():
                print(_row(lines, company), file=out)
            return EXIT_OK
        symbol = loaded.args.symbol.strip().upper()
        found = lines.company(symbol)
        if found is None:
            print(
                f"refused: {symbol} is no line in New York or Europe, nor the home share of one "
                "(sources.stocks.receipts)",
                file=out,
            )
            return EXIT_INVALID
        print(f"a position of {usd:g} USD on {as_of}:", file=out)
        for line in company_lines(lines, found):
            print(line, file=out)
    return EXIT_OK


def add_lines_command(actions: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    command = actions.add_parser(
        "lines",
        help="where a company with a line away from home can be bought, and each line's cost",
    )
    command.add_argument(
        "symbol", nargs="?", help="a line (TSM in New York, HY9H.F) or the home share (2330.TW)"
    )
    command.add_argument("--usd", type=_amount, help="the position, in USD (default: the screen's)")
    command.add_argument("--as-of", type=date.fromisoformat, help="what was known on a past day")
    command.set_defaults(handler=_universe_lines)
