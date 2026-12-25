"""``obliskiq capital viability [--capital N]``: what real money could buy for an idea, and what the
trade would cost, at the managed book's size and at a ladder of others (MASTER_PLAN §5.15;
DECISIONS D216).

It reads the store and the configuration and records nothing. Every figure is
``capital/viability.py``'s, so what it says opens is what the live gate would let through at those
prices. The listings are the round examples of ``capital.viability.examples``.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import argparse
from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, TextIO

from ..capital.allocation import (
    THESIS_BOOK,
    LiveShares,
    first_live_shares,
    live_allocation,
    recorded_shares,
)
from ..capital.viability import IdeaSize, Viability, analyst_settings, example_listing
from ..config.schema import ObliskConfig
from ..config.schema_runtime import ViabilityExample
from ..decision.breakers import book_of, restated
from ..domain.orders import ExecutionMode
from ..engines.fx.rates import BaseRates
from ..engines.thesis.gate import Reason
from ..store import breakers as breaker_repo
from ..store import open_store
from ..store import orders as order_repo
from ..store.db import Store
from .spreads import add_spreads_command

if TYPE_CHECKING:
    from .app import Loaded

EXIT_OK = 0
EXIT_INVALID = 1
ONE = Decimal(1)
#: What the gate's reasons say here, in the owner's words.
WORDS = {
    Reason.TOO_SMALL: "too small to trade",
    Reason.ROUND_TRIP_COST: "too dear",
    Reason.COST_UNPRICED: "its cost cannot be worked out",
    Reason.NO_QUOTE: "no exchange rate is stored for its currency",
    Reason.NO_CAPITAL: "ideas get no capital",
}


def _positive(text: str) -> Decimal:
    try:
        value = Decimal(text.replace("_", ""))
    except InvalidOperation:
        value = Decimal(0)
    if not value.is_finite() or value <= 0:
        raise argparse.ArgumentTypeError(f"{text!r} is not an amount of money above zero")
    return value


def _managed(store: Store, settings: ObliskConfig, today: date) -> tuple[Decimal | None, str]:
    """The managed book's size: its last close, or the size it starts at."""
    change = order_repo.latest_mode_change(store)
    mode = settings.execution.modes.initial if change is None else change.to_mode
    closes = restated(
        store,
        settings,
        breaker_repo.readings(store, book_of(mode), as_of=today, closes_only=True),
    )
    if not isinstance(closes, str) and closes:
        return closes[-1].managed, f"your managed book on {closes[-1].as_of.isoformat()}"
    if settings.capital.mode == "cap" and settings.capital.cap_base is not None:
        return settings.capital.cap_base, "your managed book at its starting size"
    return None, "the managed book has no recorded value yet: give one with --capital"


def _outcome(idea: IdeaSize) -> str:
    """One idea in one listing, in plain words."""
    trip = idea.trip
    if trip is None:
        return (
            "buys no whole share"
            if idea.refusal is None or idea.refusal.code is Reason.TOO_SMALL
            else f"no: {WORDS[idea.refusal.code]}"
        )
    each_way, held = trip.share_when(converts=True), trip.share_when(converts=False)
    cost = "at an unknown cost" if each_way is None else f"costing {each_way:.1%}"
    if held is not None and held != each_way:
        cost += f" ({held:.1%} with its currency already held)"
    if idea.refusal is None:
        verdict = "yes"
    elif idea.refusal_held is None:
        verdict = "only with its currency already held"
    else:
        verdict = f"no, {WORDS[idea.refusal.code]}"
    shares = "1 share" if idea.quantity == ONE else f"{idea.quantity} shares"
    return f"{shares}, {cost}: {verdict}"


def _account(
    viability: Viability,
    capital: Decimal,
    live: LiveShares,
    examples: Sequence[ViabilityExample],
    *,
    every: bool,
) -> list[str]:
    """What an account of ``capital`` could open: a normal idea in each example, or an idea of
    every conviction."""
    found = [
        viability.ideas(
            capital, ExecutionMode.LIVE, live, example_listing(example), name=example.name
        )
        for example in examples
    ]
    width = max(len(example.name) for example in examples)
    lines: list[str] = []
    for level in range(len(found[0]) if every else 1):
        first = found[0][level]
        lines.append(f"  a {first.conviction.value} idea, {first.size:.2f}:")
        lines += [
            f"    {example.name:<{width}}  {_outcome(ideas[level])}"
            for example, ideas in zip(examples, found, strict=True)
        ]
    return lines


def _smallest(viability: Viability, live: LiveShares, example: ViabilityExample, base: str) -> str:
    listing = example_listing(example)
    each_way = viability.smallest_capital(live, listing)
    held = viability.smallest_capital(live, listing, held=True)
    if each_way is None and held is None:
        rate = viability.rate(listing.currency)
        return "not known: no exchange rate is stored" if rate is None else "none, at any size"
    words = "none" if each_way is None else f"{each_way} {base}"
    if held is not None and held != each_way:
        words += f", or {held} {base} with its currency already held"
    return words


def _viability(loaded: Loaded, out: TextIO) -> int:
    settings = loaded.config.settings
    base = settings.account.base_currency
    examples = settings.capital.viability.examples
    today = datetime.now(UTC).date()
    with open_store(settings, loaded.env.require_data_dir()) as store:
        named = loaded.args.capital
        capital, what = (
            (named, "the account you named")
            if named is not None
            else _managed(store, settings, today)
        )
        recorded = recorded_shares(store)
        live = first_live_shares(settings, recorded)
        rates = BaseRates(store, settings, as_of=today)
        readings = {e.currency: rates.reading(e.currency) for e in examples if e.currency != base}
        viability = Viability(settings, rate_to_base=rates.to_base, on=today)
        share = live_allocation(settings, ONE, live).thesis_book
        lines = [
            f"With real money, ideas get {share:.0%} of the account"
            + (" (their share before any record)" if THESIS_BOOK not in recorded else "")
            + f", split into {settings.thesis.max_positions} normal ideas. The smallest trade is "
            f"{settings.trading.min_trade.absolute_base or 0} {base}, and buying and selling may "
            f"cost at most {settings.thesis.max_round_trip_cost:.1%} of the position. The "
            "analyst's ideas also wait until a normal one costs at most "
            f"{settings.thesis.analyst_max_round_trip_cost:.1%} at the account's size.",
            *(f"{r.currency} rate: {r.reason}" for r in readings.values()),
            "",
        ]
        if capital is None:
            lines.append(what)
        else:
            lines.append(f"{capital:.2f} {base}, {what}:")
            lines += _account(viability, capital, live, examples, every=True)
        for size in settings.capital.viability.ladder:
            lines += ["", f"{size} {base}:"]
            lines += _account(viability, size, live, examples, every=False)
        width = max(len(example.name) for example in examples)
        strict = Viability(analyst_settings(settings), rate_to_base=rates.to_base, on=today)
        for title, judge in (
            ("The smallest account at which a normal idea opens:", viability),
            (
                "The smallest account whose normal idea costs at most "
                f"{settings.thesis.analyst_max_round_trip_cost:.1%} (the analyst's ideas need it "
                "in one of these):",
                strict,
            ),
        ):
            lines += ["", title]
            lines += [
                f"  {example.name:<{width}}  {_smallest(judge, live, example, base)}"
                for example in examples
            ]
        lines += [
            "",
            "Commissions are IBKR's published ones; spread and slippage are assumptions, except "
            "where an example names its spread. For a real idea the gate reads the spread in the "
            "quote when it can trust it (obliskiq capital spreads). The prices are examples, not "
            "today's.",
        ]
    for line in lines:
        print(line, file=out)
    return EXIT_OK


def add_viability_command(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    capital = commands.add_parser("capital", help="what an account of a given size can do")
    actions = capital.add_subparsers(dest="action", required=True, metavar="ACTION")
    viability = actions.add_parser(
        "viability", help="what real money could buy for an idea, and what the trade would cost"
    )
    viability.add_argument(
        "--capital",
        type=_positive,
        help="the size of account to look at, in the base currency (default: the managed book)",
    )
    viability.set_defaults(handler=_viability)
    add_spreads_command(actions)
