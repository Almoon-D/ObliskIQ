"""The service assembled over the fake broker, on a simulated clock.

The order path is the one the service runs (``execution.runtime.assemble``), over the order rig's
read client, store and wall clock; the service is built by ``orchestration.assemble.build_service``.
:class:`SimClock` jumps the wall clock to each moment the service sleeps until, so days of the
service run in milliseconds. :func:`three_fund_core` makes the core a banded variant of three funds
the fake broker quotes (one of them in dollars, so a cycle converts), and :func:`skeleton_market`
gives the fake broker what that book needs: quotes for its three vehicles and the EUR.USD pair,
contract search rows, cash and a NAV.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import asyncio
import dataclasses
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from fake_broker import EURUSD, FakeBroker
from order_rig import WallClock, whatif_answer
from vehicle_rig import with_checks

from obliskiq.calendars.service import Calendars
from obliskiq.config import ObliskConfig
from obliskiq.config.schema_core import BandedWeightsVariant
from obliskiq.domain.enums import AssetClass
from obliskiq.execution.runtime import OrderPath, assemble
from obliskiq.jurisdiction import load_profile
from obliskiq.orchestration.assemble import build_service
from obliskiq.orchestration.service import AlertHooks, Service
from obliskiq.reporting.alerts import AlertBook
from obliskiq.reporting.names import Names
from obliskiq.reporting.record import Told
from obliskiq.reporting.reporter import Reporter

#: The three funds the test core holds (config/universe.yaml).
IWDA, EMIM, IBGM = 78999785, 153454120, 43614383
#: The test core's variant: three roles at Session 6's weights, kept within the core's bands.
THREE_FUNDS = "three funds"
THREE_FUND_WEIGHTS = {
    "world_equity": Decimal("0.18"),
    "em_equity": Decimal("0.14"),
    "euro_govt_intermediate": Decimal("0.68"),
}
#: The venues the service's calendars cover: the universe directory's and the jobs' anchors.
SERVICE_VENUES = (
    "XAMS",
    "XBRU",
    "XCSE",
    "XETR",
    "XHKG",
    "XLIS",
    "XLON",
    "XMAD",
    "XMIL",
    "XNAS",
    "XNYS",
    "XOSL",
    "XPAR",
    "XSTO",
    "XSWX",
    "XTAE",
    "XTKS",
    "XTSE",
    "XWBO",
)


class SimClock:
    """The service's clock over the rig's wall clock: sleeping jumps to the moment. ``asleep``:
    the seconds of it the machine did not run."""

    def __init__(self, wall: WallClock) -> None:
        self.wall = wall
        self.asleep = 0.0

    def now(self) -> datetime:
        return self.wall.now

    def awake_seconds(self) -> float:
        return self.wall.now.timestamp() - self.asleep

    async def sleep_until(self, moment: datetime, stop: asyncio.Event) -> None:
        await asyncio.sleep(0)
        if not stop.is_set() and moment > self.wall.now:
            self.wall.now = moment


@dataclass
class RecordingNotifier:
    """Keeps every message instead of sending it; ``fail`` makes sends fail."""

    sent: list[tuple[str, str]] = field(default_factory=list)
    files: list[tuple[str, Path]] = field(default_factory=list)
    told: list[Told | None] = field(default_factory=list)
    captions: list[str | None] = field(default_factory=list)
    fail: bool = False

    async def send(self, subject: str, body: str, *, told: Told | None = None) -> bool:
        if self.fail:
            return False
        self.sent.append((subject, body))
        self.told.append(told)
        return True

    async def send_document(self, caption: str, path: Path, *, told: str | None = None) -> bool:
        if self.fail:
            return False
        self.files.append((caption, path))
        self.captions.append(told)
        return True

    def subjects(self) -> list[str]:
        return [subject for subject, _ in self.sent]

    def digest(self) -> str:
        """The body of the last daily digest (the scoreboard's reports follow it)."""
        return [body for subject, body in self.sent if subject.startswith("ObliskIQ daily digest")][
            -1
        ]

    def heard(self, subject: str) -> list[Told | None]:
        """What the owner was told in each message whose record starts with ``subject``."""
        said = zip(self.subjects(), self.told, strict=True)
        return [told for written, told in said if written.startswith(subject)]

    def alerts(self, kind: str) -> list[str]:
        return [body for subject, body in self.sent if subject == f"ObliskIQ alert: {kind}"]


#: Each instrument's currency, for the whatif's cost.
CURRENCY = {IWDA: "USD", EMIM: "EUR", IBGM: "EUR", EURUSD: "USD"}


def whatif_in_currency(order: dict[str, Any]) -> dict[str, Any]:
    """A whatif that costs the order at its limit in its instrument's currency."""
    conid = int(order.get("conid") or str(order.get("conidex")).split("@")[0])
    size = Decimal(str(order.get("quantity", 1)))
    cost = size * Decimal(str(order.get("price", 1)))
    return whatif_answer(f"{cost:.2f}", CURRENCY.get(conid, "USD"))


def three_fund_core(settings: ObliskConfig) -> ObliskConfig:
    """The settings whose core runs :data:`THREE_FUNDS`: IWDA, EMIM and IBGM are the only
    instruments that fill a core role, and ETFs on London and Amsterdam are verified, so each is
    its role's one proposable vehicle."""
    if settings.core.variant == THREE_FUNDS:
        return settings
    held = {IWDA, EMIM, IBGM}
    universe = settings.universe
    instruments = [
        i
        if i.conid in held
        else i.model_copy(update={"exposures": i.exposures.model_copy(update={"core_roles": []})})
        for i in universe.instruments
    ]
    variant = BandedWeightsVariant(strategy="banded_weights", weights=THREE_FUND_WEIGHTS)
    core = settings.core.model_copy(
        update={
            "variant": THREE_FUNDS,
            "variants": {**settings.core.variants, THREE_FUNDS: variant},
        }
    )
    chosen = settings.model_copy(
        update={
            "core": core,
            "universe": universe.model_copy(update={"instruments": instruments}),
        }
    )
    return with_checks(chosen, (AssetClass.ETF, "XLON"), (AssetClass.ETF, "XAMS"))


def skeleton_market(broker: FakeBroker, *, usd: str = "20000") -> None:
    """Quotes, contract search rows, whatifs, cash in euros and dollars and a NAV for the
    three funds."""
    broker.whatif_for = whatif_in_currency
    broker.quote(IWDA, bid="146.50", ask="146.60", last="146.55", sigma="15%")
    broker.quote(EMIM, bid="46.40", ask="46.44", last="46.42", sigma="18%")
    broker.quote(IBGM, bid="177.40", ask="177.60", last="177.50", sigma="5%")
    broker.quote(EURUSD, bid="1.1649", ask="1.1651", last="1.165", sigma="8%")
    broker.contracts.update(
        {
            IWDA: ("IWDA", "LSEETF", "USD"),
            EMIM: ("EMIM", "AEB", "EUR"),
            IBGM: ("IBGM", "AEB", "EUR"),
        }
    )
    broker.cash = {"EUR": (Decimal(10000), None), "USD": (Decimal(usd), Decimal("0.86"))}
    broker.nav = Decimal(100000)
    broker.marks.update({IWDA: Decimal("146.55"), EMIM: Decimal("46.42"), IBGM: Decimal("177.5")})


@dataclass
class ServiceRig:
    rig: Any
    path: OrderPath
    service: Service
    notifier: RecordingNotifier
    reporter: Reporter
    hooks: AlertHooks
    clock: SimClock

    @property
    def broker(self) -> FakeBroker:
        return self.rig.broker  # type: ignore[no-any-return]

    def placed(self) -> list[dict[str, Any]]:
        return self.broker.securities()

    def conversions(self) -> list[dict[str, Any]]:
        return self.broker.conversions()

    def fill_working(self) -> None:
        """The broker fills every working security order at its limit."""
        for order in self.broker.live():
            if order.sec_type != "CASH":
                self.broker.fill(order.order_id, price=str(order.price))


def build_service_rig(
    rig: Any,
    settings: ObliskConfig,
    calendars: Calendars,
    repo_root: Path,
    *,
    keep_session: bool = False,
    notifier: RecordingNotifier | None = None,
    collect: bool = False,
    http: httpx.AsyncClient | None = None,
    secrets: Callable[[str], str | None] | None = None,
) -> ServiceRig:
    """The service over ``rig``'s client and store, with ``settings`` and ``calendars``. Its
    collection jobs are off unless ``collect``: the fake broker serves no market history. With
    ``http`` it runs the sources, reads the halt feed and runs the analyst through it (and reads no
    earnings); ``secrets`` resolves the credentials they name."""
    settings = three_fund_core(settings)
    if not collect:
        schedule = settings.collectors.schedule.model_copy(update={"enabled": False})
        collectors = settings.collectors.model_copy(update={"schedule": schedule})
        settings = settings.model_copy(update={"collectors": collectors})
    clock = SimClock(rig.clock)
    notifier = notifier if notifier is not None else RecordingNotifier()
    reporter = Reporter(
        notifier,
        AlertBook(rig.data_dir / settings.paths.alert_state),
        language=settings.reporting.language,
        zone=ZoneInfo(settings.reporting.timezone),
    )
    hooks = AlertHooks(reporter, now=clock.now)

    async def fills_conversions(seconds: float) -> None:
        rig.clock.advance(seconds)
        for order in rig.broker.live():
            if order.sec_type == "CASH":
                rate = "1.1651" if order.conid == EURUSD else str(order.price)
                rig.broker.fill(order.order_id, price=rate)

    path = assemble(
        settings,
        client=rig.ibkr,
        worker=rig.worker,
        profile=load_profile(repo_root / "config", "es"),
        data_dir=rig.data_dir,
        calendars=calendars,
        alert=hooks.order,
        now=rig.clock,
        sleep=fills_conversions,
    )
    if not keep_session:
        path = dataclasses.replace(path, session=None)
    hooks.attach(path.worker, Names.of(path.directory, settings))
    service = build_service(
        settings,
        path=path,
        reporter=reporter,
        hooks=hooks,
        clock=clock,
        http=http,
        secrets=secrets,
        earnings=lambda _symbol, _limit: [],
    )
    return ServiceRig(rig, path, service, notifier, reporter, hooks, clock)
