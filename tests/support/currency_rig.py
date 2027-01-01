"""Seeds the macro readings the currency outlook forecasts from (``engines/fx/outlook.py``).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from datetime import UTC, date, datetime

from obliskiq.domain.macro import MacroObservation
from obliskiq.store import Store, repos

STAMP = datetime(2026, 1, 2, tzinfo=UTC)
#: Series id -> (source, frequency, units), as config/sources.yaml declares them.
DECLARED = {
    "DFF": ("fred", "daily", "%"),
    "ECB_DFR": ("ecb", "daily", "%"),
    "IRSTCI01JPM156N": ("fred", "monthly", "%"),
    "CPIAUCSL": ("fred", "monthly", "Index 1982-1984=100"),
    "CP0000EZCCM086NEST": ("fred", "monthly", "Index 2025=100"),
    "EURTRY": ("ecb", "daily", "TRY per EUR"),
    "EURUSD": ("ecb", "daily", "USD per EUR"),
    "EURJPY": ("ecb", "daily", "JPY per EUR"),
    "EURHKD": ("ecb", "daily", "HKD per EUR"),
    "EURKRW": ("ecb", "daily", "KRW per EUR"),
    "DEXTAUS": ("fred", "daily", "TWD per USD"),
}
BIS_POLICY, BIS_INFLATION = ("bis", "daily", "368"), ("bis", "monthly", "771")


def reading(
    series_id: str, value: float, *, on: date, released: date | None = None
) -> MacroObservation:
    source, frequency, units = DECLARED.get(
        series_id, BIS_INFLATION if series_id.startswith("BIS_CPI") else BIS_POLICY
    )
    return MacroObservation(
        series_id=series_id,
        source=source,
        reference_date=on,
        release_date=on if released is None else released,
        value=value,
        frequency=frequency,
        units=units,
        collected_at=STAMP,
    )


def seed_policy_rates(store: Store, on: date, *, usd: float = 3.6, eur: float = 2.5) -> None:
    """The dollar's and the euro's policy rates in per cent on ``on``: a gap too small to be
    counted, so an idea in dollars is judged on its levels alone."""
    repos.upsert_macro(store, [reading("DFF", usd, on=on), reading("ECB_DFR", eur, on=on)])
