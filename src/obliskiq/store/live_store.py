"""The store of the live account (036_live_store; MASTER_PLAN §5.12, DECISIONS D246).

Real money starts on a store of its own. :func:`start` builds it from the paper account's: what
was read from the market, the ideas and the forward records are copied (:data:`CARRIED`);
everything that is the paper account's own stays behind (:data:`LEFT`), its orders, fills, cash,
flows, tax lots, runs and modes among it. Every table of the schema is in one of the two, and a
store with a table in neither is refused.

The paper account's store is attached read-only and never written. The new one is built beside
its final name and takes it only once whole, so a copy that stops half way leaves no store behind.

An idea that is open in the paper account is ended in the new store, with why in its log: its
position is not there, and the paper account goes on with it. An idea that waits stays waiting.

What the promotion gate asks of the paper account cannot be read from the copied tables, so the
gate's own reading travels with them (:class:`PaperEvidence`). :func:`record_evidence` adds a newer
one, and the thesis book's looks made since.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import json
import sqlite3
from collections.abc import Iterable, Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Final

from ..domain.orders import ExecutionMode
from ..domain.thesis import SLOT_STATES, Thesis, ThesisState
from ..errors import StoreError
from . import theses as thesis_repo
from .db import Store, open_database
from .h13 import h13_looks, record_h13_look
from .mappers import read_date, read_stamp, stamp_text
from .orders import latest_mode_change

#: What the live store starts with, by what it is.
CARRIED: Final[Mapping[str, tuple[str, ...]]] = {
    "instruments, prices and market data": (
        "bars",
        "board_lots",
        "chain_snapshots",
        "curves",
        "fx_rates",
        "holdings",
        "holdings_files",
        "instruments",
        "macro",
        "share_changes",
        "share_doubts",
        "snapshots",
    ),
    "the markets found and what was measured on them": (
        "candidate_resolutions",
        "filed_isins",
        "isin_data_sets",
        "measurements",
        "option_shadow_entries",
        "scanner_rows",
        "stock_accounts",
        "stock_bars",
        "stock_companies",
        "stock_facts",
        "stock_incorporations",
        "stock_left",
        "stock_members",
        "stock_names",
        "stock_snapshots",
        "universe_rejections",
    ),
    "news, events and filings": (
        "cot_reports",
        "earnings_dates",
        "event_extractions",
        "event_markets",
        "event_snapshots",
        "filing_texts",
        "gdelt_days",
        "halt_feed_state",
        "insider_filings",
        "insider_owners",
        "insider_transactions",
        "ipo_terms",
        "news_items",
        "sec_filings",
        "source_health",
        "source_targets",
    ),
    "the ideas and their forward record": (
        "analyst_calls",
        "analyst_drafts",
        "idea_calls",
        "ledger_segments",
        "panel_calls",
        "theses",
        "thesis_grades",
        "thesis_live_checks",
        "thesis_log",
        "thesis_opinions",
        "thesis_probabilities",
        "thesis_reviews",
    ),
    "the scoreboard and the capital it gives": (
        "allocation_events",
        "h13_looks",
        "layer_events",
        "layer_months",
        "monitor_looks",
        "scoreboard_calls",
        "weight_sets",
    ),
    "what the owner holds elsewhere": ("external_positions",),
}

#: What stays in the paper account's store, by what it is.
LEFT: Final[Mapping[str, tuple[str, ...]]] = {
    "orders and fills": (
        "approvals",
        "broker_orders",
        "clearances",
        "fills",
        "intent_events",
        "intents",
        "stop_resizes",
    ),
    "positions, cash and their checks": (
        "account_reads",
        "cash_snap",
        "holding_assignments",
        "positions_snap",
        "reconciliations",
    ),
    "capital and money in and out": (
        "book_capital",
        "cash_events",
        "cash_flows",
        "flow_income",
        "managed_nav",
        "nav_history",
        "owner_questions",
        "question_events",
        "reservation_events",
        "withdrawal_reservations",
    ),
    "the tax record": (
        "tax_carry",
        "tax_engine",
        "tax_entries",
        "tax_fills",
        "tax_ledger_years",
        "tax_loss_windows",
        "tax_lots",
        "tax_openings",
        "tax_realisations",
        "tax_rebuilds",
        "tax_settled",
        "tax_share_changes",
    ),
    "options held": (
        "option_ledger",
        "option_positions",
        "thesis_options",
        "zombie_observations",
    ),
    "modes, brakes, drills and runs": (
        "breaker_events",
        "drills",
        "killswitch",
        "market_alarm_falls",
        "market_alarm_readings",
        "mode_audit",
        "run_steps",
        "runs",
        "service_stretches",
        "session_events",
    ),
    "exams and research, which have stores of their own": (
        "ranking_calls",
        "ranking_names",
        "ranking_probes",
        "reading_calls",
        "reading_events",
        "reading_parts",
        "reading_questions",
        "reading_reports",
        "reading_texts",
        "replay_cohorts",
        "replay_filings",
        "replay_names",
        "replay_probes",
        "replay_units",
        "research_history",
        "research_series",
        "research_trials",
    ),
    "what makes a store the live account's": ("live_store", "paper_evidence"),
}

#: The tables SQLite and the migration runner keep for themselves.
_BOOKKEEPING: Final = frozenset({"schema_migrations", "sqlite_sequence"})
#: The name the paper account's store is attached under.
_PAPER: Final = "paper_account"
#: Ends the name of a store that is still being built.
_UNFINISHED: Final = ".partial"
#: Why an idea open in the paper account is ended in the live store.
LEFT_WITH_PAPER: Final = "left_with_paper"


@dataclass(frozen=True, slots=True)
class LiveStart:
    """When, by whom and with which version the store was started for real money."""

    started_at: datetime
    started_by: str
    version: str


@dataclass(frozen=True, slots=True)
class EvidenceItem:
    """One criterion of the promotion gate on the paper account's record: ``passed`` is ``None``
    when it could not be measured."""

    name: str
    passed: bool | None
    detail: str


@dataclass(frozen=True, slots=True)
class PaperEvidence:
    """The paper account's record as the promotion gate read it from that account's own store:
    the criteria, and by model of the analyst the days the account held one of its ideas."""

    read_at: datetime
    version: str
    criteria: tuple[EvidenceItem, ...]
    idea_days: Mapping[str, frozenset[date]]

    @property
    def passed(self) -> bool:
        return bool(self.criteria) and all(item.passed is True for item in self.criteria)


@dataclass(frozen=True, slots=True)
class Started:
    """What :func:`start` did: the rows copied of each table and the ideas it ended."""

    rows: Mapping[str, int]
    ended: tuple[Thesis, ...]


# ── what a store says ──


def live_start(store: Store) -> LiveStart | None:
    """When the store was started for real money; ``None``: it never was."""
    row = store.execute("SELECT started_at, started_by, version FROM live_store").fetchone()
    if row is None:
        return None
    return LiveStart(
        read_stamp(row["started_at"], "live_store", "started_at"), row["started_by"], row["version"]
    )


def recorded_mode(store: Store, initial: ExecutionMode) -> ExecutionMode:
    """The mode the store records: its last change's; with none, ``initial`` (the configured one),
    which a live account's store never takes: it starts in shadow."""
    change = latest_mode_change(store)
    if change is not None:
        return change.to_mode
    return initial if live_start(store) is None else ExecutionMode.SHADOW


def latest_evidence(store: Store) -> PaperEvidence | None:
    """The last reading of the paper account's record; ``None``: there is none."""
    row = store.execute(
        "SELECT read_at, version, criteria, idea_days FROM paper_evidence "
        "ORDER BY evidence_id DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return None
    try:
        criteria = tuple(
            EvidenceItem(str(item["name"]), _met(item["passed"]), str(item["detail"]))
            for item in json.loads(row["criteria"])
        )
        days = {
            str(model): frozenset(read_date(day, "paper_evidence", "idea_days") for day in listed)
            for model, listed in json.loads(row["idea_days"]).items()
        }
    except (KeyError, TypeError) as exc:
        raise StoreError(f"paper_evidence cannot be read: {exc!r}") from exc
    return PaperEvidence(
        read_stamp(row["read_at"], "paper_evidence", "read_at"), row["version"], criteria, days
    )


def _met(value: object) -> bool | None:
    if value is None or isinstance(value, bool):
        return value
    raise TypeError(f"{value!r} is neither met, not met nor unmeasured")


def _insert_evidence(store: Store, evidence: PaperEvidence) -> None:
    store.execute(
        "INSERT INTO paper_evidence (read_at, version, criteria, idea_days) VALUES (?, ?, ?, ?)",
        (
            stamp_text(evidence.read_at),
            evidence.version,
            json.dumps(
                [
                    {"name": item.name, "passed": item.passed, "detail": item.detail}
                    for item in evidence.criteria
                ]
            ),
            json.dumps(
                {
                    model: [day.isoformat() for day in sorted(days)]
                    for model, days in sorted(evidence.idea_days.items())
                }
            ),
        ),
    )


# ── the copy ──


def _tables(groups: Mapping[str, tuple[str, ...]]) -> tuple[str, ...]:
    return tuple(table for tables in groups.values() for table in tables)


def rows_in(store: Store, tables: Iterable[str]) -> int:
    """How many rows the store holds in ``tables`` together."""
    return sum(
        int(store.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]) for table in tables
    )


def unclassified(store: Store) -> list[str]:
    """The store's tables that neither :data:`CARRIED` nor :data:`LEFT` names."""
    known = _BOOKKEEPING.union(_tables(CARRIED), _tables(LEFT))
    return [table for table in store.table_names() if table not in known]


def _attached(target: Path, paper: Path, *, busy_timeout_ms: int) -> Store:
    """``target`` open for writing with the paper account's store attached read-only. It keeps no
    write-ahead log while it is built, so the file is whole when it takes its name."""
    connection = sqlite3.connect(target.resolve().as_uri(), uri=True, autocommit=True)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode = DELETE")
        connection.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
        connection.execute(
            f"ATTACH DATABASE ? AS {_PAPER}", (f"{paper.resolve().as_uri()}?mode=ro",)
        )
    except sqlite3.Error:
        connection.close()
        raise
    return Store(connection, str(target))


def _copy(store: Store, table: str) -> int:
    columns = ", ".join(
        f'"{row["name"]}"' for row in store.execute(f'PRAGMA main.table_info("{table}")')
    )
    return store.execute(
        f'INSERT INTO main."{table}" ({columns}) SELECT {columns} FROM {_PAPER}."{table}"'
    ).rowcount


def _end_open_ideas(store: Store, at: datetime, actor: str) -> list[Thesis]:
    """Every idea that holds a place in the paper account's book is ended here: its position is
    that account's."""
    ended: list[Thesis] = []
    for thesis in thesis_repo.theses(store, as_of=at.date(), states=SLOT_STATES):
        active = thesis.state is ThesisState.ACTIVE
        ended.append(
            thesis_repo.move(
                store,
                thesis.thesis_id,
                ThesisState.CLOSED if active else ThesisState.WITHDRAWN,
                at=at,
                actor=actor,
                detail="left with the paper account when the live account's store was started: "
                + ("its position is there" if active else "it was approved to be bought there"),
                exit_reason=LEFT_WITH_PAPER,
            )
        )
    return ended


def _clear_unfinished(target: Path) -> Path:
    """The name a store is built under beside ``target``, free of what a broken try left."""
    partial = target.with_name(target.name + _UNFINISHED)
    for end in ("", "-journal", "-wal", "-shm"):
        partial.with_name(partial.name + end).unlink(missing_ok=True)
    return partial


def start(
    paper: Store,
    target: Path,
    *,
    started: LiveStart,
    evidence: PaperEvidence,
    busy_timeout_ms: int,
    synchronous: str,
) -> Started:
    """Build the live account's store at ``target`` from ``paper``, the paper account's open
    store. Refuses a target that exists, a source that is a live store itself and a table no one
    decided on; whatever goes wrong, ``target`` is not there."""
    _paper_account(paper)
    if target.exists():
        raise StoreError(f"{target} exists already: a live account's store is started once")
    undecided = unclassified(paper)
    if undecided:
        raise StoreError(
            f"nobody decided whether {', '.join(undecided)} goes with the live account's store"
        )
    partial = _clear_unfinished(target)
    try:
        open_database(partial, busy_timeout_ms=busy_timeout_ms, synchronous=synchronous).close()
        store = _attached(partial, Path(paper.path), busy_timeout_ms=busy_timeout_ms)
        try:
            # Foreign keys stay off while the tables arrive in any order, and are checked whole
            # before the commit, as the migration runner does.
            with store.transaction():
                rows = {table: _copy(store, table) for table in _tables(CARRIED)}
                ended = _end_open_ideas(store, started.started_at, started.started_by)
                store.execute(
                    "INSERT INTO live_store (singleton, started_at, started_by, version) "
                    "VALUES (1, ?, ?, ?)",
                    (stamp_text(started.started_at), started.started_by, started.version),
                )
                _insert_evidence(store, evidence)
                if store.execute("PRAGMA main.foreign_key_check").fetchall():
                    raise StoreError("the copy left rows that point to rows it did not bring")
        finally:
            store.close()
        partial.rename(target)
    except sqlite3.Error as exc:
        raise StoreError(f"the live account's store could not be built: {exc}") from exc
    finally:
        _clear_unfinished(target)
    return Started(rows, tuple(ended))


def _paper_account(store: Store) -> None:
    if live_start(store) is not None:
        raise StoreError(f"{store.path} is a live account's store, not a paper account's")


def record_evidence(live: Store, paper: Store, evidence: PaperEvidence) -> int:
    """Add a newer reading of the paper account's record to the live store, with the looks the
    thesis book took of the shadow and paper records since. Returns how many looks are new."""
    if live_start(live) is None:
        raise StoreError(f"{live.path} was never started as a live account's store")
    _paper_account(paper)
    looks = [look for look in h13_looks(paper) if look.record != "live"]
    with live.transaction():
        _insert_evidence(live, evidence)
        return sum(record_h13_look(live, look) for look in looks)


def copy_database(source: Path, target: Path) -> None:
    """A whole copy of a database another process may be using (the research store)."""
    if target.exists():
        raise StoreError(f"{target} exists already")
    partial = _clear_unfinished(target)
    try:
        with (
            closing(sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)) as read,
            closing(sqlite3.connect(partial)) as written,
        ):
            read.backup(written)
        partial.rename(target)
    except sqlite3.Error as exc:
        raise StoreError(f"{source} could not be copied: {exc}") from exc
    finally:
        _clear_unfinished(target)
