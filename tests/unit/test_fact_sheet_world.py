"""The world on the analyst's sheet (``grid/world.py``): each part of the nightly matrix told in
words from what the builders stored, a part with no reading said and never filled, every read
bounded by ``as_of``.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import re
import shutil
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from measure_rig import AS_OF, QQQ, SPX, STAMP, earnings, observation, seed

from obliskiq.calendars.service import Calendars
from obliskiq.config import ConfigInvalid, ObliskConfig, load_config
from obliskiq.domain.macro import MacroObservation
from obliskiq.domain.market import Bar, CurvePoint
from obliskiq.domain.measurement import EntityKind, Measurement, MeasurementStatus
from obliskiq.engines.commodity.engine import CommodityEngine
from obliskiq.engines.fx.decomposition import FxEngine
from obliskiq.engines.fx.rates import BaseRates
from obliskiq.grid import world
from obliskiq.grid.correlations import CorrelationMatrix
from obliskiq.grid.facts import SECTIONS, FactLine, FactSheet, build_fact_sheet
from obliskiq.grid.instrument_measures import InstrumentMeasures
from obliskiq.grid.macro_board import MacroBoardBuilder
from obliskiq.grid.option_surface import OptionSurfaceBuilder
from obliskiq.grid.world import WORLD_SECTIONS, sheet_currencies
from obliskiq.llm.analyst import names
from obliskiq.store import Store, repos
from obliskiq.store import measurements as measurements_repo
from obliskiq.store import sources as source_repo
from obliskiq.store.db import open_database

DAY = timedelta(days=1)


def reading(
    series_id: str, reference: date, value: float, *, lag: int = 0, source: str = "bis",
    frequency: str = "daily", units: str = "368",
) -> MacroObservation:  # fmt: skip
    return observation(
        series_id, source, reference, value,
        release=reference + timedelta(days=lag), frequency=frequency, units=units,
    )  # fmt: skip


def world_series() -> list[MacroObservation]:
    """The series only the world's lines read: two central banks' rates (one moved ten sessions
    ago, one never), the dollar against its trading partners, credit's spread and gap."""
    out = []
    for back in range(40):
        day = AS_OF - back * DAY
        out.append(reading("BIS_CBPOL_US", day, 4.125 if back < 10 else 4.375))
        out.append(reading("BIS_CBPOL_XM", day, 2.0))
    for months in range(16):
        reference = date(2026 - (months + 4) // 12, 12 - (months + 4) % 12, 1)
        out.append(
            reading("BIS_EER_US", reference, 110.0 - months, lag=52, frequency="monthly",
                    units="882")
        )  # fmt: skip
        out.append(
            reading("GZ_SPREAD", reference, 1.5 - 0.05 * months, lag=45, source="frb",
                    frequency="monthly", units="percentage points")
        )  # fmt: skip
    out.append(
        reading("BIS_CREDIT_GAP_US", date(2026, 1, 1), -9.6, lag=290, frequency="quarterly",
                units="770")
    )  # fmt: skip
    return out


def build(
    store: Store, settings: ObliskConfig, calendars: Calendars, *, as_of: date = AS_OF
) -> None:
    """What ``compute all`` writes for the session, from the rig's data."""
    for builder in (
        MacroBoardBuilder(store, settings),
        InstrumentMeasures(store, settings, calendars),
        CorrelationMatrix(store, settings),
        OptionSurfaceBuilder(store, settings),
        CommodityEngine(store, settings),
        FxEngine(store, settings),
    ):
        builder.write(builder.build(as_of=as_of, computed_at=STAMP))


@pytest.fixture(scope="module")
def built(
    tmp_path_factory: pytest.TempPathFactory, shipped_settings: ObliskConfig, calendars: Calendars
) -> Path:
    """The seeded and measured store's file, built once; every test opens its own copy."""
    path = tmp_path_factory.mktemp("world") / "store.db"
    pragmas = shipped_settings.store
    store = open_database(
        path, busy_timeout_ms=pragmas.busy_timeout_ms, synchronous=pragmas.synchronous
    )
    seed(store, shipped_settings)
    repos.upsert_macro(store, world_series())
    source_repo.save_earnings_dates(store, earnings("ASML", [datetime(2026, 11, 4, 6, tzinfo=UTC)]))
    build(store, shipped_settings, calendars)
    store.close()
    return path


@pytest.fixture
def measured(built: Path, tmp_path: Path, open_test_store: Callable[..., Store]) -> Store:
    shutil.copy(built, tmp_path / "copy.db")
    return open_test_store(tmp_path / "copy.db")


def told(sheet: FactSheet, name: str) -> list[FactLine]:
    return [line for line in sheet.lines if line.section == name]


def one(sheet: FactSheet, name: str, opening: str) -> FactLine:
    (line,) = [line for line in told(sheet, name) if line.text.startswith(opening)]
    return line


def sheet_of(store: Store, settings: ObliskConfig, as_of: date = AS_OF) -> FactSheet:
    return build_fact_sheet(store, settings, as_of=as_of, sections=("instrument", *WORLD_SECTIONS))


def leaf(
    root: str, name: str, value: float, status: MeasurementStatus = MeasurementStatus.OK
) -> Measurement:
    late = status is not MeasurementStatus.OK
    return Measurement(
        entity_kind=EntityKind.COMMODITY_ROOT, entity_id=root, indicator="fixture", leaf=name,
        as_of=AS_OF, value=value, status=status, reason="old" if late else None,
        reason_code="stale" if late else None, n_obs=None, window=None, units=None,
        source="fixture", market_data_status=None, inputs_hash="0" * 64, computed_at=STAMP,
    )  # fmt: skip


# ── what each section says ──


def test_credit_says_what_borrowing_costs_and_where_debt_has_run(
    measured: Store, shipped_settings: ObliskConfig
) -> None:
    spreads, gaps = told(sheet_of(measured, shipped_settings), "credit")
    assert (spreads.day, spreads.status) == (date(2026, 9, 15), "ok")  # the newest release
    assert "corporate bond spread 1.50 in 2026-08, +0.10 in 3 months, percentile 1.00" in (
        spreads.text
    )
    assert spreads.text.endswith("the part beyond expected defaults n/a")
    assert "us -9.6 (2026-Q1); eurozone n/a" in gaps.text


def test_a_raw_material_says_its_move_and_its_curve_by_its_own_name(
    measured: Store, shipped_settings: ObliskConfig
) -> None:
    sheet = sheet_of(measured, shipped_settings)
    oil = one(sheet, "commodity", "WTI crude: ")
    assert oil.text == (
        "WTI crude: price -6.1% over 3 months; the next contract 1.4% cheaper (12% a year)"
    )
    silent = one(sheet, "commodity", "no reading: ")
    assert silent.status == "n/a"
    assert "copper" in silent.text
    # A futures code is also a share's ticker (CL is Colgate): no line here may name one by it.
    roots = shipped_settings.universe.futures_roots
    codes = {root.root for root in roots if root.root not in root.description}
    for line in told(sheet, "commodity"):
        assert not [code for code in codes if names(code).search(line.text)]


def test_a_raw_material_tells_stocks_cycle_season_and_only_an_extreme_crowd(
    measured: Store, shipped_settings: ObliskConfig
) -> None:
    extreme = shipped_settings.commodities.cot.extreme_percentile
    measurements_repo.upsert_measurements(
        measured,
        [
            leaf("NG", "front_price", 4.0),
            leaf("NG", "deferred_price", 4.4),
            leaf("NG", "annualised_roll", -1.2),
            leaf("NG", "inventory_deviation_sd", -1.5, MeasurementStatus.STALE),
            leaf("NG", "cycle_percentile", 0.34),
            leaf("NG", "positioning_percentile", extreme),
            leaf("GC", "front_price", 4000.0),
            leaf("GC", "deferred_price", 4000.0),
            leaf("GC", "annualised_roll", 0.0),
            leaf("GC", "positioning_percentile", 0.5),
            leaf("HG", "positioning_percentile", 1 - extreme),
            leaf("HG", "inventory_deviation_sd", 0.4),
        ],
    )
    sheet = sheet_of(measured, shipped_settings)
    gas = one(sheet, "commodity", "Henry Hub natural gas: ")
    assert gas.status == "stale"  # one of its readings is
    assert gas.text == (
        "Henry Hub natural gas: the next contract 10.0% dearer (seasonal); price at percentile "
        "0.34 of 20 years; stocks 1.5 standard deviations below the usual for the week; "
        f"speculators unusually long (percentile {extreme:.2f})"
    )
    gold = one(sheet, "commodity", "gold: ")
    assert gold.text == "gold: the next contract level with the nearest (0% a year)"
    copper = one(sheet, "commodity", "copper: ").text
    assert "0.4 standard deviations above" in copper
    assert "unusually short" in copper


def test_a_currency_says_its_move_its_bank_and_what_it_is_expected_to_lose(
    measured: Store, shipped_settings: ObliskConfig
) -> None:
    sheet = sheet_of(measured, shipped_settings)
    base = one(sheet, "currency", "EUR, the account's currency: ")
    assert "central bank's rate 2%, unchanged since at least 2026-09-13" in base.text
    assert "expected to" not in base.text
    dollar = one(sheet, "currency", "USD: ").text
    assert dollar.startswith("USD: against EUR -2.8% over 3 months, -0.9% over 12 months; ")
    assert "against its trading partners +12.2% over 12 months to 2026-08" in dollar
    assert "central bank's rate 4.125% since 2026-10-13, 4.375% before" in dollar
    assert dollar.endswith("expected to lose 2.2% a year")
    # No series of Canada's own bank is held: the short-term rate the board reads stands for it.
    assert "; short-term rate 2.75%; " in one(sheet, "currency", "CAD: ").text
    assert "TWD" in one(sheet, "currency", "no reading: ").text


def test_an_expected_loss_beyond_the_gap_is_said_to_count(
    measured: Store, shipped_settings: ObliskConfig
) -> None:
    repos.upsert_macro(measured, [reading("DFF", AS_OF, 40.0, source="fred", units="%")])
    line = one(sheet_of(measured, shipped_settings), "currency", "USD: ")
    assert line.text.endswith("a year, which counts against an idea in it")


def test_countries_are_told_best_first_after_the_currency(
    measured: Store, shipped_settings: ObliskConfig
) -> None:
    lines = told(sheet_of(measured, shipped_settings), "country")
    assert [line.text.split(" shares")[0] for line in lines[1:-1]] == ["canada", "germany", "us"]
    germany, us = lines[2].text, lines[3].text
    assert germany.startswith("germany shares: +15.4% in EUR over 12 months; ")
    assert "its ten-year bonds yield 2.7%, 0.7 points above EUR's short-term rate" in germany
    assert us.startswith("us shares: -39.8% in USD, -40.4% in EUR over 12 months; ")
    assert "bonds hedged to EUR yield 1.5%, 0.6 points below" in us
    assert lines[-1].text.startswith("no return read: australia, ")


def test_correlations_say_what_a_market_moves_with_and_only_a_large_change(
    measured: Store, shipped_settings: ObliskConfig
) -> None:
    sheet = sheet_of(measured, shipped_settings)
    canada = one(sheet, "correlation", "canada shares: ").text
    assert canada == (
        "canada shares: most like us (+0.07), least like germany (-0.01); with US shares +0.07; "
        "with a rise of the US ten-year yield +0.01; with a fall of CAD against EUR -0.07"
    )
    germany = one(sheet, "correlation", "germany shares: ").text
    assert germany.endswith("yield -0.01 (lately -0.42 against a usual +0.01)")
    us = one(sheet, "correlation", "us shares: ").text
    assert "with US shares" not in us  # never with itself


def test_options_say_the_move_they_price_against_the_forecast(
    measured: Store, shipped_settings: ObliskConfig
) -> None:
    sheet = sheet_of(measured, shipped_settings)
    line = one(sheet, "options", "QQQ (")
    assert "±11.2% over about 95 days (volatility 22% a year); its own past says 20%" in line.text
    assert "percentile 0.74 of its own history" in line.text
    assert "protection against a fall 3.7 points dearer than a bet on a rise" in line.text
    assert one(sheet, "options", "no volatility read: ").text.endswith("XIU, XLE")


def test_an_instrument_says_its_usual_move(measured: Store, shipped_settings: ObliskConfig) -> None:
    line = one(sheet_of(measured, shipped_settings), "instrument", "IWDA: ")
    assert line.text.endswith("usual move over 63 sessions ±9.9% (forecast volatility 20% a year)")


def test_the_dates_ahead_are_grouped_and_graded(
    measured: Store, shipped_settings: ObliskConfig
) -> None:
    texts = [line.text for line in told(sheet_of(measured, shipped_settings), "calendar")]
    assert "fomc decision (us) on 2026-10-28 (official)" in texts
    assert "us payrolls on 2026-11-06, 2026-12-04 (official)" in texts
    assert "ASML reports its results on 2026-11-04 (research: it may move)" in texts
    far = AS_OF + timedelta(days=shipped_settings.llm.analyst.fact_sheet.calendar_days)
    days = [date.fromisoformat(day) for text in texts for day in re.findall(r"20\d\d-..-..", text)]
    assert days
    assert all(AS_OF <= day <= far for day in days)


# ── what is missing, late or broken ──


def test_an_empty_store_says_each_part_is_missing(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    sheet = sheet_of(store, shipped_settings)
    for name in WORLD_SECTIONS:
        lines = told(sheet, name)
        if name in ("currency", "calendar"):  # a line that says what it holds, then what it has
            assert lines[0].status == "ok"
            lines = lines[1:]
        if name != "calendar":  # the decisions' dates are configuration
            assert lines
            assert {line.status for line in lines} == {"n/a"}, name


def test_no_date_ahead_is_said(store: Store, shipped_settings: ObliskConfig) -> None:
    last = max(event.day for event in shipped_settings.sources.catalysts.events)
    lines = told(sheet_of(store, shipped_settings, last + DAY), "calendar")
    assert (lines[1].status, lines[1].text) == ("n/a", "none is known")


def test_an_old_reading_is_marked_and_an_old_bank_rate_is_not_told(
    measured: Store, shipped_settings: ObliskConfig
) -> None:
    allowed = shipped_settings.grid.freshness_days.macro + world.PERIOD_DAYS["monthly"]
    spread_out = date(2026, 9, 15)
    fresh = sheet_of(measured, shipped_settings, spread_out + timedelta(days=allowed))
    late = sheet_of(measured, shipped_settings, spread_out + timedelta(days=allowed + 1))
    assert told(fresh, "credit")[0].status == "ok"
    assert told(late, "credit")[0].status == "stale"
    assert one(late, "currency", "USD: ").status == "stale"  # its exchange rate is weeks old
    assert not [line for line in told(late, "instrument") if "usual move" in line.text]
    kept = shipped_settings.grid.freshness_days.macro + world.PERIOD_DAYS["daily"]
    last = sheet_of(measured, shipped_settings, AS_OF + timedelta(days=kept))
    assert "central bank's rate 4.125%" in one(last, "currency", "USD: ").text
    assert "4.375% before (read to 2026-10-22); " in one(last, "currency", "USD: ").text
    assert "read to" not in one(sheet_of(measured, shipped_settings), "currency", "USD: ").text
    gone = sheet_of(measured, shipped_settings, AS_OF + timedelta(days=kept + 1))
    assert "central bank's rate" not in one(gone, "currency", "USD: ").text


def test_a_section_that_breaks_is_one_line_and_the_rest_stands(
    measured: Store, shipped_settings: ObliskConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object, **__: object) -> None:
        raise ZeroDivisionError("private detail")

    monkeypatch.setattr(world, "correlation_matrix", broken)
    sheet = sheet_of(measured, shipped_settings)
    (line,) = told(sheet, "correlation")
    assert (line.status, line.text) == ("failed", "it cannot be built: ZeroDivisionError")
    assert one(sheet, "options", "QQQ (")


# ── point in time, and the sheet's own rules ──


def test_what_arrives_after_as_of_changes_no_line(
    measured: Store,
    shipped_settings: ObliskConfig,
    calendars: Calendars,
    make_curve_point: Callable[..., CurvePoint],
) -> None:
    before = sheet_of(measured, shipped_settings)
    later = AS_OF + DAY
    repos.upsert_macro(
        measured,
        [
            reading("BIS_CBPOL_US", later, 9.0),
            reading("BIS_EER_US", date(2026, 9, 1), 500.0, lag=60, frequency="monthly",
                    units="882"),
            reading("GZ_SPREAD", date(2026, 9, 1), 9.0, lag=60, source="frb",
                    frequency="monthly", units="percentage points"),
            reading("BIS_CREDIT_GAP_US", date(2026, 4, 1), 99.0, lag=290, frequency="quarterly",
                    units="770"),
            reading("EURUSD", later, 5.0, source="ecb", units="USD per EUR"),
        ],
    )  # fmt: skip
    repos.upsert_curve_points(
        measured,
        [
            make_curve_point(snapshot_date=later, expiry=later + timedelta(days=60 + 30 * rung),
                             price=500.0 + rung, annualised_roll=0.9 if rung else None)
            for rung in range(2)
        ],
    )  # fmt: skip
    repos.upsert_bars(
        measured,
        [
            Bar(conid=conid, session_date=later, open=None, high=None, low=None, close=9999.0,
                volume=None, source="t")
            for conid in (SPX, QQQ)
        ],
    )  # fmt: skip
    source_repo.save_earnings_dates(
        measured,
        [
            listed.model_copy(update={"collected_on": later})
            for listed in earnings("ASML", [datetime(2026, 11, 9, 6, tzinfo=UTC)])
        ],
    )
    build(measured, shipped_settings, calendars, as_of=later)
    assert sheet_of(measured, shipped_settings).text() == before.text()
    assert sheet_of(measured, shipped_settings, later).text() != before.text()


def test_no_line_is_dated_after_the_sheet_and_the_sections_keep_their_order(
    measured: Store, shipped_settings: ObliskConfig
) -> None:
    """A draft that cites a line dated after the sheet is dropped: a date ahead is in the text."""
    sheet = build_fact_sheet(measured, shipped_settings, as_of=AS_OF)
    assert all(line.day <= AS_OF for line in sheet.lines)
    shown = list(dict.fromkeys(line.section for line in sheet.lines))
    assert shown == [name for name in SECTIONS if name in shown]
    assert set(WORLD_SECTIONS) < set(shown)
    # The futures are told once, in words: the board's own line of them is left out.
    assert not [line for line in told(sheet, "macro") if "/commodities" in line.text]


def test_every_dossier_reads_sections_the_sheet_has(shipped_settings: ObliskConfig) -> None:
    assert set(shipped_settings.llm.analyst.dossier.context_sections) <= set(SECTIONS)


def test_the_currencies_are_the_accounts_then_each_a_name_may_be_in(
    shipped_settings: ObliskConfig,
) -> None:
    found = sheet_currencies(shipped_settings)
    assert found[0] == "EUR"
    assert list(found[1:]) == sorted(set(found) - {"EUR"})
    assert {"USD", "JPY", "CHF", "TWD"} <= set(found)


def test_a_rates_day_is_the_one_it_was_observed(
    measured: Store, shipped_settings: ObliskConfig
) -> None:
    rates = BaseRates(measured, shipped_settings, as_of=AS_OF + 3 * DAY)
    assert rates.observed_on("EUR") == AS_OF + 3 * DAY
    assert rates.observed_on("USD") == AS_OF
    assert rates.observed_on("JPY") is None  # configured, never observed
    assert rates.observed_on("TWD") is None  # through the dollar, its own rate missing
    assert rates.observed_on("XXX") is None


# ── the configuration ──


@pytest.mark.parametrize(
    ("setting", "complaint"),
    [
        ("credit_gaps: {us: NOT_A_SERIES}", "credit_gaps.us: NOT_A_SERIES is not a declared"),
        ("central_bank_rates: {USD: BIS_EER_US}", "central_bank_rates.USD: BIS_EER_US is not in"),
        (
            "correlation_anchors: {atlantis: 'equity:atlantis'}",
            "correlation_anchors.atlantis: equity:atlantis is no leg",
        ),
        ("correlation_anchors: {oil: 'rate:DCOILWTICO'}", "rate:DCOILWTICO is no leg"),
        ("correlation_anchors: {oil: 'metal:GC'}", "correlation_anchors"),
    ],
)
def test_a_sheet_that_names_what_is_not_there_is_refused(
    config_dir: Path, setting: str, complaint: str
) -> None:
    owner = config_dir / "owner.yaml"
    asked = f"llm:\n  analyst:\n    fact_sheet:\n      {setting}\n"
    owner.write_text(f"{owner.read_text(encoding='utf-8')}\n{asked}", encoding="utf-8")
    with pytest.raises(ConfigInvalid) as caught:
        load_config(config_dir)
    assert any(complaint in str(problem) for problem in caught.value.problems)
