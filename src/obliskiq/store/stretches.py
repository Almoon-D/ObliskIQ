"""The stretches the service was at its post and how each ended (040_service_stretches). The
service writes them (``orchestration/attendance.py``); the promotion gate reads them to tell a
machine that was off from a bot that fell (MASTER_PLAN §5.19, DECISIONS D257).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from .db import Store
from .mappers import read_stamp, stamp_text


class Ending(StrEnum):
    """How a stretch ended."""

    STOPPED = "stopped"  # asked to (a command, a signal, new settings) or IBKR failed its start
    OFF = "off"  # the machine went off under it
    ASLEEP = "asleep"  # the machine slept and woke
    DIED = "died"  # it ended unasked with the machine on, or nothing shows otherwise
    HUNG = "hung"  # the machine was on and no heartbeat came


#: The endings that are the bot's own fault.
FELL = frozenset({Ending.DIED, Ending.HUNG})


@dataclass(frozen=True, slots=True)
class Stretch:
    """From its start to its last sign of life; ``cause`` is ``None`` while it is open."""

    stretch_id: int
    began_at: datetime
    seen_at: datetime
    version: str
    boot: str
    cause: Ending | None
    detail: str | None


def begin_stretch(store: Store, *, at: datetime, version: str, boot: str) -> Stretch:
    """Open a stretch; refused while another is open."""
    with store.transaction():
        cursor = store.execute(
            "INSERT INTO service_stretches (began_at, seen_at, version, boot) VALUES (?, ?, ?, ?)",
            (stamp_text(at), stamp_text(at), version, boot),
        )
    return Stretch(int(cursor.lastrowid or 0), at, at, version, boot, None, None)


def see_stretch(store: Store, stretch_id: int, *, at: datetime) -> None:
    """A heartbeat of the stretch; nothing once it has ended."""
    with store.transaction():
        store.execute(
            "UPDATE service_stretches SET seen_at = max(seen_at, ?) "
            "WHERE stretch_id = ? AND cause IS NULL",
            (stamp_text(at), stretch_id),
        )


def end_stretch(
    store: Store, stretch_id: int, *, cause: Ending, detail: str, at: datetime | None = None
) -> None:
    """Close a stretch. ``at``: the bot was still there then; without it the last heartbeat is
    the last thing known of it."""
    with store.transaction():
        store.execute(
            "UPDATE service_stretches SET cause = ?, detail = ?, "
            "seen_at = max(seen_at, coalesce(?, seen_at)) WHERE stretch_id = ?",
            (cause.value, detail, None if at is None else stamp_text(at), stretch_id),
        )


def _stretch(row: Any) -> Stretch:
    return Stretch(
        stretch_id=int(row["stretch_id"]),
        began_at=read_stamp(row["began_at"], "service_stretches", "began_at"),
        seen_at=read_stamp(row["seen_at"], "service_stretches", "seen_at"),
        version=row["version"],
        boot=row["boot"],
        cause=None if row["cause"] is None else Ending(row["cause"]),
        detail=row["detail"],
    )


_COLUMNS = "stretch_id, began_at, seen_at, version, boot, cause, detail"


def latest_stretch(store: Store) -> Stretch | None:
    """The last one begun. While it is open it is the running service's, or one a dead process
    left."""
    row = store.execute(
        f"SELECT {_COLUMNS} FROM service_stretches ORDER BY stretch_id DESC LIMIT 1"
    ).fetchone()
    return None if row is None else _stretch(row)


def stretches(store: Store, *, since: datetime, as_of: datetime) -> list[Stretch]:
    """The stretches that reach past ``since`` and began by ``as_of``, oldest first."""
    rows = store.execute(
        f"SELECT {_COLUMNS} FROM service_stretches WHERE seen_at >= ? AND began_at <= ? "
        "ORDER BY stretch_id",
        (stamp_text(since), stamp_text(as_of)),
    ).fetchall()
    return [_stretch(row) for row in rows]
