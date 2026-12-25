"""``share_changes`` and ``share_doubts`` (032_share_changes): the splits the bot learned of and
the shares it leaves alone until it knows (``domain/share_change.py``).

A recorded change is never edited nor deleted, and neither is what was written before it: the
readers of fills (``store/orders.py``), of ideas (``store/theses.py``) and of the idea ledger
(``store/ledger.py``) hand each back on today's shares. The bars are the exception: they are
rewritten when the change is recorded, because IBKR serves its history restated from then on
(``data/market/share_changes.py``).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import sqlite3
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal, InvalidOperation

from ..domain.share_change import DoubtKind, ShareChange, ShareDoubt
from ..errors import StoreError
from .db import Store
from .mappers import date_text, read_date, read_stamp, stamp_text

#: Each security's changes, oldest first.
type Changes = dict[int, tuple[ShareChange, ...]]


def _build[T](table: str, make: Callable[[], T]) -> T:
    try:
        return make()
    except (InvalidOperation, ValueError) as error:
        raise StoreError(f"a {table} row cannot be read: {error}") from None


def _change(row: sqlite3.Row) -> ShareChange:
    table = "share_changes"
    return _build(
        table,
        lambda: ShareChange(
            change_id=row["change_id"],
            conid=row["conid"],
            new_shares=row["new_shares"],
            old_shares=row["old_shares"],
            last_session=read_date(row["last_session"], table, "last_session"),
            effective_at=read_stamp(row["effective_at"], table, "effective_at"),
            recorded_at=read_stamp(row["recorded_at"], table, "recorded_at"),
            price_after=Decimal(row["price_after"]),
            recorded_by=row["recorded_by"],
            detail=row["detail"],
        ),
    )


def insert_change(store: Store, change: ShareChange) -> ShareChange:
    """Record ``change``; the store gives it its id."""
    with store.transaction():
        cursor = store.execute(
            "INSERT INTO share_changes (conid, new_shares, old_shares, last_session, "
            "effective_at, recorded_at, price_after, recorded_by, detail) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                change.conid,
                change.new_shares,
                change.old_shares,
                date_text(change.last_session),
                stamp_text(change.effective_at),
                stamp_text(change.recorded_at),
                str(change.price_after),
                change.recorded_by,
                change.detail,
            ),
        )
    return change.model_copy(update={"change_id": cursor.lastrowid})


def changes(store: Store) -> Changes:
    """Every recorded change by conid, each security's oldest first."""
    found: dict[int, list[ShareChange]] = {}
    for row in store.execute("SELECT * FROM share_changes ORDER BY effective_at, change_id"):
        found.setdefault(row["conid"], []).append(_change(row))
    return {conid: tuple(rows) for conid, rows in found.items()}


def changes_of(store: Store, conid: int) -> tuple[ShareChange, ...]:
    """The changes of one security, oldest first."""
    rows = store.execute(
        "SELECT * FROM share_changes WHERE conid = ? ORDER BY effective_at, change_id", (conid,)
    ).fetchall()
    return tuple(_change(row) for row in rows)


def _doubt(row: sqlite3.Row) -> ShareDoubt:
    table = "share_doubts"
    return _build(
        table,
        lambda: ShareDoubt(
            doubt_id=row["doubt_id"],
            conid=row["conid"],
            kind=row["kind"],
            opened_at=read_stamp(row["opened_at"], table, "opened_at"),
            session=read_date(row["session"], table, "session"),
            close=Decimal(row["close"]),
            detail=row["detail"],
        ),
    )


def open_doubts(store: Store) -> dict[int, ShareDoubt]:
    """The shares left alone now, by conid."""
    rows = store.execute(
        "SELECT * FROM share_doubts WHERE closed_at IS NULL ORDER BY conid"
    ).fetchall()
    return {row["conid"]: _doubt(row) for row in rows}


def open_doubt(store: Store, doubt: ShareDoubt) -> bool:
    """Leave a share alone; ``False`` when it already is for the same kind of reason. A doubt only
    the owner can end takes the place of one that ends by itself, never the other way round."""
    with store.transaction():
        held = open_doubts(store).get(doubt.conid)
        if held is not None and (held.kind == doubt.kind or held.kind == "unexplained"):
            return False
        if held is not None:
            close_doubt(store, doubt.conid, at=doubt.opened_at, outcome=doubt.detail)
        store.execute(
            "INSERT INTO share_doubts (conid, kind, opened_at, session, close, detail) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                doubt.conid,
                doubt.kind,
                stamp_text(doubt.opened_at),
                date_text(doubt.session),
                str(doubt.close),
                doubt.detail,
            ),
        )
    return True


def close_doubt(
    store: Store, conid: int, *, at: datetime, outcome: str, kind: DoubtKind | None = None
) -> bool:
    """End the doubt over ``conid`` (``kind``: only one of that kind); whether there was one."""
    cursor = store.execute(
        "UPDATE share_doubts SET closed_at = ?, outcome = ? "
        "WHERE conid = ? AND closed_at IS NULL AND (? IS NULL OR kind = ?)",
        (stamp_text(at), outcome, conid, kind, kind),
    )
    return cursor.rowcount == 1
