"""The live account's own store (MASTER_PLAN §5.12, DECISIONS D246): what it takes from the paper
account's, what stays there, and the paper account's record that travels with it.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from attended import trading
from ideas_rig import bought, sold, written_by
from thesis_rig import thesis

from obliskiq.capital.entry import days_on_paper
from obliskiq.config import ObliskConfig
from obliskiq.domain.orders import ExecutionMode, ModeChange
from obliskiq.domain.thesis import ThesisState
from obliskiq.errors import StoreError
from obliskiq.scoreboard.run import promotion_evidence
from obliskiq.store import Store, open_database
from obliskiq.store import live_store as repo
from obliskiq.store import orders as order_repo
from obliskiq.store import theses as thesis_repo
from obliskiq.store.h13 import H13Look, h13_looks, record_h13_look
from obliskiq.store.live_store import (
    CARRIED,
    LEFT,
    EvidenceItem,
    LiveStart,
    PaperEvidence,
    Started,
)

NOW = datetime(2027, 1, 4, 18, 30, tzinfo=UTC)
BOUGHT = NOW - timedelta(days=20)
MODEL = "gemini-x"
PAPER = ExecutionMode.PAPER

EVIDENCE = PaperEvidence(
    NOW,
    "1.32.0",
    (
        EvidenceItem("8 weeks of paper", True, "9 weeks"),
        EvidenceItem("no stuck intent", None, "x"),
    ),
    {MODEL: frozenset({date(2026, 12, 15), date(2026, 12, 16)})},
)


def begin(paper: Store, target: Path, evidence: PaperEvidence = EVIDENCE) -> Started:
    return repo.start(
        paper,
        target,
        started=LiveStart(NOW, "owner", "1.32.0"),
        evidence=evidence,
        busy_timeout_ms=1000,
        synchronous="NORMAL",
    )


def look(record: Any, month: str) -> H13Look:
    return H13Look(
        record, "book", month, 1, 6, 8, 0.0, 0.0, None, None, None, None, None,
        False, False, True, "[]", "d", NOW,
    )  # fmt: skip


@pytest.fixture
def traded(store: Store) -> tuple[int, int, int, int]:
    """A paper account's store: an idea held, one closed, one approved and one waiting."""
    order_repo.record_mode_change(
        store,
        ModeChange(
            at=BOUGHT - timedelta(days=5),
            from_mode=ExecutionMode.SHADOW,
            to_mode=PAPER,
            direction="upgrade",
            actor="owner",
            reason="r",
        ),
    )
    held = bought(store, mode=PAPER, at=BOUGHT, price="50", quantity="2")
    written_by(store, held, MODEL, BOUGHT)
    closed = bought(store, mode=PAPER, at=BOUGHT, price="50", quantity="2")
    sold(store, closed, at=BOUGHT + timedelta(days=3), price="55", quantity="2")
    approved, waiting = (
        thesis_repo.insert_thesis(
            store,
            thesis(
                created_at=BOUGHT,
                enter_by=date(2027, 2, 1),
                horizon=date(2027, 6, 1),
            ),
            actor="owner",
        ).thesis_id
        for _ in range(2)
    )
    thesis_repo.approve(
        store,
        approved,
        mode=PAPER,
        size_base=Decimal(100),
        at=BOUGHT,
        actor="a",
        detail="approved",
    )
    record_h13_look(store, look("paper", "2026-12"))
    return held, closed, approved, waiting


@pytest.fixture
def open_live(
    open_test_store: Callable[..., Store], traded: object, store: Store, tmp_path: Path
) -> Callable[[], Store]:
    """Starts the live account's store from the traded paper one and opens it."""

    def go() -> Store:
        begin(store, tmp_path / "live" / "obliskiq.db")
        return open_test_store(tmp_path / "live" / "obliskiq.db")

    (tmp_path / "live").mkdir()
    return go


# ── which tables go ──


def test_every_table_either_goes_or_stays(store: Store) -> None:
    """A new table is refused until someone decides whether it is the account's own."""
    assert repo.unclassified(store) == []
    names = [table for groups in (CARRIED, LEFT) for tables in groups.values() for table in tables]
    assert len(names) == len(set(names))
    assert set(names) <= set(store.table_names())


def test_what_goes_never_points_to_what_stays(store: Store) -> None:
    carried = {table for tables in CARRIED.values() for table in tables}
    for table in carried:
        pointed = {row["table"] for row in store.execute(f"PRAGMA foreign_key_list({table})")}
        assert pointed <= carried, table


def test_a_table_nobody_decided_on_stops_the_start(store: Store, tmp_path: Path) -> None:
    store.execute("CREATE TABLE surprise (x INTEGER)")
    with pytest.raises(StoreError, match="nobody decided whether surprise goes"):
        begin(store, tmp_path / "live.db")
    assert not (tmp_path / "live.db").exists()


# ── the start ──


def test_the_live_store_has_the_record_and_none_of_the_paper_account(
    open_live: Callable[[], Store], traded: tuple[int, ...], store: Store
) -> None:
    before = list(store.connection.iterdump())
    live = open_live()
    assert list(store.connection.iterdump()) == before  # the paper account's is only read
    own = ("live_store", "paper_evidence")
    for tables in LEFT.values():
        for table in tables:
            assert repo.rows_in(live, [table]) == (1 if table in own else 0), table
    assert repo.rows_in(store, ["fills"]) == 3
    assert order_repo.paper_account_orders(live) == 0
    assert [t.thesis_id for t in thesis_repo.theses(live, as_of=NOW.date())] == list(traded)
    assert len(h13_looks(live)) == 1
    started = repo.live_start(live)
    assert started == LiveStart(NOW, "owner", "1.32.0")
    assert repo.live_start(store) is None


def test_ideas_open_in_the_paper_account_end_in_the_live_store(
    open_live: Callable[[], Store], traded: tuple[int, int, int, int], store: Store
) -> None:
    held, closed, approved, waiting = traded
    live = open_live()
    found = {t.thesis_id: t for t in thesis_repo.theses(live, as_of=NOW.date())}
    assert found[held].state is ThesisState.CLOSED
    assert found[held].exit_reason == repo.LEFT_WITH_PAPER
    last = thesis_repo.latest_log(live, held)
    assert last is not None
    assert "its position is there" in last.detail
    assert found[approved].state is ThesisState.WITHDRAWN
    assert found[waiting].state is ThesisState.CANDIDATE
    assert found[closed] == thesis_repo.get_thesis(store, closed)
    kept = thesis_repo.get_thesis(store, held)
    assert kept is not None
    assert kept.state is ThesisState.ACTIVE
    # A new idea's number follows the carried ones, so it never names one of them.
    new = thesis(created_at=NOW, enter_by=date(2027, 2, 1), horizon=date(2027, 6, 1))
    again = thesis_repo.insert_thesis(live, new, actor="owner")
    assert again.thesis_id == waiting + 1


def test_the_paper_record_travels_whole(
    open_live: Callable[[], Store], store: Store, shipped_settings: ObliskConfig
) -> None:
    live = open_live()
    assert repo.latest_evidence(live) == EVIDENCE
    assert not EVIDENCE.passed  # a condition nobody could measure is not met
    assert repo.latest_evidence(store) is None
    # The live store holds no paper trade: the days come from what the paper store counted.
    assert days_on_paper(live, shipped_settings, now=NOW) == EVIDENCE.idea_days
    assert len(days_on_paper(store, shipped_settings, now=NOW)[MODEL]) == 21


def test_the_live_store_dates_its_shadow_from_its_start(
    open_live: Callable[[], Store], shipped_settings: ObliskConfig
) -> None:
    live = open_live()
    assert repo.recorded_mode(live, PAPER) is ExecutionMode.SHADOW
    found = promotion_evidence(
        live,
        shipped_settings,
        mode=ExecutionMode.SHADOW,
        now=NOW + timedelta(days=9),
        sessions=lambda first, last: [trading(first), trading(last)],
    )
    first = found.sessions[0]
    assert (first.day, first.starts.date()) == (NOW.date(), NOW.date())
    assert found.live_start is not None
    assert found.paper == EVIDENCE


def test_the_paper_store_may_be_in_use_while_it_is_read(
    traded: object, store: Store, tmp_path: Path
) -> None:
    with closing(sqlite3.connect(store.path, autocommit=True)) as service:
        service.execute("BEGIN IMMEDIATE")
        service.execute("CREATE TEMP TABLE half AS SELECT * FROM h13_looks")
        service.execute("UPDATE half SET month = '2027-01'")
        service.execute("INSERT INTO h13_looks SELECT * FROM half")
        done = begin(store, tmp_path / "live.db")
        service.execute("ROLLBACK")
    assert done.rows["theses"] == 4
    with closing(sqlite3.connect(tmp_path / "live.db")) as live:
        assert live.execute("SELECT month FROM h13_looks").fetchall() == [("2026-12",)]


def test_a_start_is_refused_over_a_store_that_exists_and_from_a_live_one(
    open_live: Callable[[], Store], store: Store, tmp_path: Path
) -> None:
    live = open_live()
    with pytest.raises(StoreError, match="exists already"):
        begin(store, tmp_path / "live" / "obliskiq.db")
    with pytest.raises(StoreError, match="not a paper account's"):
        begin(live, tmp_path / "second.db")
    assert not (tmp_path / "second.db").exists()


@pytest.mark.parametrize(
    ("broken", "words"),
    [
        (sqlite3.OperationalError("disk I/O error"), "disk I/O error"),
        (StoreError("stopped"), "stopped"),
    ],
)
def test_a_start_that_breaks_leaves_no_store(
    traded: object,
    store: Store,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    broken: Exception,
    words: str,
) -> None:
    (tmp_path / "live.db.partial").write_text("what a power cut left", encoding="utf-8")

    def fail(*_: object) -> None:
        raise broken

    monkeypatch.setattr(repo, "_insert_evidence", fail)
    with pytest.raises(StoreError, match=words):
        begin(store, tmp_path / "live.db")
    assert not list(tmp_path.glob("live.db*"))


def test_a_paper_store_that_cannot_be_attached_leaves_no_store(
    store: Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "_path", str(tmp_path / "moved.db"))
    with pytest.raises(StoreError, match="could not be built"):
        begin(store, tmp_path / "live.db")
    assert not list(tmp_path.glob("live.db*"))


def test_rows_that_point_nowhere_stop_the_start(store: Store, tmp_path: Path) -> None:
    store.execute("PRAGMA foreign_keys = OFF")
    store.execute(
        "INSERT INTO thesis_log (thesis_id, seq, at, actor, kind, detail) "
        "VALUES (99, 1, '2027-01-01T00:00:00Z', 'a', 'state', 'd')"
    )
    with pytest.raises(StoreError, match="point to rows it did not bring"):
        begin(store, tmp_path / "live.db")
    assert not list(tmp_path.glob("live.db*"))


def test_the_marks_of_a_live_store_never_change(open_live: Callable[[], Store]) -> None:
    live = open_live()
    for sql in (
        "UPDATE live_store SET version = '2'",
        "DELETE FROM live_store",
        "UPDATE paper_evidence SET version = '2'",
        "DELETE FROM paper_evidence",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            live.execute(sql)


# ── a later reading ──


def test_a_later_reading_counts_and_brings_the_looks_made_since(
    open_live: Callable[[], Store], store: Store
) -> None:
    live = open_live()
    record_h13_look(live, look("live", "2027-01"))
    record_h13_look(store, look("paper", "2027-01"))
    later = PaperEvidence(
        NOW + timedelta(days=30), "1.33.0", (EvidenceItem("8 weeks of paper", True, "ok"),), {}
    )
    assert repo.record_evidence(live, store, later) == 1
    assert repo.latest_evidence(live) == later
    assert later.passed
    assert {(found.record, found.month) for found in h13_looks(live)} == {
        ("paper", "2026-12"),
        ("paper", "2027-01"),
        ("live", "2027-01"),
    }
    assert repo.record_evidence(live, store, later) == 0


def test_a_reading_goes_from_the_paper_account_s_store_to_the_live_one_only(
    open_live: Callable[[], Store], store: Store
) -> None:
    live = open_live()
    with pytest.raises(StoreError, match="never started"):
        repo.record_evidence(store, live, EVIDENCE)
    with pytest.raises(StoreError, match="not a paper account's"):
        repo.record_evidence(live, live, EVIDENCE)


@pytest.mark.parametrize(
    "criteria", ['[{"name": "a", "passed": "yes", "detail": "d"}]', '[{"name": "a"}]', "[3]"]
)
def test_a_reading_that_makes_no_sense_is_an_error_never_a_pass(
    store: Store, criteria: str
) -> None:
    store.execute(
        "INSERT INTO paper_evidence (read_at, version, criteria, idea_days) "
        "VALUES ('2027-01-01T00:00:00Z', '1', ?, '{}')",
        (criteria,),
    )
    with pytest.raises(StoreError, match="paper_evidence cannot be read"):
        repo.latest_evidence(store)


# ── the research prices ──


def test_a_database_is_copied_whole_beside_it(store: Store, tmp_path: Path) -> None:
    record_h13_look(store, look("paper", "2026-12"))
    target = tmp_path / "copy.db"
    repo.copy_database(Path(store.path), target)
    with open_database(target, busy_timeout_ms=1000, synchronous="NORMAL") as copied:
        assert len(h13_looks(copied)) == 1
    with pytest.raises(StoreError, match="exists already"):
        repo.copy_database(Path(store.path), target)
    with pytest.raises(StoreError, match="could not be copied"):
        repo.copy_database(tmp_path / "nowhere.db", tmp_path / "other.db")
    assert not list(tmp_path.glob("other.db*"))
