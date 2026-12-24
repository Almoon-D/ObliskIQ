"""The off-hours alarm's round: one look (``decision/market_alarm.py``) and what the owner hears of
it.

A round runs at the start of every heartbeat, before the executor sends anything, and of every
decision cycle, before anything is decided. It never stops either: a look that fails is logged,
and the order path reads what the last one left (``decision/breakers.py: stored_report``).

**One message, not one a security.** Everything confirmed and not told yet goes in one message:
at once when an index fell, since that stops every buy, and otherwise at most once every
``message_gap_minutes``. A message that could not be delivered is tried again by the next round.
That no index has had a price for ``blind_alert_minutes`` is a condition, told once while it holds
(``reporting/alerts.py``); a heartbeat raises it and clears it.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from ..config.schema import ObliskConfig
from ..decision.market_alarm import Look, MarketAlarm
from ..domain.orders import ExecutionMode
from ..logging_setup import get_logger
from ..reporting import brief
from ..reporting.alerts import Alert, Severity
from ..reporting.reporter import Reporter
from ..store import market_alarm as repo
from ..store.market_alarm import INDEX
from ..store.worker import StoreWorker

log = get_logger("orchestration.market_alarm")


class AlarmRound:
    """Looks, and tells the owner what they must hear."""

    def __init__(
        self,
        settings: ObliskConfig,
        *,
        alarm: MarketAlarm,
        mode: Callable[[], Awaitable[ExecutionMode]],
        worker: StoreWorker,
        reporter: Reporter,
        now: Callable[[], datetime],
    ) -> None:
        self._config = settings.market_alarm
        self._zone = ZoneInfo(settings.reporting.timezone)
        self._alarm = alarm
        self._mode = mode
        self._worker = worker
        self._reporter = reporter
        self._now = now

    async def run(self, *, blind_to: str | None = None) -> None:
        """One round; it never raises. ``blind_to``: the job whose rounds hold the condition that
        no index has a price."""
        try:
            look = await self._alarm.look(await self._mode())
            await self._tell()
        except Exception:  # the alarm never stops the heartbeat or the cycle it runs in
            log.exception("the market alarm's look failed")
            return
        if blind_to is not None:
            self._blind(look, blind_to)

    async def _tell(self) -> None:
        """The falls in force the owner has not heard of, in one message."""
        at = self._now()
        untold = [f for f in await self._worker.run(repo.in_force, at=at) if f.told_at is None]
        if not untold:
            return
        told = await self._worker.run(repo.last_told)
        gap = timedelta(minutes=self._config.message_gap_minutes)
        if not any(f.kind == INDEX for f in untold) and told is not None and at - told < gap:
            return
        body = "\n".join(f"{fall.detail}. Held until {fall.until.isoformat()}." for fall in untold)
        delivered = await self._reporter.report(
            "ObliskIQ market alarm: "
            + ("new buys stopped" if any(f.kind == INDEX for f in untold) else "a holding fell"),
            f"{body}\nNothing is sold. `obliskiq alarm resume` ends the hold before.",
            spanish=lambda: brief.market_falls(untold, zone=self._zone),
        )
        if delivered:
            await self._worker.run(repo.mark_told, untold, at=at)

    def _blind(self, look: Look, source: str) -> None:
        since = look.blind_since()
        limit = timedelta(minutes=self._config.blind_alert_minutes)
        if since is None or look.at - since < limit:
            return
        why = "; ".join(f"{r.name}: {r.detail}" for r in look.readings if r.kind == INDEX)
        self._reporter.push(
            Alert(
                "market_alarm.blind",
                "market_alarm.blind",
                f"no index has had a reliable price since {since.isoformat()} ({why}): a fall "
                "would not be seen",
                Severity.WARNING,
                look.at,
                facts={"since": since},
            ),
            source,
        )
