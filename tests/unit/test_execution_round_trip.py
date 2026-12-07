"""``obliskiq preflight --round-trip`` on the fake broker: one product bought at the touch and sold
straight back, a long option resolved from the contract search, and the failure branches (the
allowlist, the mode, a delayed quote, a buy or sale that does not fill, no option in the window).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import dataclasses
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fake_broker import EURUSD
from order_rig import EXPIRY, OPTION, STOCK, whatif_answer

from obliskiq.config.loader import load_config
from obliskiq.domain.enums import AssetClass, OptionRight
from obliskiq.domain.orders import ExecutionMode
from obliskiq.errors import ObliskError
from obliskiq.execution.round_trip import RoundTrip
from obliskiq.execution.runtime import OrderPath
from obliskiq.ibkr.models import ContractInfo, ContractMatch, ContractSection, OptionStrikes
from obliskiq.jurisdiction import load_profile

REPO = Path(__file__).resolve().parents[2]


def path_of(rig: Any) -> OrderPath:
    """The order path the command assembles, over the rig's parts, testing STOCK."""
    execution_test = rig.settings.ibkr.preflight.execution_test.model_copy(
        update={"conid": STOCK, "fill_timeout_seconds": 30}
    )
    preflight = rig.settings.ibkr.preflight.model_copy(update={"execution_test": execution_test})
    ibkr = rig.settings.ibkr.model_copy(update={"preflight": preflight})
    return OrderPath(
        settings=rig.settings.model_copy(update={"ibkr": ibkr}),
        client=rig.ibkr,
        orders=rig.client,
        worker=rig.worker,
        book=rig.book,
        modes=rig.modes,
        kill=rig.kill,
        boundary=rig.boundary,
        gate=rig.gate,
        coordinator=rig.coordinator,
        reader=rig.reader,
        directory=rig.directory,
        calendars=rig.calendars,
        approvals=rig.approvals,
        flattener=rig.flattener,
        pricer=rig.pricer,
        currency=rig.currency,
        protective=rig.protective,
        reconciler=rig.reconciler,
        executor=rig.executor,
        data_dir=rig.data_dir,
        profile=load_profile(REPO / "config", "es"),
    )


def filling(rig: Any, *, sec_type: str, price: str) -> Any:
    """A wait during which the broker fills the working orders of ``sec_type``."""

    async def sleep(seconds: float) -> None:
        rig.clock.advance(seconds)
        for order in rig.broker.live():
            if order.sec_type == sec_type and order.order_type == "LMT":
                rig.broker.fill(order.order_id, price=price)

    return sleep


def trip_path(rig: Any, *, conids: tuple[int, ...] = (STOCK,)) -> OrderPath:
    path = path_of(rig)
    preflight = path.settings.ibkr.preflight
    round_trip = preflight.round_trip.model_copy(
        update={"conids": list(conids), "option_underlyings": [STOCK], "option_max_days": 120}
    )
    ibkr = path.settings.ibkr.model_copy(
        update={"preflight": preflight.model_copy(update={"round_trip": round_trip})}
    )
    return dataclasses.replace(path, settings=path.settings.model_copy(update={"ibkr": ibkr}))


@pytest.fixture
def rig(order_rig: Any) -> Any:
    order_rig.ready()
    order_rig.broker.cash["USD"] = (Decimal(0), Decimal("0.86"))
    order_rig.broker.whatif_answer = whatif_answer("50.00", "USD")
    order_rig.broker.contracts = {STOCK: ("STK1", "NYSE", "USD")}
    order_rig.broker.quote(EURUSD, bid="1.1649", ask="1.1651", last="1.165", sigma="8%")
    order_rig.make_execution(sleep=filling(order_rig, sec_type="CASH", price="1.1645"))
    return order_rig


def steps(report: Any) -> dict[str, Any]:
    return {step.name: step for step in report.steps}


def tripper(
    rig: Any,
    conid: int = STOCK,
    *,
    right: OptionRight | None = None,
    sec_type: str = "STK",
    fills: bool = True,
    conids: tuple[int, ...] = (STOCK,),
) -> RoundTrip:
    sleep = filling(rig, sec_type=sec_type if fills else "", price="100.1")
    return RoundTrip(trip_path(rig, conids=conids), conid, right=right, now=rig.clock, sleep=sleep)


async def test_a_share_is_bought_and_sold_straight_back(rig: Any) -> None:
    report = await tripper(rig).run()
    found = steps(report)
    assert report.ok, report.render()
    assert "real" in found["quote"].detail or "status" in found["quote"].detail
    assert found["(a) conversion"].ok
    assert "placed 1 at 100.1" in found["(b) buy"].detail
    assert "stop" not in found["(b) buy"].detail
    assert "Filled" in found["buy fill"].detail
    assert found["sale"].ok
    assert found["sale"].detail.startswith("1 at")
    assert "Filled" in found["sale fill"].detail
    assert rig.broker.positions[STOCK][0] == Decimal(0)


async def test_a_conid_outside_the_allowlist_is_refused(rig: Any) -> None:
    report = await tripper(rig, conids=(OPTION,)).run()
    assert not steps(report)["allowlist"].ok
    assert rig.broker.placements == []


async def test_the_round_trip_needs_paper_mode(rig: Any) -> None:
    await rig.modes.downgrade(ExecutionMode.SHADOW, actor="test", reason="test")
    report = await tripper(rig).run()
    assert "shadow" in steps(report)["mode"].detail
    assert rig.broker.placements == []


async def test_a_quote_the_policy_refuses_stops_it_before_the_buy(rig: Any) -> None:
    rig.broker.quote(STOCK, availability="ZB")
    report = await tripper(rig).run()
    found = steps(report)
    assert not found["quote"].ok
    assert "policy refuses" in found["quote"].detail
    assert rig.broker.placements == []


async def test_a_buy_that_does_not_fill_is_cancelled(rig: Any) -> None:
    report = await tripper(rig, fills=False).run()
    found = steps(report)
    assert not found["buy fill"].ok
    assert found["buy cancelled"].ok
    assert "sale" not in found
    assert rig.broker.live() == []


async def test_a_sale_that_does_not_fill_is_cancelled_and_the_unit_stays(rig: Any) -> None:
    trip = tripper(rig)
    sells = {"done": False}

    async def buy_fills_only(seconds: float) -> None:
        rig.clock.advance(seconds)
        for order in rig.broker.live():
            if order.sec_type == "CASH":
                rig.broker.fill(order.order_id, price="1.1645")
            elif order.order_type == "LMT" and order.side == "BUY":
                rig.broker.fill(order.order_id, price="100.1")
            else:
                sells["done"] = True

    trip._sleep = buy_fills_only
    report = await trip.run()
    found = steps(report)
    assert not found["sale fill"].ok
    assert found["sale cancelled"].ok
    assert "stays held" in found["sale cancelled"].detail
    assert rig.broker.positions[STOCK][0] == Decimal(1)


# ── the option ──


def option_search(
    rig: Any,
    monkeypatch: pytest.MonkeyPatch,
    *,
    expiry: date = EXPIRY,
    months: tuple[str, ...] = ("JAN27",),
    exchanges: tuple[str, ...] = ("SMART", "CBOE"),
    ladder: tuple[float, ...] = (90.0, 100.0, 110.0),
    multiplier: float | None = 100.0,
) -> None:
    secdef = rig.ibkr.secdef
    section = ContractSection(sec_type="OPT", months=months, exchanges=exchanges)
    match = ContractMatch(
        conid=STOCK,
        symbol="STK1",
        company_name=None,
        description="NYSE",
        sections=(section,),
        issuers=(),
    )

    async def search(symbol: str, **_: Any) -> list[ContractMatch]:
        return [match]

    async def strikes(conid: int, *, month: str, exchange: str, **_: Any) -> OptionStrikes:
        assert exchange == "CBOE"
        return OptionStrikes(call=ladder, put=ladder)

    async def contracts(conid: int, **kw: Any) -> list[ContractInfo]:
        assert kw["strike"] == 100.0
        return [
            ContractInfo(
                conid=OPTION,
                symbol="STK1",
                sec_type="OPT",
                exchange="CBOE",
                listing_exchange=None,
                underlying_conid=STOCK,
                valid_exchanges=(),
                currency="USD",
                company_name=None,
                trading_class=None,
                local_symbol="STK1 C100",
                multiplier=multiplier,
                maturity_date=expiry.strftime("%Y%m%d"),
            )
        ]

    monkeypatch.setattr(secdef, "search", search)
    monkeypatch.setattr(secdef, "strikes", strikes)
    monkeypatch.setattr(secdef, "option_contracts", contracts)


async def test_a_long_call_is_resolved_bought_and_sold(
    rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    option_search(rig, monkeypatch)
    rig.broker.quote(OPTION, bid="2.0", ask="2.1", last="2.05", sigma="30%", option=True)
    rig.broker.cash["USD"] = (Decimal(5000), Decimal("0.86"))
    rig.directory.instruments.pop(OPTION)
    report = await tripper(rig, right=OptionRight.CALL).run()
    found = steps(report)
    assert found["option"].ok, report.render()
    assert "STK1 2027-01-15 100 CALL" in found["option"].detail
    assert report.ok, report.render()
    assert "Filled" in found["sale fill"].detail
    described = rig.directory.describe(OPTION)
    assert described is not None
    assert described.asset_class is AssetClass.OPTION


async def test_no_option_in_the_window_is_reported(
    rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    option_search(rig, monkeypatch, expiry=date(2030, 1, 18))
    report = await tripper(rig, right=OptionRight.CALL).run()
    found = steps(report)
    assert not found["option"].ok
    assert "expires in" in found["option"].detail
    assert rig.broker.placements == []


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"months": ()}, "lists no option months"),
        ({"exchanges": ("SMART", "NOWHERE")}, "is mapped in ibkr_exchanges"),
        ({"ladder": ()}, "expires in"),
        ({"multiplier": None}, "states no multiplier"),
    ],
)
async def test_an_option_ibkr_cannot_name_is_reported(
    rig: Any, monkeypatch: pytest.MonkeyPatch, change: dict[str, Any], expected: str
) -> None:
    option_search(rig, monkeypatch, **change)
    report = await tripper(rig, right=OptionRight.PUT).run()
    found = steps(report)
    assert not found["option"].ok
    assert expected in found["option"].detail
    assert rig.broker.placements == []


async def test_an_option_needs_a_quote_on_its_underlying(
    rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    option_search(rig, monkeypatch)
    rig.broker.quotes.pop(STOCK, None)
    report = await tripper(rig, right=OptionRight.CALL).run()
    assert "no quote on STK1" in steps(report)["option"].detail


async def test_the_declared_option_venue_is_used(rig: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    option_search(rig, monkeypatch, exchanges=("SMART",))
    universe = type(rig.settings.universe)
    monkeypatch.setattr(universe, "pinned", lambda *_: SimpleNamespace(option_exchange="CBOE"))
    report = await tripper(rig, right=OptionRight.CALL).run()
    assert "on CBOE" in steps(report)["option"].detail


async def test_an_identity_mismatch_stops_it(rig: Any) -> None:
    rig.broker.contracts = {999: ("STK1", "NYSE", "USD")}
    report = await tripper(rig).run()
    assert not steps(report)["STK1 identity"].ok
    assert rig.broker.placements == []


async def test_a_broker_error_stops_it_and_says_why(
    rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def down(*_: Any, **__: Any) -> Any:
        raise ObliskError("the search is down")

    monkeypatch.setattr(rig.ibkr.secdef, "search", down)
    report = await tripper(rig).run()
    assert "the search is down" in steps(report)["stopped"].detail


async def test_no_quote_at_all_is_reported(rig: Any) -> None:
    rig.broker.quotes.pop(STOCK, None)
    report = await tripper(rig).run()
    found = steps(report)
    assert not found["quote"].ok
    assert "no quote" in found["quote"].detail


async def test_a_buy_with_no_limit_inside_the_collar_is_reported(
    rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_plan(self: Any, instrument: Any) -> str:
        return "no limit inside the collar: test"

    monkeypatch.setattr(RoundTrip, "_buy_plan", no_plan)
    report = await tripper(rig).run()
    assert "no limit inside the collar" in steps(report)["buy"].detail
    assert rig.broker.placements == []


async def test_a_failed_conversion_stops_it_before_the_buy(rig: Any) -> None:
    await rig.kill.turn_on(actor="owner", reason="drill")
    report = await tripper(rig).run()
    found = steps(report)
    assert not found["(a) conversion"].ok
    assert "(b) buy" not in found
    assert rig.broker.placements == []


async def test_a_sale_on_a_refused_quote_keeps_the_unit(rig: Any) -> None:
    trip = tripper(rig)

    async def fills_then_delays(seconds: float) -> None:
        rig.clock.advance(seconds)
        for order in rig.broker.live():
            if order.sec_type == "CASH":
                rig.broker.fill(order.order_id, price="1.1645")
            elif order.order_type == "LMT":
                rig.broker.fill(order.order_id, price="100.1")
                rig.broker.quote(STOCK, availability="ZB")

    trip._sleep = fills_then_delays
    report = await trip.run()
    found = steps(report)
    assert "Filled" in found["buy fill"].detail
    assert not found["sale"].ok
    assert "stays held" in found["sale"].detail


async def test_a_buy_the_gate_refuses_is_reported(rig: Any) -> None:
    rig.broker.whatif_for = lambda order: (
        {"error": "no trading permission", "amount": {}} if order.get("conid") != EURUSD else {}
    )
    report = await tripper(rig).run()
    found = steps(report)
    assert not found["(b) buy"].ok
    assert "refused" in found["(b) buy"].detail


async def test_a_refused_sale_is_reported(rig: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    async def refused(intent_id: Any) -> Any:
        return SimpleNamespace(placed=False, placement=None, detail="refused", refusal=None)

    monkeypatch.setattr(rig.coordinator, "place_exit", refused)
    report = await tripper(rig).run()
    found = steps(report)
    assert not found["sale"].ok
    assert "sale fill" not in found


async def test_positions_that_lag_the_fill_do_not_fail_the_round_trip(
    rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    trip = tripper(rig)
    stale = await trip._path.reader.positions()

    async def cached() -> Any:
        return stale

    monkeypatch.setattr(trip._path.reader, "positions", cached)
    report = await trip.run()
    found = steps(report)
    assert found["(d) reporting lag buy"].ok
    assert "positions not within" in found["(d) reporting lag buy"].detail


# ── the paper quote policy (owner ruling 2026-12-07) ──


def paper_policy(rig: Any) -> None:
    """The rig's gate and the round trip over the shipped paper quote policy."""
    shipped = load_config(REPO / "config").settings.execution.paper_quote_policy
    execution = rig.settings.execution.model_copy(update={"paper_quote_policy": shipped})
    rig.settings = rig.settings.model_copy(update={"execution": execution})
    rig.make_gate()
    rig.make_execution(sleep=filling(rig, sec_type="CASH", price="1.1645"))


async def test_a_delayed_option_is_bought_and_sold_on_paper(
    rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    option_search(rig, monkeypatch)
    rig.broker.quote(OPTION, availability="DP", bid="2.0", ask="2.1", last="2.05", option=True)
    rig.broker.quote(STOCK, availability="DP")
    rig.broker.cash["USD"] = (Decimal(5000), Decimal("0.86"))
    rig.directory.instruments.pop(OPTION)
    paper_policy(rig)
    report = await tripper(rig, right=OptionRight.CALL).run()
    found = steps(report)
    assert report.ok, report.render()
    assert found["quote"].detail.startswith("delayed quote")
    assert "Filled" in found["sale fill"].detail


async def test_without_the_paper_policy_a_delayed_option_is_refused(
    rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    option_search(rig, monkeypatch)
    rig.broker.quote(OPTION, availability="DP", bid="2.0", ask="2.1", last="2.05", option=True)
    rig.directory.instruments.pop(OPTION)
    report = await tripper(rig, right=OptionRight.CALL).run()
    assert "requires a real-time quote" in steps(report)["quote"].detail
    assert rig.broker.placements == []
