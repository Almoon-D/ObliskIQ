"""The split guard's round: one look (``decision/share_guard.py``) and what the owner hears of it.

A round runs first in every heartbeat and before the reconciliation of every decision cycle, so
what is compared with the broker, decided and sent is on today's shares. A look that fails is
logged and stops neither: the shares left alone before it stay so.

The heartbeat raises the messages, from what the store holds, so a split the nightly collection
found is told too: a split once, a share left alone once while it is
(``reporting/alerts.py``). Only of what the bot holds or has an open idea on.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Callable
from datetime import datetime, timedelta

from ..config.schema import ObliskConfig
from ..data.market.share_changes import watched
from ..decision.share_guard import ShareGuard
from ..domain.share_change import UNEXPLAINED
from ..logging_setup import get_logger
from ..reporting.alerts import Alert, Severity
from ..reporting.reporter import Reporter
from ..store import share_changes as repo
from ..store.worker import StoreWorker

log = get_logger("orchestration.share_guard")


class ShareRound:
    """Looks, and tells the owner what they must hear."""

    def __init__(
        self,
        settings: ObliskConfig,
        *,
        guard: ShareGuard,
        worker: StoreWorker,
        reporter: Reporter,
        now: Callable[[], datetime],
    ) -> None:
        self._tell_for = timedelta(days=settings.share_changes.tell_days)
        self._guard = guard
        self._worker = worker
        self._reporter = reporter
        self._now = now

    async def run(self, *, tell: str | None = None) -> None:
        """One round; it never raises. ``tell``: the job whose rounds hold the messages."""
        try:
            await self._guard.look()
        except Exception:  # the guard never stops the heartbeat or the cycle it runs in
            log.exception("the split guard's look failed")
        if tell is None:
            return
        try:
            await self._tell(tell)
        except Exception:
            log.exception("the splits could not be told")

    async def _tell(self, source: str) -> None:
        at = self._now()
        mine = await self._worker.run(watched, at=at)
        for changes in (await self._worker.run(repo.changes)).values():
            for change in changes:
                if change.conid not in mine or at - change.recorded_at > self._tell_for:
                    continue
                self._reporter.push(
                    Alert(
                        "shares.split",
                        f"shares.split:{change.change_id}",
                        f"conid {change.conid} split, {change.terms}, after the session of "
                        f"{change.last_session.isoformat()} ({change.detail}): its fills, levels "
                        "and stops are on the new shares",
                        Severity.INFO,
                        at,
                        case="reverse" if change.new_shares < change.old_shares else "",
                        facts={"new": str(change.new_shares), "old": str(change.old_shares)},
                        conid=change.conid,
                    ),
                    source,
                )
        for conid, doubt in (await self._worker.run(repo.open_doubts)).items():
            if conid not in mine:
                continue
            self._reporter.push(
                Alert(
                    "shares.doubt",
                    f"shares.doubt:{doubt.doubt_id}",
                    f"conid {conid} is left alone: {doubt.detail}",
                    Severity.WARNING,
                    at,
                    case=UNEXPLAINED if doubt.kind == UNEXPLAINED else "",
                    conid=conid,
                ),
                source,
            )
