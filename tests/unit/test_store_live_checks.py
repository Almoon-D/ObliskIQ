"""What real money would have done with an idea shadow or paper opened: stored once, by mode and
bounded by the date, and never changed (``026_live_checks``; DECISIONS D216).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from thesis_rig import NOW, TODAY, thesis

from obliskiq.domain.orders import ExecutionMode
from obliskiq.errors import StoreError
from obliskiq.store import Store
from obliskiq.store import theses as thesis_repo
from obliskiq.store.live_checks import LiveCheck, live_checks, record_live_check

D = Decimal


def check(thesis_id: int, **changes: Any) -> LiveCheck:
    fields: dict[str, Any] = {
        "thesis_id": thesis_id,
        "mode": ExecutionMode.PAPER,
        "size_base": D("125.50"),
        "quantity": D(3),
        "code": "round_trip_cost",
        "code_held": None,
        "reason": "refused, round_trip_cost: it costs 4.86%",
        "cost": D("0.0486"),
        "cost_held": D("0.0188"),
        "known_at": NOW,
    }
    return LiveCheck(**{**fields, **changes})


@pytest.fixture
def ideas(store: Store) -> list[int]:
    return [thesis_repo.insert_thesis(store, thesis(), actor="t").thesis_id for _ in range(3)]


def test_a_check_is_read_back_by_mode_and_by_date(store: Store, ideas: list[int]) -> None:
    first, second, third = ideas
    later = check(second, known_at=NOW + timedelta(days=1), code=None, cost=None, cost_held=None)
    record_live_check(store, later)
    record_live_check(store, check(first))
    record_live_check(store, check(third, mode=ExecutionMode.SHADOW))
    paper = ExecutionMode.PAPER
    assert live_checks(store, paper, as_of=TODAY - timedelta(days=1)) == []
    assert live_checks(store, paper, as_of=TODAY) == [check(first)]
    assert live_checks(store, paper, as_of=TODAY + timedelta(days=1)) == [check(first), later]
    assert [c.thesis_id for c in live_checks(store, ExecutionMode.SHADOW, as_of=TODAY)] == [third]


def test_a_check_keeps_the_spread_it_was_priced_with_or_why_none(
    store: Store, ideas: list[int]
) -> None:
    quoted = check(ideas[0], spread=D("0.0012"), spread_basis="real-time quote")
    assumed = check(ideas[1], spread_basis="it has no quote")
    for one in (quoted, assumed, check(ideas[2])):  # the last: older than the record of it
        record_live_check(store, one)
    assert live_checks(store, ExecutionMode.PAPER, as_of=TODAY) == [
        quoted,
        assumed,
        check(ideas[2]),
    ]


def test_a_check_is_written_once_and_never_changed(store: Store, ideas: list[int]) -> None:
    record_live_check(store, check(ideas[0]))
    with pytest.raises(StoreError, match="UNIQUE"):
        record_live_check(store, check(ideas[0]))
    for change in ("UPDATE thesis_live_checks SET code = NULL", "DELETE FROM thesis_live_checks"):
        with pytest.raises(StoreError, match="append-only"), store.transaction():
            store.execute(change)


@pytest.mark.parametrize(
    "changes",
    [
        {"mode": ExecutionMode.LIVE},  # the live account needs no note of itself
        {"size_base": D(-1)},
        {"spread": D(0), "spread_basis": "real-time quote"},
        {"spread_basis": " "},
        {"quantity": D(-1)},
        {"code": " "},
        {"code_held": ""},
        {"reason": ""},
        {"cost": D("-0.01")},
    ],
)
def test_a_check_that_says_nothing_true_is_refused(
    store: Store, ideas: list[int], changes: dict[str, Any]
) -> None:
    with pytest.raises(StoreError, match="CHECK"):
        record_live_check(store, check(ideas[0], **changes))


def test_a_check_belongs_to_a_stored_thesis(store: Store) -> None:
    with pytest.raises(StoreError, match="FOREIGN KEY"):
        record_live_check(store, check(1, known_at=datetime(2026, 1, 1, tzinfo=UTC)))
    assert live_checks(store, ExecutionMode.PAPER, as_of=date(2027, 1, 1)) == []
