"""The shares listed outside the SEC's exchanges that the stock screen reads (DECISIONS D241).

They are the equity lines of the newest holdings files of the universe's funds
(``data/candidates.py`` downloads them) whose exchange is one of ``stocks.abroad.exchanges``, each
under the symbol Yahoo gives it (``7203.T``). A line whose sector, country, currency or venue is not
mapped is left out, and so is one in a currency the bot cannot pay in (not the base, nor in a pair
of ``execution.currency``) and, on an exchange where each share has its own board lot
(``stocks.lots``; DECISIONS D244), one whose lot is not held. With them come the lines in Europe of
companies whose home share the bot cannot buy (``stocks.receipts``; DECISIONS D250), by the sector
the files give the company. Nothing here reaches the network or the broker.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import re
from collections.abc import Iterable
from datetime import date

from ...config.schema import ObliskConfig
from ...domain.stocks import StockAbroad
from ...store import stocks as stocks_repo
from ...store import universe as universe_repo
from ...store.db import Store
from ...util.yahoo import yahoo_symbol
from .receipts import receipts


def normalised_name(name: str, noise: Iterable[str]) -> str:
    """The company's name without punctuation and the configured noise words."""
    dropped = set(noise)
    words = re.sub(r"[^A-Z0-9 ]", " ", name.upper()).split()
    kept = [word for word in words if word not in dropped]
    return " ".join(kept or words)


def shares_abroad(store: Store, settings: ObliskConfig, *, as_of: date) -> dict[str, StockAbroad]:
    """Every share abroad by its Yahoo symbol, as the files held by the end of ``as_of`` name it."""
    covered = set(settings.sources.stocks.abroad.exchanges)
    yahoo = settings.research.data.yahoo
    pairs = settings.execution.currency.pairs
    payable = {settings.account.base_currency, *(pair.quote for pair in pairs)}
    lots = stocks_repo.board_lots(store, as_of=as_of)
    found: dict[str, StockAbroad] = {}
    for line in universe_repo.candidate_holdings(store, as_of=as_of):
        exchange = line.ibkr_exchange
        if exchange not in covered or line.currency not in payable or line.candidate_key is None:
            continue
        if line.sector is None or line.country is None:
            continue
        venue = settings.ibkr_exchanges[exchange].venue
        symbol = yahoo_symbol(line.ticker, exchange, yahoo.suffixes, yahoo.digits)
        # A line in a second currency of its venue is another contract than the one quoted.
        if symbol is None or line.currency != settings.venues[venue].currencies[0]:
            continue
        lot = lots.get((exchange, line.ticker))
        if lot is None and exchange in settings.sources.stocks.lots:
            continue
        found.setdefault(
            symbol,
            StockAbroad(
                symbol=symbol,
                ticker=line.ticker,
                exchange=exchange,
                venue=venue,
                currency=line.currency,
                name=line.name,
                company=line.candidate_key,
                sector=line.sector,
                country=line.country,
                lot=None if lot is None else lot.lot,
                isin=None if lot is None else lot.isin,
            ),
        )
    for symbol, away in receipts(store, settings, as_of=as_of).items():
        if away.listed is None or away.sector is None or away.quoted not in payable:
            continue
        found[symbol] = StockAbroad(
            symbol=symbol,
            ticker=away.listed.symbol,
            exchange=away.listed.exchange,
            venue=settings.ibkr_exchanges[away.listed.exchange].venue,
            currency=away.quoted,
            name=away.listed.name,
            company=away.accounts,
            sector=away.sector,
            country=away.country,
        )
    return found
