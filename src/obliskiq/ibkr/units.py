"""The one place that turns a price as IBKR quotes it into the currency, and a limit back
(DECISIONS D250).

IBKR quotes some listings in a fraction of their currency: London in pence, Tel Aviv in agorot. The
contract's rules say so (``priceMagnifier`` 100). The snapshot, the rules' price increments and an
order's limit are then in the fraction, while the trade, the cash and the position are in the
currency (docs/knowledge/ibkr-orders.md, "Prices in a hundredth of the currency"). Everything
outside ``ibkr/`` works in the currency:

* :meth:`PriceUnits.quotes` and :meth:`PriceUnits.rules` divide what is read, and
  :func:`as_quoted` multiplies an order's limit and stop just before they are sent;
* :func:`bars_divisor` tells from a quote which of the two units the daily bars came in, since
  nothing IBKR sends with them says it.

**A unit that cannot be read is never assumed.** A contract in a currency IBKR never quotes in a
fraction (``ibkr.price_units.fractions``) needs no reading. Any other is asked once per process;
when the rules cannot be read, or state a magnifier the configuration does not expect of its
currency, its quote is left out and its orders are refused.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import math
from collections.abc import Collection, Mapping
from decimal import Decimal
from typing import Any

from ..config.schema_ibkr import IbkrConfig
from ..logging_setup import get_logger
from .decode import decode_rules
from .errors import IbkrError, PriceUnitError
from .models import ContractRules, History, Quote
from .session import BrokerSession

log = get_logger("ibkr.units")

RULES_PATH = "iserver/contract/rules"

#: The magnifier of a contract quoted in its own currency.
WHOLE = 1


def in_currency(value: float | None, magnifier: int) -> float | None:
    """``value`` as IBKR quotes it, in the currency; exact in decimal, so a tick stays a tick."""
    if value is None or magnifier == WHOLE:
        return value
    return float(Decimal(repr(value)) / magnifier)


def as_quoted(price: Decimal, magnifier: int) -> Decimal:
    """A limit or a stop in the currency, as IBKR takes it."""
    return price * magnifier


def quote_in_currency(quote: Quote, magnifier: int) -> Quote:
    if magnifier == WHOLE:
        return quote
    return quote.model_copy(
        update={
            "last": in_currency(quote.last, magnifier),
            "bid": in_currency(quote.bid, magnifier),
            "ask": in_currency(quote.ask, magnifier),
            "price_magnifier": magnifier,
        }
    )


def rules_in_currency(rules: ContractRules, magnifier: int) -> ContractRules:
    if magnifier == WHOLE:
        return rules
    return rules.model_copy(
        update={
            "increment_rules": tuple(
                rule.model_copy(
                    update={
                        "lower_edge": in_currency(rule.lower_edge, magnifier),
                        "increment": in_currency(rule.increment, magnifier),
                    }
                )
                for rule in rules.increment_rules
            )
        }
    )


def bars_in_currency(history: History, divisor: int) -> History:
    if divisor == WHOLE:
        return history
    return history.model_copy(
        update={
            "bars": tuple(
                bar.model_copy(
                    update={
                        name: in_currency(getattr(bar, name), divisor)
                        for name in ("open", "high", "low", "close")
                    }
                )
                for bar in history.bars
            )
        }
    )


def bars_divisor(level: float, close: float, magnifier: int) -> int | None:
    """What the bars of a contract with ``magnifier`` are divided by to be in its currency, from a
    quote's ``level`` as IBKR sends it and the last daily ``close``: 1 when the quote is about
    ``magnifier`` times the close (the bars are in the currency), ``magnifier`` when the two are
    about the same. Each reading has a quarter of the distance between them on either side; outside
    both, ``None``."""
    if level <= 0 or close <= 0:
        return None
    near = math.sqrt(math.sqrt(magnifier))
    ratio = level / close
    if magnifier / near < ratio < magnifier * near:
        return WHOLE
    if 1 / near < ratio < near:
        return magnifier
    return None


class PriceUnits:
    """The unit IBKR quotes each contract in, read from its rules once."""

    def __init__(self, session: BrokerSession, ibkr: IbkrConfig) -> None:
        self._session = session
        self._fractions: Mapping[str, int] = ibkr.price_units.fractions
        self._magnifiers: dict[int, int] = {}
        self._currencies: dict[int, str] = {}

    def know(self, conid: int, currency: str) -> None:
        """``conid`` trades in ``currency``: what its caller already holds of it. A currency IBKR
        quotes in no fraction settles its unit without asking."""
        self._currencies[conid] = currency
        if currency not in self._fractions:
            self._magnifiers[conid] = WHOLE

    def know_whole(self, conids: Collection[int]) -> None:
        """Contracts quoted in their own unit by what they are: the currency pairs."""
        self._magnifiers |= dict.fromkeys(conids, WHOLE)

    async def rules(
        self, conid: int, *, exchange: str | None = None, is_buy: bool = True
    ) -> ContractRules:
        """The contract's trading rules, its price increments in the currency. Raises
        :class:`PriceUnitError` when they state a unit the configuration does not expect."""
        body: dict[str, Any] = {"conid": int(conid), "isBuy": is_buy}
        if exchange:
            body["exchange"] = exchange
        answer = await self._session.request("POST", RULES_PATH, json_body=body)
        found = decode_rules(int(conid), is_buy, answer)
        magnifier = self._stated(found)
        if magnifier is None:
            return found
        self._magnifiers[found.conid] = magnifier
        return rules_in_currency(found, magnifier)

    def _stated(self, rules: ContractRules) -> int | None:
        """The unit ``rules`` state; ``None`` when they state nothing at all."""
        stated = rules.price_magnifier
        currency = self._currencies.get(rules.conid)
        if stated is None or stated == WHOLE:
            return None if stated is None and not rules.increment_rules else WHOLE
        expected = (
            set(self._fractions.values()) if currency is None else {self._fractions.get(currency)}
        )
        if stated not in expected:
            raise PriceUnitError(
                f"IBKR quotes conid {rules.conid} in 1/{stated} of "
                f"{currency or 'its currency'}, a unit the bot does not know"
            )
        return stated

    async def magnifier(self, conid: int) -> int:
        """How many of IBKR's quoted units make one of the contract's currency. Raises when it
        cannot be read."""
        known = self._magnifiers.get(conid)
        if known is None:
            await self.rules(conid)
            known = self._magnifiers.get(conid)
        if known is None:
            raise PriceUnitError(f"IBKR's rules do not say the unit conid {conid} is quoted in")
        return known

    async def quotes(
        self, quotes: Mapping[int, Quote], *, as_quoted: Collection[int] = ()
    ) -> dict[int, Quote]:
        """``quotes`` in their currencies, but for the conids of ``as_quoted``. One whose unit
        cannot be read is left out: without its unit it is no price."""
        found: dict[int, Quote] = {}
        for conid, quote in quotes.items():
            if conid in as_quoted:
                found[conid] = quote
                continue
            try:
                found[conid] = quote_in_currency(quote, await self.magnifier(conid))
            except IbkrError as exc:
                log.warning(
                    "a quote without its unit is left out",
                    extra={"conid": conid, "error": self._session.redact(str(exc))},
                )
        return found
