"""Yahoo's prices in the currency a share is traded in (DECISIONS D250).

Yahoo quotes London in pence and Tel Aviv in agorot and says so with a code of its own (``GBp``,
``ILA``: ``research.data.yahoo.fractions``). :func:`in_currency` divides them before anything keeps
them, and refuses an answer in another currency than the one the share is held in.

Some of those histories switch to the whole currency for days or months and back (six of the 352
names read on 2027-01-01 did in a year: docs/knowledge/research-sources.md), a hundredfold move
nobody made. A session that far from the rest is left out, never rescaled; an answer that does not
show which unit is the right one is refused, and the next one, longer, may.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date

from ...config.schema_research import YahooFraction
from ...errors import DataSourceError
from ...research.data import YahooBar
from .parse import as_quoted


class UnclearUnitError(DataSourceError):
    """Yahoo's answer does not say, or contradicts, the unit its prices are in."""


def fraction_of(
    unit: str | None, *, symbol: str, currency: str, fractions: Mapping[str, YahooFraction]
) -> int:
    """How many of the units Yahoo quotes ``symbol`` in make one of ``currency``, the one the share
    is traded in."""
    if unit is None:
        if any(fraction.currency == currency for fraction in fractions.values()):
            raise UnclearUnitError(f"Yahoo does not say the unit it quotes {symbol} in")
        return 1
    fraction = fractions.get(unit)
    quoted = unit if fraction is None else fraction.currency
    if quoted != currency:
        raise UnclearUnitError(f"Yahoo quotes {symbol} in {unit}, and it is held as {currency}")
    return 1 if fraction is None else fraction.per_unit


def in_currency(
    answer: Sequence[YahooBar], per_unit: int, *, symbol: str, held: tuple[date, float] | None
) -> list[YahooBar]:
    """``answer`` in the currency, ``per_unit`` of Yahoo's unit to one of it. ``held``: the newest
    session stored and its close, where the answer starts."""
    if per_unit == 1 or not answer:
        return list(answer)
    far = math.sqrt(per_unit)
    if held is None:
        level = statistics.median(bar.close for bar in answer)
    else:
        session, close = held
        quoted = {bar.session: bar for bar in as_quoted(answer)}.get(session)
        if quoted is None or not 1 / far < quoted.close / per_unit / close < far:
            served = "nothing" if quoted is None else f"{quoted.close / per_unit:g}"
            raise UnclearUnitError(
                f"Yahoo serves {served} for {symbol} on {session}, where {close:g} is held: "
                "its unit has changed"
            )
        level = next(bar.close for bar in answer if bar.session == session)
    kept = [
        replace(
            bar,
            close=bar.close / per_unit,
            adj_close=bar.adj_close / per_unit,
            dividend=bar.dividend / per_unit,
        )
        for bar in answer
        if 1 / far < bar.close / level < far
    ]
    if held is None and 2 * len(kept) <= len(answer):
        raise UnclearUnitError(f"Yahoo's history for {symbol} mixes two units, neither the rule")
    return kept
