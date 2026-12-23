"""The locked studies price their legs as they did when they were locked (DECISIONS D214): a fund's
size changes what the reserve pays for it, and no number a registration rests on. The figures were
computed on v1.13.1, before a fund declared its size.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from tests.support.core_rig import seed_vehicle

from obliskiq.config import ObliskConfig
from obliskiq.domain.enums import AssetClass
from obliskiq.domain.market import Bar
from obliskiq.domain.thesis import ThesisSource
from obliskiq.quant.costs import CostBook, OrderTerms
from obliskiq.research.prereg import (
    CrossSectionPrereg,
    ForwardBookPrereg,
    IdeaLedgerPrereg,
    Prereg,
    load_any,
)
from obliskiq.scoreboard import ledger
from obliskiq.scoreboard.h13_run import Valuer, twin_inputs
from obliskiq.scoreboard.ledger_path import CallPath, Leg, round_trip
from obliskiq.store import repos
from obliskiq.store.db import Store
from obliskiq.store.ledger import IdeaCall
from obliskiq.util.timeutil import utc_now

D = Decimal
FUND = 4001
DAY = date(2026, 10, 30)
#: 1,840 shares a day at 100: the 184,000 EUR a thin bond fund trades on Xetra.
SHARES = 1840.0


def _bars(store: Store, conid: int) -> None:
    repos.upsert_bars(
        store,
        [
            Bar(conid=conid, session_date=DAY - timedelta(days=n), open=None, high=None,
                low=None, close=100.0, volume=SHARES, source="t")
            for n in range(20)
        ],
    )  # fmt: skip


def _registration(repo_root: Path, name: str) -> object:
    return load_any(repo_root / "research" / "preregistrations" / f"{name}.md")


def test_the_studies_already_run_pay_the_tiers_they_registered(
    repo_root: Path, shipped_settings: ObliskConfig
) -> None:
    """Every vehicle of 4c, 4d and 4e, at the size its registration gives it: 0.2 % a leg from
    ten billion dollars, 1 % below it or unknown. None of them ever read a traded volume."""
    costs = CostBook.from_config(shipped_settings)
    seen = 0
    for lock in sorted((repo_root / "research" / "preregistrations").glob("*.lock")):
        found = load_any(lock.with_name(json.loads(lock.read_text())["file"]))
        if isinstance(found, Prereg):
            vehicles = found.spec.study.instruments
        elif isinstance(found, CrossSectionPrereg):
            vehicles = [found.spec.study.vehicle]
        else:
            continue
        for vehicle in vehicles:
            terms = OrderTerms(vehicle.venue, vehicle.asset_class, vehicle.currency, D(100), D(100))
            size = vehicle.market_cap_usd
            leg = costs.leg_cost(terms, side="buy", on=DAY, market_cap_usd=size)
            assert leg.spread_cost is not None
            assert leg.slippage_cost is not None
            deep = size is not None and size >= D("10000000000")
            assert leg.spread_cost + leg.slippage_cost == (D(20) if deep else D(100)), vehicle
            assert ("market_cap_unknown" in leg.unverified) == (size is None)
            seen += 1
    assert seen > 30


def test_h13s_twin_pays_what_it_paid(
    store: Store, repo_root: Path, shipped_settings: ObliskConfig
) -> None:
    """The twin's reference is a fund whose size is now declared: its leg still reads the
    listing's volume, as when H13 was locked."""
    found = _registration(repo_root, "thesis-book")
    assert isinstance(found, ForwardBookPrereg)
    reference = shipped_settings.portfolio_circuit_breaker.equity_reference_conid
    seed_vehicle(store, reference, "REF")
    _bars(store, reference)
    valuer = Valuer(store, shipped_settings, found.spec, as_of=DAY)
    made = twin_inputs(store, shipped_settings, valuer, venue_of=lambda _e: "XETR")
    assert not isinstance(made, str)
    paid = made[0].cost(D(50), D(100), "buy", DAY)
    assert paid is not None
    # 1 % of the tier, 3 EUR of commission, and an impact of 0.10 x sqrt(5,000 / 184,000).
    assert round(paid, 4) == D("135.4226")


def test_h14s_calls_on_a_fund_pay_what_they_paid(
    store: Store, repo_root: Path, shipped_settings: ObliskConfig
) -> None:
    found = _registration(repo_root, "idea-ledger")
    assert isinstance(found, IdeaLedgerPrereg)
    seed_vehicle(store, FUND, "FUND")
    _bars(store, FUND)
    cost = ledger.cost_model(store, shipped_settings, found.spec, lambda _e: "XETR")
    call = IdeaCall(
        thesis_id=1, conid=FUND, symbol="FUND", source=ThesisSource.ANALYST, segment="m@1",
        event_tags=(), rises=True, target=D(120), invalidation=D(90), horizon=DAY, probability=0.5,
        known_at=utc_now(),
    )  # fmt: skip
    path = CallPath("target", DAY - timedelta(days=5), DAY, None, D(100), D(100))
    # Two legs of the tier and its commission, and an impact of 0.10 x sqrt(10,000 / 184,000).
    assert cost(call, path) == pytest.approx(0.06762524)


def test_h15s_instruments_pay_what_they_paid(shipped_settings: ObliskConfig) -> None:
    """The replay reads no volume for a universe fund."""
    paid = round_trip(
        CostBook.from_config(shipped_settings),
        symbol="FUND",
        venue="XETR",
        asset_class=AssetClass.ETF,
        currency="EUR",
        trade_value=D(10_000),
        rate_to_base=D(1),
        buy=Leg(DAY, D(100), None),
        sell=Leg(DAY, D(100), None),
    )
    assert paid == pytest.approx(0.021)
