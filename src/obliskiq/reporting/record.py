"""The record of what the owner was told: one JSON object a line, in ``paths.owner_messages``.

The owner reads short messages in their own language (``reporting.language``); whoever reviews the
bot reads this file. Each line holds the message in English and in full, the words the owner read
when they are others, when it was sent, and whether Telegram took it, so a message the owner quotes
leads to everything the bot knew when it sent it. The service and the cockpit append to the same
file. A line that cannot be written is logged: the record never stops a message.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import json
from dataclasses import dataclass
from pathlib import Path

from ..logging_setup import get_logger
from ..util.timeutil import utc_stamp

log = get_logger("reporting.record")


@dataclass(frozen=True, slots=True)
class Told:
    """What the owner reads instead of a message's full English text."""

    subject: str
    body: str


class MessageRecord:
    """Appends to the file at ``path``; without a path it keeps nothing."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path

    def write(
        self, subject: str, body: str, *, told: Told | None = None, delivered: bool | None
    ) -> None:
        """Append one message; ``delivered`` is ``None`` when Telegram is not configured."""
        if self._path is None:
            return
        entry = {
            "at": utc_stamp(),
            "subject": subject,
            "body": body,
            "told": None if told is None else {"subject": told.subject, "body": told.body},
            "delivered": delivered,
        }
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError as exc:
            log.warning(
                "a message could not be added to the record", extra={"error": type(exc).__name__}
            )
