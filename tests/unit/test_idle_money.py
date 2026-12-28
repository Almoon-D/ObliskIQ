"""What waiting money could earn: the overnight rate less the cheapest cash fund's charge, and
when it pays a purchase and a sale (DECISIONS D240).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from obliskiq.capital.idle import WaitingYield, waiting_yield
from obliskiq.config import ObliskConfig
from obliskiq.config.schema_runtime import ReservationsConfig
from obliskiq.domain.macro import MacroObservation
from obliskiq.store import repos
from obliskiq.store.db import Store

TODAY = date(2026, 12, 28)


def estr(on: date, value: float, *, released: date | None = None) -> MacroObservation:
    return MacroObservation(
        series_id="ESTR",
        source="ecb",
        reference_date=on,
        release_date=released or on + timedelta(days=1),
        value=value,
        frequency="daily",
        units="%",
        collected_at=datetime(2026, 12, 28, tzinfo=UTC),
    )


def test_waiting_money_earns_the_overnight_rate_less_the_funds_charge(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    repos.upsert_macro(store, [estr(date(2026, 12, 23), 2.457), estr(date(2026, 12, 24), 2.707)])
    found = waiting_yield(store, shipped_settings, as_of=TODAY)
    assert isinstance(found, WaitingYield)
    assert (found.fund, found.as_of) == ("XEON", date(2026, 12, 24))
    assert found.rate == Decimal("0.02607")
    assert found.earns(Decimal(10000), 365) == Decimal("260.7")


def test_a_rate_published_after_the_day_is_not_read(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    late = estr(date(2026, 12, 24), 9.0, released=TODAY + timedelta(days=1))
    repos.upsert_macro(store, [estr(date(2026, 12, 23), 2.457), late])
    found = waiting_yield(store, shipped_settings, as_of=TODAY)
    assert isinstance(found, WaitingYield)
    assert found.overnight == Decimal("0.02457")


def test_without_a_recent_rate_it_says_why(store: Store, shipped_settings: ObliskConfig) -> None:
    assert waiting_yield(store, shipped_settings, as_of=TODAY) == (
        "the store holds no ESTR as of 2026-12-28"
    )
    limit = shipped_settings.capital.idle.max_rate_age_days
    repos.upsert_macro(store, [estr(TODAY - timedelta(days=limit + 1), 2.7)])
    assert waiting_yield(store, shipped_settings, as_of=TODAY) == (
        f"the last ESTR is {limit + 1} days old, {limit} at most"
    )
    repos.upsert_macro(store, [estr(TODAY - timedelta(days=limit), 2.7)])
    assert isinstance(waiting_yield(store, shipped_settings, as_of=TODAY), WaitingYield)


def test_a_base_currency_without_a_fund_or_a_rate_says_so(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    account = shipped_settings.account.model_copy(update={"base_currency": "PLN"})
    zloty = shipped_settings.model_copy(update={"account": account})
    assert waiting_yield(store, zloty, as_of=TODAY) == (
        "no fund of the cash role in PLN states its charge"
    )
    solve = shipped_settings.numerics.implied_vol.solve.model_copy(update={"risk_free_series": {}})
    vol = shipped_settings.numerics.implied_vol.model_copy(update={"solve": solve})
    numerics = shipped_settings.numerics.model_copy(update={"implied_vol": vol})
    blind = shipped_settings.model_copy(update={"numerics": numerics})
    assert waiting_yield(store, blind, as_of=TODAY) == "no overnight rate is declared for EUR"


@pytest.mark.parametrize(("days", "pays"), [(84, False), (90, True)])
def test_a_thousand_euros_need_about_three_months_to_pay_two_commissions(
    days: int, pays: bool
) -> None:
    found = WaitingYield("XEON", 1, Decimal("0.02707"), Decimal("0.001"), TODAY)
    assert found.pays(Decimal(1000), days, round_trip=Decimal("6.05")) is pays


def test_money_at_a_negative_rate_never_pays() -> None:
    found = WaitingYield("XEON", 1, Decimal("-0.005"), Decimal("0.001"), TODAY)
    assert not found.pays(Decimal(100000), 365, round_trip=Decimal(0))


def test_a_withdrawal_starts_to_be_raised_before_it_must_have_settled() -> None:
    with pytest.raises(ValidationError, match="raise_days"):
        ReservationsConfig(raise_days=2, buffer_days=2)
