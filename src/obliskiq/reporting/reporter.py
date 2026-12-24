"""The reporter: alerts through the alert book to the notifier, and the service's reports.

The order path and the broker session raise alerts from synchronous hooks inside the event loop,
so :meth:`Reporter.push` only queues; :meth:`Reporter.flush` sends what is due. The service
flushes after each job and as soon as the keepalive raises something, so a failed re-login
reaches the owner within one heartbeat (DECISIONS D68). Each queued alert carries the job it was
raised in (``source``), which is how a condition clears when that job's next round no longer
raises it (:class:`~obliskiq.reporting.alerts.AlertBook`).

Every message goes to the notifier twice over: the English text the record keeps, and in
``language`` ``es`` the owner's short words. Words that cannot be made are logged and the owner
reads the English: a message is never lost to its wording.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC
from pathlib import Path
from zoneinfo import ZoneInfo

from ..config.schema_runtime import OwnerLanguage
from ..logging_setup import get_logger
from .alerts import Alert, AlertBook
from .notifier import Notifier
from .record import Told
from .wording import in_spanish, raised

log = get_logger("reporting")

#: The line that names an alert's order or security, empty when it has none.
type About = Callable[[Alert], Awaitable[str]]


@dataclass(frozen=True, slots=True)
class _Queued:
    alert: Alert
    source: str


class Reporter:
    """Alerts, summaries and digests to the owner, who reads them in ``language`` and on the
    clock of ``zone``."""

    def __init__(
        self,
        notifier: Notifier,
        book: AlertBook,
        *,
        language: OwnerLanguage = "en",
        zone: ZoneInfo | None = None,
    ) -> None:
        self._notifier = notifier
        self._language: OwnerLanguage = language
        self._zone = zone or ZoneInfo(UTC.tzname(None))
        self._about: About | None = None
        self._book = book
        self._queue: list[_Queued] = []
        self._raised: dict[str, set[str]] = {}

    @property
    def book(self) -> AlertBook:
        return self._book

    def name_with(self, about: About) -> None:
        """Name each alert's order or security to the owner with ``about``."""
        self._about = about

    def push(self, alert: Alert, source: str) -> None:
        """Queue an alert raised by ``source`` (synchronous, for the order path's hooks)."""
        self._queue.append(_Queued(alert, source))
        if alert.condition:
            self._raised.setdefault(source, set()).add(alert.key)

    async def flush(self) -> int:
        """Send every queued alert that is due. Returns how many were delivered."""
        queued, self._queue = self._queue, []
        delivered = 0
        for item in queued:
            alert = item.alert
            if not self._book.raised(alert, item.source):
                continue
            if await self._notifier.send(*raised(alert), told=await self._alert_words(alert)):
                delivered += 1
                if alert.condition:
                    self._book.sent(alert.key)
        return delivered

    async def _alert_words(self, alert: Alert) -> Told | None:
        if self._language == "en":
            return None
        about = ""
        if self._about is not None:
            try:
                about = await self._about(alert)
            except Exception:  # the name is a help, never a condition of the alert
                log.exception("an alert's order could not be named")
        return in_spanish(alert, self._zone, about=about)

    async def end_round(self, source: str) -> list[str]:
        """``source``'s round is over: send its alerts, and clear the conditions it held and no
        longer raised."""
        await self.flush()
        cleared = self._book.end_round(source, self._raised.pop(source, set()))
        for key in cleared:
            log.info("an alert's condition cleared", extra={"key": key, "source": source})
        return cleared

    async def report(self, subject: str, body: str, *, spanish: Callable[[], Told]) -> bool:
        """A run summary or a digest, and how to say it to the owner in Spanish."""
        return await self._notifier.send(subject, body, told=self._words(spanish))

    async def report_file(self, caption: str, path: Path, *, spanish: Callable[[], str]) -> bool:
        """A file for the owner: the daily dashboard."""
        return await self._notifier.send_document(caption, path, told=self._words(spanish))

    def _words[T](self, spanish: Callable[[], T]) -> T | None:
        if self._language == "en":
            return None
        try:
            return spanish()
        except Exception:  # the report still reaches the owner, in English
            log.exception("a report could not be put in the owner's words")
            return None
