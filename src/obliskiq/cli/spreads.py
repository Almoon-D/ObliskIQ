"""``obliskiq capital spreads [SYMBOL ...]``: the spread each tradable instrument of the universe
shows now, as the cost gate of real money reads it, or why its quote cannot be trusted and the
assumption stands (MASTER_PLAN §5.5; DECISIONS D224).

It reads quotes over a session opened for the command, under the service lock; it places and
records nothing. Run it while the venue trades: outside its hours no quote is trusted.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import argparse
from typing import TYPE_CHECKING, TextIO

from ..decision.spreads import SpreadReader
from ..domain.instrument import TradedInstrument
from ..errors import ObliskError
from ..execution.runtime import OrderPath
from ..util.timeutil import utc_now

if TYPE_CHECKING:
    from .app import Loaded

EXIT_OK = 0
EXIT_INVALID = 1


async def spread_lines(
    path: OrderPath, spreads: SpreadReader, instruments: list[TradedInstrument]
) -> list[str]:
    """One line an instrument, and how many of them show a spread the gate trusts."""
    lines: list[str] = []
    trusted = 0
    for instrument in instruments:
        name = f"{instrument.symbol} ({instrument.listing_exchange})"
        try:
            quote = await path.reader.quote(instrument.conid, option=False)
        except ObliskError as exc:
            lines.append(f"  {name}: it could not be read: {exc}")
            continue
        found = spreads.read(instrument, quote, now=utc_now())
        trusted += found.width is not None
        lines.append(f"  {name}: {found.words}")
    lines.append(
        f"{trusted} of {len(instruments)} show a spread the cost gate uses; the others are priced "
        "with the assumed one."
    )
    return lines


def _spreads(loaded: Loaded, out: TextIO) -> int:
    from .app import _broker_refusal
    from .collect import _with_collection_path

    refused = _broker_refusal(loaded.env, out)
    if refused is not None:
        return refused
    named = [symbol.upper() for symbol in loaded.args.symbols]

    async def read(path: OrderPath) -> list[str]:
        known = path.directory.instruments()
        unknown = sorted(set(named) - {instrument.symbol.upper() for instrument in known})
        if unknown:
            raise ObliskError(f"not a tradable instrument of the universe: {', '.join(unknown)}")
        chosen = [i for i in known if not named or i.symbol.upper() in named]
        spreads = SpreadReader(loaded.config.settings, path.calendars)
        return await spread_lines(path, spreads, sorted(chosen, key=lambda i: i.symbol))

    try:
        for line in _with_collection_path(loaded, read):
            print(line, file=out)
    except ObliskError as exc:
        print(f"spreads stopped: {exc}", file=out)
        return EXIT_INVALID
    return EXIT_OK


def add_spreads_command(actions: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    spreads = actions.add_parser(
        "spreads", help="the spread each instrument shows now, as the cost gate reads it"
    )
    spreads.add_argument(
        "symbols", nargs="*", metavar="SYMBOL", help="only these (default: every one)"
    )
    spreads.set_defaults(handler=_spreads)
