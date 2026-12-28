"""The order rig with the reserve's Xetra lines quoted: what the core's vehicle selector proposes on
the shipped universe when Xetra's funds alone are verified (:func:`sized`), each with the month-end
closes a tilted variant reads.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import respx
from core_rig import month_ends, seed_closes, seed_vehicle
from fake_broker import FakeBroker
from order_rig import build_rig
from vehicle_rig import only_checks

from obliskiq.calendars.service import Calendars
from obliskiq.config import ObliskConfig
from obliskiq.domain.enums import AssetClass

#: Monday 26 October 2026, 10:00 in Frankfurt: Xetra trades.
OPEN = datetime(2026, 10, 26, 9, 0, tzinfo=UTC)
#: The Xetra lines the selector proposes for the core's roles, and their quoted prices in euros.
XETRA = {
    355720826: ("SPPW", "40"),
    163606916: ("XDWD", "120"),
    385047109: ("VFEA", "60"),
    280737629: ("XMME", "70"),
    53507356: ("DBXQ", "220"),
    53507360: ("X57E", "50"),
    48701963: ("DBXG", "230"),
    43614368: ("IBCL", "150"),
    255605037: ("TIUP", "120"),
    220580484: ("XUTD", "30"),
    46041702: ("XEON", "145"),
}
CONID = {symbol: conid for conid, (symbol, _) in XETRA.items()}


async def month_end_closes(rig: Any, monthly: Mapping[str, float], *, months: int = 28) -> None:
    """Each line's month-end closes to September: its price today times one plus ``monthly`` for
    every month since the first."""
    for symbol, step in monthly.items():
        price = float(XETRA[CONID[symbol]][1])
        closes = {
            day: price * (1 + step * i)
            for i, day in enumerate(month_ends(date(2026, 9, 30), months))
        }
        await rig.store(seed_closes, CONID[symbol], closes)


@asynccontextmanager
async def xetra_rig(
    *,
    make_session: Any,
    settings: ObliskConfig,
    calendars: Calendars,
    tmp_path: Path,
    months: int = 28,
) -> AsyncIterator[Any]:
    with respx.mock(assert_all_called=False) as router:
        broker = FakeBroker(router)
        built = await build_rig(
            settings=settings,
            session=make_session(),
            broker=broker,
            tmp_path=tmp_path,
            calendars=calendars,
        )
        for conid, (symbol, price) in XETRA.items():
            low, high = Decimal(price) - Decimal("0.01"), Decimal(price) + Decimal("0.01")
            broker.quote(conid, bid=str(low), ask=str(high), last=price, sigma="10%")
            broker.contracts[conid] = (symbol, "IBIS2", "EUR")
            await built.store(seed_vehicle, conid, symbol)
        await month_end_closes(built, dict.fromkeys(CONID, 0.005), months=months)
        broker.cash = {"EUR": (Decimal(2_000_000), None)}
        broker.nav = Decimal(2_000_000)
        built.clock.now = OPEN
        await built.reconciled()
        yield built
        await built.aclose()


def sized(settings: ObliskConfig, variant: str, cap: str) -> ObliskConfig:
    """``settings`` on ``variant`` with ``cap`` to manage, its vehicles those on Xetra alone: the
    lines the rig quotes."""
    settings = only_checks(settings, (AssetClass.ETF, "XETR"))
    capital = settings.capital.model_copy(update={"cap_base": Decimal(cap)})
    core = settings.core.model_copy(update={"variant": variant})
    return settings.model_copy(update={"capital": capital, "core": core})
