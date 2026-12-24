"""Numbers, dates and lists as the owner reads them in Spanish.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Final
from zoneinfo import ZoneInfo

#: Decimal point and thousands comma to the Spanish decimal comma and thousands point.
_SPANISH: Final = str.maketrans(",.", ".,")
#: The currencies the owner reads as a sign.
_SIGNS: Final = {"EUR": "€", "USD": "$"}


def number(value: Decimal, places: int = 2) -> str:
    """``1234.5`` as ``1.234,50``."""
    return f"{value:,.{places}f}".translate(_SPANISH)


def units(value: Decimal) -> str:
    """A quantity with the decimals it has: ``5``, ``0,25``."""
    return f"{value.normalize():,f}".translate(_SPANISH)


def money(value: Decimal, currency: str, *, places: int = 2, signed: bool = False) -> str:
    """An amount and its currency: ``1.234,50 €``; ``signed`` shows a plus."""
    sign = "+" if signed and value > 0 else ""
    return f"{sign}{number(value, places)} {_SIGNS.get(currency, currency)}"


def percent(value: Decimal) -> str:
    """A signed share of one: ``+1,2 %``."""
    return f"{value * 100:+,.1f}".translate(_SPANISH) + " %"


def portion(value: Decimal) -> str:
    """A part of one: ``20 %``, ``12,5 %``."""
    return f"{units(round(value * 100, 1))} %"


def day(value: date) -> str:
    return f"{value:%d/%m/%Y}"


def moment(value: datetime, zone: ZoneInfo) -> str:
    """A moment on the owner's clock."""
    return f"{value.astimezone(zone):%d/%m/%Y a las %H:%M}"


def counted(count: int, one: str, many: str) -> str:
    """``1 compra``, ``3 compras``."""
    return f"{count} {one if count == 1 else many}"


def sentence(text: str) -> str:
    """``text`` with a capital, to open a line."""
    return text[:1].upper() + text[1:]


def listed(items: Sequence[str]) -> str:
    """``a``, ``a y b``, ``a, b y c``."""
    if len(items) < 2:
        return "".join(items)
    return f"{', '.join(items[:-1])} y {items[-1]}"


def shown(value: object, zone: ZoneInfo) -> str:
    """A fact of an alert, by its type: a moment, a day, or words as they are."""
    match value:
        case datetime():
            return moment(value, zone)
        case date():
            return day(value)
        case _:
            return str(value)
