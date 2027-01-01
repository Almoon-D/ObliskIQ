"""The lines in New York of companies from markets where the bot buys few or no home shares
(``stocks.receipts``; DECISIONS D242): depositary receipts, and shares listed there alone.

The configuration names each line's home share and how many of them one unit stands for; the newest
holdings files of the universe's funds say its sector, under the home share's ticker or its own.
A line no fund holds has none, and the stock screen then does not rank it with the others.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from ...config.schema import ObliskConfig
from ...store import universe as universe_repo
from ...store.db import Store


@dataclass(frozen=True, slots=True)
class Receipt:
    """One line in New York, by its SEC ticker."""

    ticker: str
    #: The company's country, and the currency its home share is quoted in.
    country: str
    currency: str
    #: Yahoo's symbol of the home share (``None``: none is listed), and how many one unit is.
    home: str | None
    shares: Decimal
    #: Why the bot does not buy the home share; ``None`` where it does.
    home_closed: str | None
    sector: str | None = None

    @property
    def accounts(self) -> str:
        """Yahoo's symbol the company's annual accounts are read under."""
        return self.home or self.ticker


def receipt(settings: ObliskConfig, ticker: str) -> Receipt | None:
    """The line ``ticker`` as configured, without its sector; ``None`` for any other name. A
    share class is the SEC's (``PBR-A``) or IBKR's (``PBR A``)."""
    name = ticker.replace(" ", "-")
    for country, market in settings.sources.stocks.receipts.countries.items():
        line = market.lines.get(name)
        if line is not None:
            return Receipt(
                name, country, market.currency, line.home, line.shares, market.home_closed
            )
    return None


def home_shares(settings: ObliskConfig, tickers: Iterable[str]) -> set[str]:
    """Yahoo's symbol of the home share of each of ``tickers`` that has one."""
    lines = (receipt(settings, ticker) for ticker in tickers)
    return {line.home for line in lines if line is not None and line.home is not None}


def _is_ticker(ticker: str, code: str) -> bool:
    """Whether a fund's ``ticker`` is the exchange's ``code``, which Yahoo may pad with zeros."""
    return ticker.zfill(len(code)) == code if ticker.isdigit() else ticker == code


def receipts(store: Store, settings: ObliskConfig, *, as_of: date) -> dict[str, Receipt]:
    """Every line configured, by its ticker, with the sector the files held by the end of
    ``as_of`` give it."""
    countries = settings.sources.stocks.receipts.countries
    sectors: dict[str, dict[str, str]] = {country: {} for country in countries}
    for holding in universe_repo.candidate_holdings(store, as_of=as_of):
        if holding.country in sectors and holding.sector is not None:
            sectors[holding.country].setdefault(holding.ticker, holding.sector)
    found = {}
    for country, market in countries.items():
        for ticker, line in market.lines.items():
            code = ticker if line.home is None else line.home.rpartition(".")[0]
            sector = sectors[country].get(ticker) or next(
                (held for name, held in sectors[country].items() if _is_ticker(name, code)), None
            )
            closed = market.home_closed
            found[ticker] = Receipt(
                ticker, country, market.currency, line.home, line.shares, closed, sector
            )
    return found
