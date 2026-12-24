"""What real money would have done with each idea shadow or paper approved (``026_live_checks``,
``029_live_check_spreads``; MASTER_PLAN §5.5, DECISIONS D216, D224).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from ..domain.orders import ExecutionMode
from .db import Store
from .mappers import cutoff_text, read_stamp, stamp_text


@dataclass(frozen=True, slots=True)
class LiveCheck:
    """One idea's check: ``code`` is the gate's reason with the money converted each way and
    ``code_held`` with the currency already held (``None``: real money would have opened it);
    ``cost`` and ``cost_held`` are the round trip's share of the position in each case.
    ``spread`` is the quote's bid-ask spread over its mid they were priced with (``None``: the
    cost model's assumption was), ``spread_basis`` which quote it is of or why there is none
    (``None``: no round trip was priced, or the check is older than the record of it)."""

    thesis_id: int
    mode: ExecutionMode
    size_base: Decimal
    quantity: Decimal
    code: str | None
    code_held: str | None
    reason: str
    cost: Decimal | None
    cost_held: Decimal | None
    known_at: datetime
    spread: Decimal | None = None
    spread_basis: str | None = None


def record_live_check(store: Store, check: LiveCheck) -> None:
    with store.transaction():
        store.execute(
            "INSERT INTO thesis_live_checks (thesis_id, mode, size_base, quantity, code, "
            "code_held, reason, cost, cost_held, known_at, spread, spread_basis) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                check.thesis_id,
                check.mode.value,
                str(check.size_base),
                str(check.quantity),
                check.code,
                check.code_held,
                check.reason,
                None if check.cost is None else str(check.cost),
                None if check.cost_held is None else str(check.cost_held),
                stamp_text(check.known_at),
                None if check.spread is None else str(check.spread),
                check.spread_basis,
            ),
        )


def live_checks(store: Store, mode: ExecutionMode, *, as_of: date) -> list[LiveCheck]:
    """Every check of an idea approved in ``mode`` by the end of ``as_of``, oldest first."""
    rows = store.execute(
        "SELECT * FROM thesis_live_checks WHERE mode = ? AND known_at < ? "
        "ORDER BY known_at, thesis_id",
        (mode.value, cutoff_text(as_of)),
    ).fetchall()
    return [
        LiveCheck(
            thesis_id=row["thesis_id"],
            mode=ExecutionMode(row["mode"]),
            size_base=Decimal(row["size_base"]),
            quantity=Decimal(row["quantity"]),
            code=row["code"],
            code_held=row["code_held"],
            reason=row["reason"],
            cost=None if row["cost"] is None else Decimal(row["cost"]),
            cost_held=None if row["cost_held"] is None else Decimal(row["cost_held"]),
            known_at=read_stamp(row["known_at"], "thesis_live_checks", "known_at"),
            spread=None if row["spread"] is None else Decimal(row["spread"]),
            spread_basis=row["spread_basis"],
        )
        for row in rows
    ]
