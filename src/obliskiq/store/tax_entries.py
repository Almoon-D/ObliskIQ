"""What the tax record counts beside the account's trades (039_tax_entries): the lots the account
held before them, the income its cash showed, and what the saved record made of each.

An opening lot is the owner's word: it never changes, and a wrong one is cancelled and entered
again. Income is a cash flow classified as such (``store/capital.py``), with what the owner said of
it beyond its amount. ``tax_entries`` belongs to the record and is replaced with it
(``store/lots.py``).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Final, Literal

from ..domain.capital import Adjustment, AdjustmentKind
from ..domain.tax import IncomeTerms, OpeningLot
from ..errors import StoreError
from .capital import cash_events, cash_flows
from .db import Store
from .mappers import (
    date_text,
    read_date,
    read_optional_date,
    read_optional_stamp,
    read_stamp,
    stamp_text,
)

type EntryKind = Literal["opening", "flow"]
type EntryOutcome = Literal["applied", "incomplete", "outside"]

#: The classified flows that are income, or the tax kept of it.
INCOME_KINDS: Final = frozenset(
    {AdjustmentKind.DIVIDEND, AdjustmentKind.INTEREST, AdjustmentKind.WITHHOLDING_TAX}
)

# ── opening lots ──


def _opening(row: sqlite3.Row) -> OpeningLot:
    table = "tax_openings"
    try:
        return OpeningLot(
            opening_id=row["opening_id"],
            security=row["security"],
            acquired_on=read_date(row["acquired_on"], table, "acquired_on"),
            quantity=Decimal(row["quantity"]),
            cost=Decimal(row["cost"]),
            entered_at=read_stamp(row["entered_at"], table, "entered_at"),
            entered_by=row["entered_by"],
            note=row["note"],
            cancelled_at=read_optional_stamp(row["cancelled_at"], table, "cancelled_at"),
        )
    except (InvalidOperation, ValueError) as exc:
        raise StoreError(f"a {table} row cannot be read: {exc}") from None


def openings(store: Store) -> list[OpeningLot]:
    """Every opening lot entered, cancelled ones included, in the order they were entered."""
    return [
        _opening(row) for row in store.execute("SELECT * FROM tax_openings ORDER BY opening_id")
    ]


def add_opening(store: Store, opening: OpeningLot) -> OpeningLot:
    """Record ``opening``; the store gives it its id."""
    with store.transaction():
        cursor = store.execute(
            "INSERT INTO tax_openings (security, acquired_on, quantity, cost, entered_at, "
            "entered_by, note) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                opening.security,
                date_text(opening.acquired_on),
                str(opening.quantity),
                str(opening.cost),
                stamp_text(opening.entered_at),
                opening.entered_by,
                opening.note,
            ),
        )
    return opening.model_copy(update={"opening_id": cursor.lastrowid})


def cancel_opening(store: Store, opening_id: int, *, at: datetime) -> None:
    """Cancel an opening lot entered by mistake; the row stays."""
    with store.transaction():
        cursor = store.execute(
            "UPDATE tax_openings SET cancelled_at = ? WHERE opening_id = ? "
            "AND cancelled_at IS NULL",
            (stamp_text(at), opening_id),
        )
        if cursor.rowcount != 1:
            raise StoreError(f"opening lot {opening_id} is unknown or already cancelled")


# ── income ──


@dataclass(frozen=True, slots=True)
class IncomeFlow:
    """A dividend, interest or tax withheld the cash showed: ``received_on`` is the day the owner
    gave, else the day the broker's cash first showed it."""

    flow_id: int
    flow: Adjustment
    received_on: date
    terms: IncomeTerms | None


def record_terms(store: Store, flow_id: int, terms: IncomeTerms) -> None:
    """Record what the owner said of the income ``flow_id`` shows."""
    with store.transaction():
        store.execute(
            "INSERT INTO flow_income (flow_id, received_on, gross, withheld, source_country) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                flow_id,
                date_text(terms.received_on),
                str(terms.gross),
                str(terms.withheld),
                terms.source_country,
            ),
        )


def income_terms(store: Store) -> dict[int, IncomeTerms]:
    """What the owner said of each income flow, by flow."""
    table = "flow_income"
    found: dict[int, IncomeTerms] = {}
    for row in store.execute("SELECT * FROM flow_income ORDER BY flow_id").fetchall():
        try:
            found[row["flow_id"]] = IncomeTerms(
                received_on=read_date(row["received_on"], table, "received_on"),
                gross=Decimal(row["gross"]),
                withheld=Decimal(row["withheld"]),
                source_country=row["source_country"],
            )
        except (InvalidOperation, ValueError) as exc:
            raise StoreError(f"a {table} row cannot be read: {exc}") from None
    return found


def income_flows(store: Store) -> list[IncomeFlow]:
    """The live flows that are income or tax kept of it, in the order they were recorded."""
    with store.read():
        flows = cash_flows(store)
        seen = {event.event_id: event.detected_at.date() for event in cash_events(store)}
        terms = income_terms(store)
    found: list[IncomeFlow] = []
    for flow in flows:
        if not isinstance(flow, Adjustment) or flow.category not in INCOME_KINDS or not flow.live:
            continue
        assert flow.flow_id is not None  # read from the store
        said = terms.get(flow.flow_id)
        day = seen.get(flow.event_id, flow.on) if said is None else said.received_on
        found.append(IncomeFlow(flow.flow_id, flow, day, said))
    return found


# ── what the saved record made of them ──


@dataclass(frozen=True, slots=True)
class CountedIncome:
    """Income as the record counts it, in the base currency; ``credited`` is the part of the tax
    withheld it counts toward the foreign-tax credit."""

    received_on: date
    gross: Decimal
    withheld: Decimal
    credited: Decimal
    source_country: str | None


@dataclass(frozen=True, slots=True)
class TakenEntry:
    """An opening lot or an income flow the record was worked out with, and what became of it."""

    entry: EntryKind
    entry_id: int
    outcome: EntryOutcome
    detail: str
    taken_at: datetime
    income: CountedIncome | None = None

    @property
    def key(self) -> tuple[EntryKind, int]:
        return self.entry, self.entry_id


def replace_entries(store: Store, entries: Sequence[TakenEntry]) -> None:
    """Put ``entries`` in the place of those of the record before, in the caller's transaction."""
    store.execute("DELETE FROM tax_entries")
    store.executemany(
        "INSERT INTO tax_entries (entry, entry_id, outcome, detail, received_on, gross, withheld, "
        "credited, source_country, taken_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(*_entry_row(one), stamp_text(one.taken_at)) for one in entries],
    )


def _entry_row(one: TakenEntry) -> tuple[str | int | None, ...]:
    income = one.income
    counted: tuple[str | None, ...] = (
        (None, None, None, None, None)
        if income is None
        else (
            date_text(income.received_on),
            str(income.gross),
            str(income.withheld),
            str(income.credited),
            income.source_country,
        )
    )
    return one.entry, one.entry_id, one.outcome, one.detail, *counted


def taken_entries(store: Store) -> list[TakenEntry]:
    """Every entry the saved record was worked out with."""
    rows = store.execute("SELECT * FROM tax_entries ORDER BY entry, entry_id").fetchall()
    return [
        TakenEntry(
            entry=row["entry"],
            entry_id=row["entry_id"],
            outcome=row["outcome"],
            detail=row["detail"],
            taken_at=read_stamp(row["taken_at"], "tax_entries", "taken_at"),
            income=_counted(row),
        )
        for row in rows
    ]


def _counted(row: sqlite3.Row) -> CountedIncome | None:
    received = read_optional_date(row["received_on"], "tax_entries", "received_on")
    if received is None:
        return None
    try:
        return CountedIncome(
            received_on=received,
            gross=Decimal(row["gross"]),
            withheld=Decimal(row["withheld"]),
            credited=Decimal(row["credited"]),
            source_country=row["source_country"],
        )
    except InvalidOperation:
        raise StoreError("a tax_entries row holds an amount that is not a decimal") from None
