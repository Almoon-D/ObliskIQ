"""``market_alarm_readings`` and ``market_alarm_falls`` (029_market_alarm): what the off-hours
alarm's last look read, and every sharp fall it confirmed (``decision/market_alarm.py``).

**The readings are one look.** :func:`save_look` replaces them all, so a security no longer held
is no longer there, and what one look needs of the one before it (the last quote, since when it
stands still, a fall not confirmed yet) survives a restart.

**A fall is recorded once** for a security and the session whose close it is measured from, and
its facts never change. It is told to the owner once and released by them at most once; a released
fall is not recorded again before a new close, so the same fall does not hold buys twice.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Final, Literal

from ..domain.enums import OptionRight
from .db import Store
from .mappers import (
    date_text,
    optional_date_text,
    optional_stamp_text,
    read_date,
    read_optional_date,
    read_optional_stamp,
    read_stamp,
    stamp_text,
)

type Watched = Literal["index", "holding"]
type AlarmStatus = Literal["calm", "falling", "blind", "closed"]

INDEX: Final[Watched] = "index"
HOLDING: Final[Watched] = "holding"
CALM: Final[AlarmStatus] = "calm"
FALLING: Final[AlarmStatus] = "falling"
#: The venue trades and no price can be relied on: neither calm nor a fall.
BLIND: Final[AlarmStatus] = "blind"
CLOSED: Final[AlarmStatus] = "closed"

_READINGS = "market_alarm_readings"
_FALLS = "market_alarm_falls"


@dataclass(frozen=True, slots=True)
class LastQuote:
    """The quote a look read and the look that first saw it."""

    bid: Decimal | None
    ask: Decimal | None
    last: Decimal | None
    moved_at: datetime

    def same(self, other: LastQuote) -> bool:
        return (self.bid, self.ask, self.last) == (other.bid, other.ask, other.last)


@dataclass(frozen=True, slots=True)
class AlarmReading:
    """One security at the last look. ``session``: the session whose close it is measured from;
    ``until``: the close after it. ``suspected_at``: when a sharp fall was first proven, while no
    price has disproved it, and ``fall`` how much it was, at the least, when last proven.
    ``blind_since``: since when its venue trades with no price."""

    conid: int
    name: str
    kind: Watched
    read_at: datetime
    status: AlarmStatus
    detail: str
    session: date | None = None
    until: datetime | None = None
    suspected_at: datetime | None = None
    fall: Decimal | None = None
    blind_since: datetime | None = None
    quote: LastQuote | None = None


@dataclass(frozen=True, slots=True)
class MarketFall:
    """A confirmed sharp fall of a security from the close of ``session``: ``fall`` is the least
    it can have fallen (measured on the ask), and it holds buys until ``until``."""

    conid: int
    name: str
    kind: Watched
    session: date
    at: datetime
    until: datetime
    fall: Decimal
    detail: str
    told_at: datetime | None = None
    released_at: datetime | None = None


def _optional_decimal(text: str | None) -> Decimal | None:
    return None if text is None else Decimal(text)


def _optional_text(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _reading(row: sqlite3.Row) -> AlarmReading:
    moved_at = read_optional_stamp(row["moved_at"], _READINGS, "moved_at")
    return AlarmReading(
        conid=row["conid"],
        name=row["name"],
        kind=row["kind"],
        read_at=read_stamp(row["read_at"], _READINGS, "read_at"),
        status=row["status"],
        detail=row["detail"],
        session=read_optional_date(row["session"], _READINGS, "session"),
        until=read_optional_stamp(row["until"], _READINGS, "until"),
        suspected_at=read_optional_stamp(row["suspected_at"], _READINGS, "suspected_at"),
        fall=_optional_decimal(row["fall"]),
        blind_since=read_optional_stamp(row["blind_since"], _READINGS, "blind_since"),
        quote=(
            None
            if moved_at is None
            else LastQuote(
                _optional_decimal(row["bid"]),
                _optional_decimal(row["ask"]),
                _optional_decimal(row["last"]),
                moved_at,
            )
        ),
    )


def _fall(row: sqlite3.Row) -> MarketFall:
    return MarketFall(
        conid=row["conid"],
        name=row["name"],
        kind=row["kind"],
        session=read_date(row["session"], _FALLS, "session"),
        at=read_stamp(row["at"], _FALLS, "at"),
        until=read_stamp(row["until"], _FALLS, "until"),
        fall=Decimal(row["fall"]),
        detail=row["detail"],
        told_at=read_optional_stamp(row["told_at"], _FALLS, "told_at"),
        released_at=read_optional_stamp(row["released_at"], _FALLS, "released_at"),
    )


def readings(store: Store) -> list[AlarmReading]:
    """The last look, the indexes first."""
    rows = store.execute(f"SELECT * FROM {_READINGS} ORDER BY kind = 'holding', name, conid")
    return [_reading(row) for row in rows.fetchall()]


def save_look(
    store: Store, looked: Sequence[AlarmReading], confirmed: Sequence[MarketFall]
) -> list[MarketFall]:
    """Replace the last look with ``looked`` and record the falls it ``confirmed``; the ones
    recorded now (a fall already recorded for its session is not recorded again)."""
    with store.transaction():
        store.execute(f"DELETE FROM {_READINGS}")
        store.executemany(
            f"INSERT INTO {_READINGS} (conid, name, kind, read_at, status, detail, session, "
            "until, suspected_at, fall, blind_since, bid, ask, last, moved_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    r.conid,
                    r.name,
                    r.kind,
                    stamp_text(r.read_at),
                    r.status,
                    r.detail,
                    optional_date_text(r.session),
                    optional_stamp_text(r.until),
                    optional_stamp_text(r.suspected_at),
                    _optional_text(r.fall),
                    optional_stamp_text(r.blind_since),
                    None if r.quote is None else _optional_text(r.quote.bid),
                    None if r.quote is None else _optional_text(r.quote.ask),
                    None if r.quote is None else _optional_text(r.quote.last),
                    None if r.quote is None else stamp_text(r.quote.moved_at),
                )
                for r in looked
            ],
        )
        return [fall for fall in confirmed if _record(store, fall)]


def _record(store: Store, fall: MarketFall) -> bool:
    """Record ``fall``; ``False`` when its security already has one for its session."""
    cursor = store.execute(
        f"INSERT INTO {_FALLS} (conid, session, name, kind, at, until, fall, detail) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (conid, session) DO NOTHING",
        (
            fall.conid,
            date_text(fall.session),
            fall.name,
            fall.kind,
            stamp_text(fall.at),
            stamp_text(fall.until),
            str(fall.fall),
            fall.detail,
        ),
    )
    return cursor.rowcount > 0


def in_force(store: Store, *, at: datetime) -> list[MarketFall]:
    """The falls that hold buys at ``at``: neither released nor past their close. Oldest first."""
    rows = store.execute(
        f"SELECT * FROM {_FALLS} WHERE released_at IS NULL AND until > ? ORDER BY at, conid",
        (stamp_text(at),),
    )
    return [_fall(row) for row in rows.fetchall()]


def suspected(store: Store, *, at: datetime) -> list[AlarmReading]:
    """The indexes whose sharp fall was proven once and neither confirmed nor disproved."""
    rows = store.execute(
        f"SELECT r.* FROM {_READINGS} AS r WHERE r.kind = ? AND r.suspected_at IS NOT NULL "
        f"AND r.until > ? AND NOT EXISTS (SELECT 1 FROM {_FALLS} AS f "
        "WHERE f.conid = r.conid AND f.session = r.session) ORDER BY r.name",
        (INDEX, stamp_text(at)),
    )
    return [_reading(row) for row in rows.fetchall()]


def last_told(store: Store) -> datetime | None:
    """When the owner last heard of a fall."""
    row = store.execute(f"SELECT MAX(told_at) AS told_at FROM {_FALLS}").fetchone()
    return read_optional_stamp(row["told_at"], _FALLS, "told_at")


def mark_told(store: Store, falls: Iterable[MarketFall], *, at: datetime) -> None:
    with store.transaction():
        store.executemany(
            f"UPDATE {_FALLS} SET told_at = ? WHERE conid = ? AND session = ?",
            [(stamp_text(at), fall.conid, date_text(fall.session)) for fall in falls],
        )


def release(store: Store, *, at: datetime, actor: str, reason: str) -> list[MarketFall]:
    """The owner ends every hold: the falls in force, and the ones still waiting for their second
    look, recorded as released. The falls it ended."""
    with store.transaction():
        for r in suspected(store, at=at):
            assert r.session is not None
            assert r.until is not None
            assert r.fall is not None
            _record(
                store,
                MarketFall(r.conid, r.name, r.kind, r.session, at, r.until, r.fall, r.detail),
            )
        ended = in_force(store, at=at)
        store.executemany(
            f"UPDATE {_FALLS} SET released_at = ?, released_by = ?, release_reason = ? "
            "WHERE conid = ? AND session = ?",
            [
                (stamp_text(at), actor, reason, fall.conid, date_text(fall.session))
                for fall in ended
            ],
        )
    return ended


def option_underlyings(store: Store) -> dict[int, tuple[int, OptionRight]]:
    """Every option a thesis was approved as: its conid to its underlying's and its right."""
    rows = store.execute('SELECT option_conid, underlying_conid, "right" FROM thesis_options')
    return {
        row["option_conid"]: (row["underlying_conid"], OptionRight(row["right"]))
        for row in rows.fetchall()
    }
