"""The currency outlook: the mean of the inflation and interest-rate gaps, what the gate counts of
it, a yield left open, hedged or not taken, and every way a reading is no reading.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import io
import logging
import math
from collections.abc import Iterator
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from currency_rig import reading
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from obliskiq.cli.app import EXIT_INVALID, EXIT_OK, run
from obliskiq.config import ObliskConfig
from obliskiq.domain.macro import MacroObservation
from obliskiq.engines.fx.outlook import (
    BaseYields,
    CurrencyOutlook,
    CurrencyOutlooks,
    CurrencyRates,
    Stance,
    YearlyRate,
    ranked,
)
from obliskiq.engines.fx.rates import BaseRates
from obliskiq.store import Store, open_store, repos

D = Decimal
#: The day the bulk file of 2026-12-22 is read as (docs/knowledge/macro-sources.md).
AS_OF = date(2026, 12, 28)
OCTOBER = date(2026, 10, 1)


def index(series_id: str, yearly: float) -> list[MacroObservation]:
    """A consumer price index that rose ``yearly`` over the year to October."""
    return [
        reading(series_id, 100.0, on=date(2025, 10, 1), released=date(2025, 11, 20)),
        reading(series_id, 100.0 * (1 + yearly), on=OCTOBER, released=date(2026, 11, 20)),
    ]


def euro() -> list[MacroObservation]:
    return [*index("CP0000EZCCM086NEST", 0.0365), reading("ECB_DFR", 2.5, on=date(2026, 12, 24))]


def lira(*, inflation: float = 30.0, policy: float = 36.0) -> list[MacroObservation]:
    return [
        reading("BIS_CPI_TR", inflation, on=OCTOBER, released=date(2026, 11, 30)),
        reading("BIS_CBPOL_TR", policy, on=date(2026, 12, 18)),
    ]


def outlook(
    store: Store, settings: ObliskConfig, currency: str, as_of: date = AS_OF
) -> CurrencyOutlook:
    return CurrencyOutlooks(store, settings, as_of=as_of).outlook(currency)


# ── the forecast ──


def test_the_lira_is_expected_to_lose_the_mean_of_its_two_gaps(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    repos.upsert_macro(store, [*euro(), *lira()])
    found = outlook(store, shipped_settings, "TRY")
    inflation_gap = math.log(1.30 / 1.0365)
    rate_gap = math.log(1.36 / 1.025)
    assert found.gap == pytest.approx((inflation_gap + rate_gap) / 2)
    assert found.yearly_loss == pytest.approx(0.2248, abs=1e-4)
    assert found.counted
    words = found.words()
    assert words.startswith("TRY is expected to lose 22.5% a year against EUR")
    assert "inflation 30.0% against 3.6%" in words
    assert "policy rate 36.0% against 2.5%" in words


def test_what_a_currency_keeps_compounds_to_the_day_asked(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    repos.upsert_macro(store, [*euro(), *lira()])
    found = outlook(store, shipped_settings, "TRY")
    year, half = found.kept(365).share, found.kept(182).share
    assert year is not None
    assert half is not None
    assert float(year) == pytest.approx(1 - 0.2248, abs=1e-4)
    assert float(half) == pytest.approx(float(year) ** (182 / 365))
    # A day already past keeps everything: nothing is ever expected to be worth more.
    assert found.kept(0).share == 1
    assert found.kept(-30).share == 1


def test_a_small_gap_is_shown_and_not_counted(store: Store, shipped_settings: ObliskConfig) -> None:
    real = [
        reading("BIS_CPI_BR", 4.6, on=OCTOBER, released=date(2026, 11, 30)),
        reading("BIS_CBPOL_BR", 13.75, on=date(2026, 12, 18)),
    ]
    repos.upsert_macro(store, [*euro(), *real])
    found = outlook(store, shipped_settings, "BRL")
    assert found.yearly_loss == pytest.approx(0.0546, abs=1e-3)
    assert not found.counted
    assert found.kept(365).share == 1
    assert found.words().endswith(", which is not counted")


def test_the_gap_is_counted_from_the_configured_minimum() -> None:
    def at(gap: float) -> CurrencyOutlook:
        base = CurrencyRates("EUR", YearlyRate(0.0, "x"), YearlyRate(None, "none"))
        local = CurrencyRates("XXX", YearlyRate(math.expm1(gap), "x"), YearlyRate(None, "none"))
        return CurrencyOutlook(base, local, min_gap=0.10, days_per_year=365)

    assert at(0.1001).counted
    assert not at(0.0999).counted


def test_an_expected_gain_is_shown_and_never_counted(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    franc = [
        reading("BIS_CPI_CH", 1.4, on=OCTOBER, released=date(2026, 11, 30)),
        reading("BIS_CBPOL_CH", 0.0, on=date(2026, 12, 18)),
    ]
    repos.upsert_macro(store, [*euro(), *franc])
    found = outlook(store, shipped_settings, "CHF")
    assert found.yearly_loss is not None
    assert found.yearly_loss < 0
    assert "CHF is expected to gain 2.4% a year" in found.words()
    assert found.kept(365).share == 1


def test_one_gap_alone_is_the_forecast(store: Store, shipped_settings: ObliskConfig) -> None:
    """Singapore's central bank sets no rate; the dollar's inflation may be the one not read."""
    singapore = reading("BIS_CPI_SG", 1.9, on=OCTOBER, released=date(2026, 11, 30))
    repos.upsert_macro(store, [*euro(), singapore, reading("DFF", 3.6, on=date(2026, 12, 24))])
    by_inflation = outlook(store, shipped_settings, "SGD")
    assert by_inflation.gap == by_inflation.inflation_gap
    assert by_inflation.rate_gap is None
    by_rate = outlook(store, shipped_settings, "USD")
    assert by_rate.gap == by_rate.rate_gap == pytest.approx(math.log(1.036 / 1.025))
    assert "inflation" not in by_rate.words()


def test_the_base_currency_loses_nothing_whatever_is_read(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    found = outlook(store, shipped_settings, "EUR")
    assert found.kept(365).share == 1
    assert found.words() == "EUR is the base currency"


# ── what is no reading ──


@pytest.mark.parametrize("currency", ["TRY", "USD", "CLP", "TWD", "XAU"])
def test_a_currency_nothing_forecasts_keeps_no_share_and_says_why(
    store: Store, shipped_settings: ObliskConfig, currency: str
) -> None:
    repos.upsert_macro(store, euro())
    kept = outlook(store, shipped_settings, currency).kept(180)
    assert kept.share is None
    assert kept.words.startswith(f"nothing says what {currency} may lose against EUR: ")


def test_a_base_nobody_read_forecasts_nothing(store: Store, shipped_settings: ObliskConfig) -> None:
    repos.upsert_macro(store, lira())
    kept = outlook(store, shipped_settings, "TRY").kept(180)
    assert kept.share is None
    assert "ECB_DFR has no observation" in kept.words


def test_an_old_reading_is_no_reading(store: Store, shipped_settings: ObliskConfig) -> None:
    repos.upsert_macro(store, [*euro(), *lira()])
    limit = shipped_settings.fx_inflation.outlook.max_reading_age_days
    later = OCTOBER + timedelta(days=limit + 1)
    rates = CurrencyOutlooks(store, shipped_settings, as_of=later).outlook("TRY").local
    assert rates.inflation.value is None
    assert f"more than {limit} days old" in rates.inflation.reason
    assert rates.policy.value == pytest.approx(0.36)


def test_a_rate_no_economy_has_is_refused(store: Store, shipped_settings: ObliskConfig) -> None:
    repos.upsert_macro(store, [*euro(), *lira(inflation=-100.0)])
    rates = outlook(store, shipped_settings, "TRY").local
    assert rates.inflation.value is None
    assert "no rate a year" in rates.inflation.reason


def test_what_is_published_after_the_day_changes_nothing(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    repos.upsert_macro(store, [*euro(), *lira()])
    before = outlook(store, shipped_settings, "TRY")
    repos.upsert_macro(
        store,
        [
            reading("BIS_CPI_TR", 90.0, on=date(2026, 11, 1), released=AS_OF + timedelta(days=3)),
            reading("BIS_CBPOL_TR", 80.0, on=AS_OF + timedelta(days=1)),
        ],
    )
    assert outlook(store, shipped_settings, "TRY") == before
    assert outlook(store, shipped_settings, "TRY", AS_OF + timedelta(days=5)) != before


# ── a yield, three ways ──


def test_a_hedge_leaves_the_base_rate_and_the_open_bill_a_little_more(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    """Covered interest parity: what a hedge costs is the whole gap between the two rates."""
    repos.upsert_macro(store, [*euro(), *lira()])
    left = outlook(store, shipped_settings, "TRY").in_base(0.36)
    assert left.base == pytest.approx(0.025)
    assert left.hedged == pytest.approx(0.025)
    assert left.unhedged == pytest.approx(0.0545, abs=1e-3)
    assert left.best(shipped_settings.fx_inflation.carry_illusion_tolerance) is Stance.OPEN


@pytest.mark.parametrize(
    ("yields", "best"),
    [
        (BaseYields(0.05, 0.03, 0.025), Stance.OPEN),
        (BaseYields(0.02, 0.05, 0.025), Stance.HEDGED),
        (BaseYields(0.034, 0.025, 0.025), Stance.BASE),
        (BaseYields(-0.10, None, 0.025), Stance.BASE),
        (BaseYields(0.05, None, 0.025), Stance.OPEN),
        (BaseYields(None, 0.05, 0.025), None),
        (BaseYields(0.05, 0.05, None), None),
    ],
)
def test_the_base_wins_unless_a_yield_clears_it(yields: BaseYields, best: Stance | None) -> None:
    assert yields.best(0.01) is best


@given(
    local=st.floats(-0.05, 2.0), base=st.floats(-0.01, 0.2), days=st.integers(-10, 3650),
    policy=st.floats(-0.01, 2.0),
)  # fmt: skip
def test_no_currency_is_ever_counted_to_gain(
    local: float, base: float, days: int, policy: float
) -> None:
    known = CurrencyRates("EUR", YearlyRate(base, "x"), YearlyRate(base, "x"))
    other = CurrencyRates("XXX", YearlyRate(local, "x"), YearlyRate(policy, "x"))
    share = CurrencyOutlook(known, other, min_gap=0.10, days_per_year=365).kept(days).share
    assert share is not None
    assert 0 < share <= 1


# ── the declared series ──


def test_every_currency_ranks_by_what_it_may_lose(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    repos.upsert_macro(store, [*euro(), *lira(), reading("DFF", 3.6, on=date(2026, 12, 24))])
    found = CurrencyOutlooks(store, shipped_settings, as_of=AS_OF)
    known = found.known()
    assert "EUR" not in known
    assert {"USD", "CHF", "TRY", "BRL", "JPY", "CLP"} <= set(known)
    order = [o.local.currency for o in ranked([found.outlook(c) for c in known])]
    assert order[:2] == ["TRY", "USD"]
    assert order[2:] == sorted(order[2:])


def test_a_currency_of_the_outlook_converts_into_the_base(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    repos.upsert_macro(store, [reading("EURTRY", 50.0, on=date(2026, 12, 24))])
    rates = BaseRates(store, shipped_settings, as_of=AS_OF)
    assert rates.to_base("TRY") == D("0.02")
    assert rates.to_base("CLP") is None


@pytest.mark.parametrize(
    ("currency", "series", "match"),
    [
        ("JPY", {"fx": None, "inflation": "BIS_CPI_JP", "policy": None}, "already names"),
        ("TRY", {"fx": "EURXXX", "inflation": "BIS_CPI_TR", "policy": None}, r"TRY\.fx"),
        ("TRY", {"fx": None, "inflation": "BIS_CPI_XX", "policy": None}, r"TRY\.inflation"),
        ("TRY", {"fx": None, "inflation": None, "policy": "EURTRY"}, "in per cent"),
        ("TRY", {"fx": "EURTRY", "inflation": None, "policy": None}, "inflation or its policy"),
    ],
)
def test_the_outlooks_own_currencies_are_checked(
    shipped_settings: ObliskConfig, currency: str, series: dict[str, str | None], match: str
) -> None:
    data = shipped_settings.model_dump(mode="json")
    data["fx_inflation"]["outlook"]["currencies"][currency] = series
    with pytest.raises(ValidationError, match=match):
        ObliskConfig.model_validate(data)


# ── the command ──


@pytest.fixture(autouse=True)
def _restore_root_logging() -> Iterator[None]:
    yield
    logging.getLogger().handlers.clear()


@pytest.fixture
def seeded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    shipped_settings: ObliskConfig,
    config_dir: Path,
) -> Path:
    monkeypatch.setenv("OBLISK_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OBLISK_CONFIG_DIR", str(config_dir))
    with open_store(shipped_settings, tmp_path) as store:
        repos.upsert_macro(store, [*euro(), *lira()])
    return tmp_path


def command(*args: str) -> tuple[int, str]:
    out = io.StringIO()
    argv = ["currencies", "--as-of", AS_OF.isoformat(), *args]
    return run(argv, env_file=None, stdout=out, stderr=out), out.getvalue()


def test_the_command_lists_every_currency_and_names_the_unread(seeded: Path) -> None:
    code, text = command()
    assert code == EXIT_OK
    row = next(line.split() for line in text.splitlines() if line.strip().startswith("TRY"))
    assert row == ["TRY", "30.0%", "36.0%", "-22.5%", "yes", "5.4%", "2.5%"]
    assert "EUR policy rate: 2.5% (ECB_DFR, 2026-12-24)" in text
    assert "Nothing says what AUD, BRL" in text


def test_the_command_weighs_a_yield_in_one_currency(seeded: Path) -> None:
    code, text = command("--currency", "try", "--yield", "0.38")
    assert code == EXIT_OK
    assert "A yield of 38.0% in TRY is expected to leave, in EUR: 7.0% left open, 4.0%" in text
    assert "Best: left open." in text
    assert "BIS_CPI_TR, 2026-10-01" in text


def test_the_command_says_what_it_cannot_weigh(seeded: Path) -> None:
    code, text = command("--currency", "USD")
    assert code == EXIT_OK
    assert "No yield to weigh" in text
    code, text = command("--currency", "USD", "--yield", "0.04")
    assert code == EXIT_OK
    assert "Best: nothing to weigh it with." in text
    assert command("--yield", "0.04")[0] == EXIT_INVALID


@pytest.mark.parametrize("wrong", ["nan", "-1", "much"])
def test_the_command_refuses_a_yield_that_is_none(seeded: Path, wrong: str) -> None:
    with pytest.raises(SystemExit):
        command("--currency", "TRY", f"--yield={wrong}")
