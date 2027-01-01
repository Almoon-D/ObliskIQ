"""Capital, cash flows and tax over the order rig: the capital reader, the live tax book, owner
questions, the intent maker and the reservation planner, wired as ``orchestration/parts.py`` wires
them over an order path.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from obliskiq.capital.core_value import CoreStrategyValue
from obliskiq.capital.managed import CapitalReader
from obliskiq.capital.planner import ReservationPlanner
from obliskiq.capital.questions import OwnerQuestions
from obliskiq.capital.strategy import DefaultStrategyValue, StrategyValue
from obliskiq.capital.valuation import Valuer
from obliskiq.config import ObliskConfig
from obliskiq.decision.breakers import Breakers
from obliskiq.decision.core_vehicles import CoreVehicleChooser
from obliskiq.decision.rebalance_core import CoreRebalancer
from obliskiq.decision.swap_partners import SwapPartners
from obliskiq.decision.vehicle_selector import VehicleSelector
from obliskiq.domain.enums import AssetClass, InstrumentRole
from obliskiq.domain.instrument import Instrument
from obliskiq.domain.market import Bar
from obliskiq.execution.instruments import InstrumentDirectory, UniverseDirectory
from obliskiq.execution.intent_maker import IntentMaker
from obliskiq.execution.pricing import Pricer
from obliskiq.jurisdiction import ELIGIBILITY_POLICIES, TAX_POLICIES, load_profile
from obliskiq.orchestration.parts import CapitalParts
from obliskiq.quant.costs import CostBook
from obliskiq.store import repos
from obliskiq.store.db import Store
from obliskiq.tax.book import TaxBook

REPO = Path(__file__).resolve().parents[2]


def capital_parts(
    rig: Any,
    settings: ObliskConfig | None = None,
    *,
    directory: InstrumentDirectory | None = None,
    strategy: StrategyValue | None = None,
    jurisdiction: str = "es",
    config_dir: Path | None = None,
) -> CapitalParts:
    chosen = settings if settings is not None else rig.settings
    described = directory if directory is not None else UniverseDirectory.from_settings(chosen)
    valuer = Valuer(chosen, reader=rig.reader, directory=described)
    capital = CapitalReader(
        chosen,
        reader=rig.reader,
        directory=described,
        worker=rig.worker,
        valuer=valuer,
        now=rig.clock,
    )
    profile = load_profile(config_dir or REPO / "config", jurisdiction)
    tax = TaxBook(
        chosen,
        TAX_POLICIES.resolve(profile, chosen),
        worker=rig.worker,
        directory=described,
        broker_profile=rig.modes.profile,
        now=rig.clock,
    )
    maker = IntentMaker(
        chosen,
        reader=rig.reader,
        contracts=rig.ibkr.contracts,
        directory=described,
        calendars=rig.calendars,
        book=rig.book,
        pricer=Pricer(chosen),
        now=rig.clock,
    )
    questions = OwnerQuestions(rig.worker, now=rig.clock)
    value = CoreStrategyValue(DefaultStrategyValue(chosen.capital))
    planner = ReservationPlanner(
        chosen,
        capital=capital,
        tax=tax,
        costs=CostBook.from_config(chosen),
        calendars=rig.calendars,
        strategy=strategy or value,
        worker=rig.worker,
        maker=maker,
        questions=questions,
        kill=rig.kill,
        now=rig.clock,
    )
    breakers = Breakers(chosen, capital=capital, worker=rig.worker, now=rig.clock)
    return CapitalParts(capital, tax, questions, planner, maker, value, breakers)


def make_rebalancer(rig: Any, settings: ObliskConfig | None = None, **kw: Any) -> CoreRebalancer:
    """The core's rebalancer over the rig, wired as ``orchestration.assemble.build_rebalancer``
    wires it."""
    chosen = settings if settings is not None else rig.settings
    directory = kw.pop("directory", UniverseDirectory.from_settings(chosen))
    parts = capital_parts(rig, chosen, directory=directory)
    profile = load_profile(REPO / "config", "es")
    policy = TAX_POLICIES.resolve(profile, chosen)
    selector = VehicleSelector(chosen, ELIGIBILITY_POLICIES.resolve(profile, chosen), policy)
    return CoreRebalancer(
        chosen,
        capital=parts.capital,
        directory=directory,
        calendars=rig.calendars,
        worker=rig.worker,
        maker=parts.maker,
        costs=CostBook.from_config(chosen),
        kill=rig.kill,
        tax=kw.pop("tax", parts.tax),
        chooser=CoreVehicleChooser(chosen, selector, SwapPartners(chosen, policy)),
        breakers=parts.breakers,
        value=kw.pop("value", parts.value),
        correlations=kw.pop("correlations", None),
        now=rig.clock,
    )


def reserve_alone(settings: ObliskConfig) -> ObliskConfig:
    """``settings`` whose thesis book has no share, so the core keeps the satellite's budget."""
    thesis = settings.thesis.model_copy(update={"capital_share": Decimal(0)})
    return settings.model_copy(update={"thesis": thesis})


def store_close(
    store: Store,
    conid: int,
    close: float,
    on: date,
    *,
    currency: str = "EUR",
    volume: float | None = None,
) -> None:
    """One collected close of ``conid``, described to the store as a fund in ``currency``."""
    repos.upsert_instrument(
        store,
        Instrument(
            conid=conid, symbol=f"C{conid}", listing_exchange="AEB", currency=currency,
            asset_class=AssetClass.ETF, domicile=None, ucits=None, kid_status=None,
            share_class=None, lot_size=None, option_exchange=None, history_exchange=None,
            roles=frozenset({InstrumentRole.DATA}), superseded_by=None,
            created_at=datetime(2024, 1, 2, tzinfo=UTC), superseded_at=None,
        ),
    )  # fmt: skip
    repos.upsert_bars(
        store,
        [
            Bar(
                conid=conid, session_date=on, open=None, high=None, low=None, close=close,
                volume=volume, source="test",
            )
        ],
    )  # fmt: skip
