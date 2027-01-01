"""The BIS's bulk files when its API does not answer, and a unit FRED words its own way.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import io
import zipfile
from datetime import date
from typing import Any

import httpx
import pytest
import respx
from currency_rig import reading
from tests.unit.test_macro_sources import (
    BIS,
    FRED,
    NOW,
    TODAY,
    client,
    fixture,
    fred_routes,
    no_retries,
    pull,
    worker,
)

from obliskiq.config import ObliskConfig
from obliskiq.data.macro.bis_bulk import read_bulk
from obliskiq.data.macro.catalog import MacroCatalog, SeriesSpec
from obliskiq.data.macro.fetchers import BisFetcher, Fetched, FredFetcher, Window
from obliskiq.data.macro.pull import UnitsChangedError
from obliskiq.engines.fx.rates import BaseRates
from obliskiq.errors import UpstreamError
from obliskiq.store import Store, repos
from obliskiq.store.worker import StoreWorker

__all__ = ["client", "worker"]  # fixtures

BULK = "https://data.bis.org/static/bulk"
SINCE = Window(date(2026, 1, 1), date(2027, 1, 1))
FILES = {
    "WS_CBPOL": "bis_bulk_cbpol.csv",
    "WS_LONG_CPI": "bis_bulk_long_cpi.csv",
    "WS_EER": "bis_bulk_eer.csv",
}


def zipped(*texts: str) -> bytes:
    held = io.BytesIO()
    with zipfile.ZipFile(held, "w") as archive:
        for n, text in enumerate(texts):
            archive.writestr(f"{n}.csv", text)
    return held.getvalue()


def serve(router: respx.MockRouter, dataflow: str) -> respx.Route:
    return router.get(f"{BULK}/{dataflow}_csv_flat.zip").mock(
        return_value=httpx.Response(200, content=zipped(fixture(FILES[dataflow])))
    )


def declared(settings: ObliskConfig, series_id: str) -> SeriesSpec:
    return MacroCatalog.from_settings(settings).specs[series_id]


@pytest.mark.parametrize(
    "answer", [{"return_value": httpx.Response(503)}, {"side_effect": httpx.ConnectError("gone")}]
)
async def test_while_the_bis_api_does_not_answer_its_files_are_read_each_once(
    shipped_settings: ObliskConfig, client: httpx.AsyncClient, answer: dict[str, Any]
) -> None:
    fetcher = BisFetcher(shipped_settings, client, no_retries(shipped_settings))
    with respx.mock as router:
        api = router.get(url__startswith=BIS).mock(**answer)
        files = {dataflow: serve(router, dataflow) for dataflow in FILES}
        found = {
            name: await fetcher.fetch(declared(shipped_settings, name), SINCE)
            for name in ("BIS_CBPOL_CH", "BIS_CBPOL_SE", "BIS_CPI_CH", "BIS_EER_US")
        }
    assert api.call_count == 1  # the run's other series do not wait for it again
    assert {name: route.call_count for name, route in files.items()} == dict.fromkeys(FILES, 1)
    assert found["BIS_CBPOL_CH"][-1] == Fetched(date(2026, 12, 21), 0.0, None, "368")
    assert [row.value for row in found["BIS_CBPOL_SE"]] == [None, None, 2.0]  # a weekend's NaN
    assert found["BIS_CPI_CH"] == [  # not the index of the same country
        Fetched(date(2026, 10, 1), 1.456053, None, "771"),
        Fetched(date(2026, 11, 1), 1.397518, None, "771"),
    ]
    # The unit is stated once for the series, on a row of its own.
    assert found["BIS_EER_US"][-1] == Fetched(date(2026, 11, 1), 104.65, None, "882")
    for name, rows in found.items():
        assert {row.units for row in rows} == {declared(shipped_settings, name).units}


async def test_a_file_is_read_from_the_window_s_first_day(
    shipped_settings: ObliskConfig, client: httpx.AsyncClient
) -> None:
    fetcher = BisFetcher(shipped_settings, client, no_retries(shipped_settings))
    with respx.mock as router:
        router.get(url__startswith=BIS).mock(return_value=httpx.Response(503))
        serve(router, "WS_LONG_CPI")
        rows = await fetcher.fetch(
            declared(shipped_settings, "BIS_CPI_CH"), Window(date(2026, 11, 1), SINCE.today)
        )
    assert [row.reference_date for row in rows] == [date(2026, 11, 1)]


async def test_a_key_the_bis_refuses_is_its_own_fault_and_the_api_is_still_asked(
    shipped_settings: ObliskConfig, client: httpx.AsyncClient
) -> None:
    fetcher = BisFetcher(shipped_settings, client, no_retries(shipped_settings))
    with respx.mock as router:
        router.get(f"{BIS}/WS_CBPOL/D.CH").mock(return_value=httpx.Response(404, text="no key"))
        router.get(f"{BIS}/WS_CBPOL/D.JP").mock(
            return_value=httpx.Response(200, text=fixture("bis_cbpol_jp.csv"))
        )
        with pytest.raises(UpstreamError, match="BIS_CBPOL_CH returned HTTP 404: no key"):
            await fetcher.fetch(declared(shipped_settings, "BIS_CBPOL_CH"), SINCE)
        assert await fetcher.fetch(declared(shipped_settings, "BIS_CBPOL_JP"), SINCE)


async def test_when_the_file_fails_too_the_series_fails_and_says_both(
    shipped_settings: ObliskConfig, client: httpx.AsyncClient
) -> None:
    fetcher = BisFetcher(shipped_settings, client, no_retries(shipped_settings))
    with respx.mock as router:
        router.get(url__startswith=BIS).mock(return_value=httpx.Response(503))
        router.get(f"{BULK}/WS_CBPOL_csv_flat.zip").mock(return_value=httpx.Response(404))
        with pytest.raises(UpstreamError, match=r"returned HTTP 503\) returned HTTP 404"):
            await fetcher.fetch(declared(shipped_settings, "BIS_CBPOL_CH"), SINCE)
        serve(router, "WS_LONG_CPI")
        with pytest.raises(UpstreamError, match=r"holds no series M\.JP\.771"):
            await fetcher.fetch(declared(shipped_settings, "BIS_CPI_JP"), SINCE)


HEADER = "ACTION,FREQ:Frequency,REF_AREA:Area,TIME_PERIOD:Time,OBS_VALUE:Value,UNIT_MEASURE:Unit\n"


@pytest.mark.parametrize(
    ("content", "why"),
    [
        (b"<html>", "is not a zipped CSV"),
        (zipped("a", "b"), "holds 2 files"),
        (zipped(""), "has no column ACTION, TIME_PERIOD, OBS_VALUE, UNIT_MEASURE"),
        (zipped("ACTION,TIME_PERIOD,OBS_VALUE\n"), "has no column UNIT_MEASURE"),
        (zipped(HEADER + "I,D: Daily,CH: Switzerland,2026-12-21\n"), "a row of 4 columns, not 6"),
    ],
)
def test_a_file_of_another_shape_is_refused(content: bytes, why: str) -> None:
    with pytest.raises(UpstreamError, match=why):
        read_bulk(content, ["D.CH"], start=SINCE.start, what="the file")


def test_a_row_s_own_unit_stands_and_a_period_that_is_none_is_left_out() -> None:
    text = (
        HEADER
        + "I,,CH: Switzerland,,,1: One\n"
        + "I,,JP: Japan,,,2: Two\n"
        + "I,D: Daily,CH: Switzerland,,,\n"
        + "I,D: Daily,CH: Switzerland,2026-12-22,5,368: Per cent\n"
        + "I,D: Daily,CH: Switzerland,2026-12-21,4,\n"
        + "I,D: Daily,CH: Switzerland,2026-W52,3,\n"
    )
    found = read_bulk(zipped(text), ["D.CH"], start=SINCE.start, what="the file")
    assert found == {"D.CH": [(date(2026, 12, 21), 4.0, "1"), (date(2026, 12, 22), 5.0, "368")]}


async def test_the_taiwan_dollar_is_stored_as_the_rates_read_it(
    shipped_settings: ObliskConfig, client: httpx.AsyncClient, worker: StoreWorker, store: Store
) -> None:
    """FRED's recorded words for its unit, through the collector, to a value in euros."""

    def observations(request: httpx.Request) -> httpx.Response:
        rows = [{"realtime_start": "2026-10-19", "date": "2026-10-16", "value": "32.0"}]
        return httpx.Response(200, json={"observations": rows})

    fetcher = FredFetcher(shipped_settings, client, no_retries(shipped_settings), "key")
    answer = fixture("fred_dextaus_series.json")
    with respx.mock as router:
        fred_routes(router, observations)
        router.get(FRED).mock(return_value=httpx.Response(200, json=answer))
        run = await pull(shipped_settings, worker, {"fred": fetcher}).run("fred", only={"DEXTAUS"})
    assert run.status == "ok", run.outcomes
    stored = repos.macro_series(store, "DEXTAUS", as_of=TODAY, source="fred").latest
    assert stored is not None
    assert (stored.value, stored.units) == (32.0, "TWD per USD")
    repos.upsert_macro(store, [reading("EURUSD", 1.25, on=TODAY)])
    worth = BaseRates(store, shipped_settings, as_of=TODAY).to_base("TWD")
    assert worth is not None
    assert float(worth) == pytest.approx(1 / 32 / 1.25)


async def test_a_series_worded_its_own_way_still_fails_when_its_unit_changes(
    shipped_settings: ObliskConfig, worker: StoreWorker
) -> None:
    collector = pull(shipped_settings, worker, {})
    taiwan = declared(shipped_settings, "DEXTAUS")
    for units in ("U.S. $ to 1 Taiwan $", "TWD per USD"):
        with pytest.raises(UnitsChangedError, match=r"declares 'Taiwan \$ to 1 U\.S\. \$'"):
            collector.observations(taiwan, [Fetched(TODAY, 32.0, TODAY, units)], NOW)
