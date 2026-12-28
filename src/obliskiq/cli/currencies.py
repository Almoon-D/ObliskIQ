"""``obliskiq currencies``: what each currency is expected to lose against the base, and what its
interest leaves there.

For every currency the configuration can forecast: its inflation and its policy rate, the loss (or
gain) they imply a year, whether the thesis gate counts it, and what the policy rate leaves in the
base with the currency left open and hedged (``engines/fx/outlook.py``). ``--currency`` shows one
with the readings behind it, ``--yield`` weighs a yield of its own (a Turkish bill at 0.38, say)
in place of the policy rate, and ``--as-of`` reads what was known on a past day. It reads the
store, writes nothing and opens no connection.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import argparse
import math
from datetime import date
from typing import TYPE_CHECKING, Final, TextIO

from ..engines.fx.outlook import CurrencyOutlook, CurrencyOutlooks, CurrencyRates, ranked
from ..store import open_store
from ..util.timeutil import utc_now

if TYPE_CHECKING:
    from .app import Loaded

EXIT_OK: Final = 0
EXIT_INVALID: Final = 1
UNREAD: Final = "n/a"
#: The table's columns: a heading and its width.
COLUMNS: Final = (
    ("currency", 9),
    ("inflation", 10),
    ("rate", 7),
    ("a year", 8),
    ("counted", 8),
    ("left open", 10),
    ("hedged", 7),
)


def _yield(text: str) -> float:
    value = float(text)
    if not math.isfinite(value) or value <= -1.0:
        raise argparse.ArgumentTypeError("a yearly yield as a decimal, such as 0.38")
    return value


def _percent(value: float | None, *, signed: bool = False) -> str:
    if value is None:
        return UNREAD
    return f"{value:+.1%}" if signed else f"{value:.1%}"


def _row(cells: list[str]) -> str:
    padded = (cell.rjust(width) for cell, (_, width) in zip(cells, COLUMNS, strict=True))
    return "  ".join(padded).rstrip()


def _line(outlook: CurrencyOutlook) -> str:
    local, loss = outlook.local, outlook.yearly_loss
    policy = local.policy.value
    left = None if policy is None else outlook.in_base(policy)
    return _row(
        [
            local.currency,
            _percent(local.inflation.value),
            _percent(policy),
            _percent(None if loss is None else -loss, signed=True),
            "yes" if outlook.counted else ("no" if loss is not None else UNREAD),
            _percent(None if left is None else left.unhedged),
            _percent(None if left is None else left.hedged),
        ]
    )


def _readings(rates: CurrencyRates) -> list[str]:
    return [
        f"  {rates.currency} {what}: {_percent(rate.value)} ({rate.reason})"
        for what, rate in (("inflation", rates.inflation), ("policy rate", rates.policy))
    ]


def _one(outlook: CurrencyOutlook, local_yield: float | None, tolerance: float) -> list[str]:
    """One currency: its forecast, the readings behind it and a yield in it weighed."""
    lines = [f"{outlook.words()}.", *_readings(outlook.local), *_readings(outlook.base)]
    asked = outlook.local.policy.value if local_yield is None else local_yield
    if asked is None:
        return [*lines, "No yield to weigh: its policy rate is not read, so name one (--yield)."]
    base = outlook.base.currency
    left = outlook.in_base(asked)
    best = left.best(tolerance)
    return [
        *lines,
        f"A yield of {asked:.1%} in {outlook.local.currency} is expected to leave, in {base}: "
        f"{_percent(left.unhedged)} left open, {_percent(left.hedged)} hedged. {base} itself "
        f"pays {_percent(left.base)}.",
        "Best: nothing to weigh it with." if best is None else f"Best: {best.value}.",
        *(
            ["That is an average: single years in such currencies have lost over half."]
            if outlook.counted
            else []
        ),
    ]


def _currencies(loaded: Loaded, out: TextIO) -> int:
    settings = loaded.config.settings
    args = loaded.args
    as_of: date = args.as_of if args.as_of is not None else utc_now().date()
    config = settings.fx_inflation
    base = settings.account.base_currency
    if args.local_yield is not None and args.currency is None:
        print("--yield needs the --currency it is paid in", file=out)
        return EXIT_INVALID
    with open_store(settings, loaded.env.require_data_dir()) as store:
        outlooks = CurrencyOutlooks(store, settings, as_of=as_of)
        if args.currency is not None:
            found = outlooks.outlook(args.currency.upper())
            lines = _one(found, args.local_yield, config.carry_illusion_tolerance)
        else:
            every = ranked([outlooks.outlook(currency) for currency in outlooks.known()])
            lines = [
                f"What each currency is expected to do against {base} in a year, as known on "
                f"{as_of}, and what its policy rate then leaves in {base}. An idea is judged "
                f"after the loss when it is counted: from {config.outlook.min_gap:.0%} a year.",
                "",
                _row([heading for heading, _ in COLUMNS]),
                *(_line(outlook) for outlook in every),
                "",
                *_readings(outlooks.outlook(base).local),
            ]
            unread = ", ".join(o.local.currency for o in every if o.gap is None)
            if unread:
                lines.append(f"Nothing says what {unread} may lose; --currency says why.")
    print("\n".join(lines), file=out)
    return EXIT_OK


def add_currencies_command(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    currencies = commands.add_parser(
        "currencies", help="what each currency is expected to lose, and what its interest leaves"
    )
    currencies.add_argument("--currency", default=None, help="one currency, such as TRY")
    currencies.add_argument(
        "--yield",
        dest="local_yield",
        type=_yield,
        default=None,
        help="a yearly yield in it to weigh, such as 0.38 (its policy rate by default)",
    )
    currencies.add_argument(
        "--as-of", type=date.fromisoformat, default=None, help="what was known on YYYY-MM-DD"
    )
    currencies.set_defaults(handler=_currencies)
