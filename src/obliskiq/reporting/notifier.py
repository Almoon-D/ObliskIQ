"""The owner's channel: Telegram when it is configured, the log and the record always.

A message is written in English and in full. That text goes to the log and to the record
(``reporting/record.py``); Telegram gets the words the owner reads (``told``) when there are any.

Ported from Inversor-Inteligente's ``TelegramNotifier``
(modules/notifications/telegram_notifier.py) and the run summary's Telegram packaging
(``run_summary.to_telegram_html``): the Bot API's
``sendMessage`` in HTML mode, the text escaped, the headline bold, a long message split under
Telegram's cap. As in the legacy delivery, a send **never raises**: a failure is logged and
reported as ``False``, so the bot's work never waits on its messenger. The bot token is part of
the request path, so no URL or exception text that could carry it is ever logged.

Without ``TELEGRAM_BOT_TOKEN`` and ``TELEGRAM_CHAT_ID`` the :class:`LogNotifier` writes every
message to the log and the record, which the unattended machine keeps.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import html
from pathlib import Path
from typing import Protocol

import httpx
from pydantic import SecretStr

from ..config.schema_runtime import ReportingConfig
from ..logging_setup import get_logger
from .record import MessageRecord, Told

log = get_logger("reporting.notifier")

TELEGRAM_API = "https://api.telegram.org"
HTTP_OK = 200
#: Telegram's limit on a document's caption, in characters.
CAPTION = 1024


class Notifier(Protocol):
    """Sends one message or one file; ``True`` when it was delivered (or, for the log, written).
    ``told``: the words the owner reads instead of the English ones the record keeps."""

    async def send(self, subject: str, body: str, *, told: Told | None = None) -> bool: ...

    async def send_document(self, caption: str, path: Path, *, told: str | None = None) -> bool: ...


def to_telegram_html(subject: str, body: str, *, chunk: int) -> list[str]:
    """Escape for Telegram's HTML mode, bold the subject, and split under ``chunk`` characters
    at line ends; nothing is lost (legacy run_summary.to_telegram_html)."""
    text = f"<b>{html.escape(subject)}</b>\n\n{html.escape(body)}"
    chunks: list[str] = []
    current = ""
    for line in text.split("\n"):
        while len(line) > chunk:  # a single line beyond the cap is cut, not dropped
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:chunk])
            line = line[chunk:]
        if current and len(current) + len(line) + 1 > chunk:
            chunks.append(current)
            current = ""
        current += line + "\n"
    if current.strip():
        chunks.append(current)
    return chunks


def _log_message(subject: str, body: str) -> None:
    log.warning("owner message", extra={"subject": subject, "body": body})


def _log_file(caption: str, path: Path) -> None:
    log.warning("owner file", extra={"caption": caption, "path": str(path)})


def _record_file(
    record: MessageRecord, caption: str, path: Path, told: str | None, *, delivered: bool | None
) -> None:
    shown = None if told is None else Told(told, "")
    record.write(caption, f"file: {path.name}", told=shown, delivered=delivered)


class LogNotifier:
    """Every message to the log and the record: the channel that works with nothing configured."""

    def __init__(self, record: MessageRecord | None = None) -> None:
        self._record = record or MessageRecord()

    async def send(self, subject: str, body: str, *, told: Told | None = None) -> bool:
        _log_message(subject, body)
        self._record.write(subject, body, told=told, delivered=None)
        return True

    async def send_document(self, caption: str, path: Path, *, told: str | None = None) -> bool:
        _log_file(caption, path)
        _record_file(self._record, caption, path, told, delivered=None)
        return True


class TelegramNotifier:
    """Messages through a Telegram bot to one chat, and to the log and the record as well."""

    def __init__(
        self,
        reporting: ReportingConfig,
        *,
        token: SecretStr,
        chat_id: SecretStr,
        client: httpx.AsyncClient | None = None,
        record: MessageRecord | None = None,
    ) -> None:
        telegram = reporting.telegram
        self._chunk = telegram.chunk_characters
        self._timeout = telegram.timeout_seconds
        self._token = token
        self._chat_id = chat_id
        self._client = client
        self._record = record or MessageRecord()

    async def send(self, subject: str, body: str, *, told: Told | None = None) -> bool:
        _log_message(subject, body)
        shown = told or Told(subject, body)
        delivered = await self._deliver(shown.subject, shown.body)
        self._record.write(subject, body, told=told, delivered=delivered)
        return delivered

    async def _deliver(self, subject: str, body: str) -> bool:
        url = f"{TELEGRAM_API}/bot{self._token.get_secret_value()}/sendMessage"
        delivered = True
        client = self._client if self._client is not None else httpx.AsyncClient()
        try:
            for part in to_telegram_html(subject, body, chunk=self._chunk):
                try:
                    response = await client.post(
                        url,
                        json={
                            "chat_id": self._chat_id.get_secret_value(),
                            "text": part,
                            "parse_mode": "HTML",
                        },
                        timeout=self._timeout,
                    )
                except httpx.HTTPError as exc:
                    # The exception's text can carry the URL, and the URL the token.
                    log.warning("telegram send failed", extra={"error": type(exc).__name__})
                    return False
                if response.status_code != HTTP_OK:
                    log.warning(
                        "telegram refused the message", extra={"status": response.status_code}
                    )
                    delivered = False
        finally:
            if self._client is None:
                await client.aclose()
        return delivered

    async def send_document(self, caption: str, path: Path, *, told: str | None = None) -> bool:
        """Send the file at ``path`` (the dashboard) with its caption; never raises."""
        _log_file(caption, path)
        delivered = await self._deliver_file(caption if told is None else told, path)
        _record_file(self._record, caption, path, told, delivered=delivered)
        return delivered

    async def _deliver_file(self, caption: str, path: Path) -> bool:
        url = f"{TELEGRAM_API}/bot{self._token.get_secret_value()}/sendDocument"
        try:
            content = path.read_bytes()
        except OSError as exc:
            log.warning("the file to send cannot be read", extra={"error": type(exc).__name__})
            return False
        client = self._client if self._client is not None else httpx.AsyncClient()
        try:
            response = await client.post(
                url,
                data={"chat_id": self._chat_id.get_secret_value(), "caption": caption[:CAPTION]},
                files={"document": (path.name, content, "text/html")},
                timeout=self._timeout,
            )
        except httpx.HTTPError as exc:
            log.warning("telegram send failed", extra={"error": type(exc).__name__})
            return False
        finally:
            if self._client is None:
                await client.aclose()
        if response.status_code != HTTP_OK:
            log.warning("telegram refused the file", extra={"status": response.status_code})
            return False
        return True
