"""The stock screen's records: the SEC's listing snapshots and the names that left them, each
company's SIC and incorporation, the XBRL frame values as read, Yahoo's daily bars, and the annual
accounts and board lots of shares listed elsewhere, and the ISINs the funds state
(``019_stocks``, ``020_stock_incorporations``, ``034_stock_accounts``, ``035_board_lots``,
``038_filed_isins``).

Every read of what was collected takes a keyword-only ``as_of`` and sees the rows whose
``known_at`` falls before its end. The collector's own bookkeeping (what is held already, which
companies still lack a SIC) reads the whole store: it decides what to ask for next, never what a
view shows.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import sqlite3
from collections.abc import Callable, Iterable, Iterator, Sequence
from datetime import date, datetime
from typing import NamedTuple

from ..domain.stocks import (
    BoardLot,
    FiledIsin,
    IsinDataSet,
    LeftListing,
    ListingSnapshot,
    StockAccount,
    StockBar,
    StockFact,
    StockListing,
)
from ..errors import StoreError
from .db import Store
from .mappers import cutoff_text, date_text, read_date, read_stamp, stamp_text

_FACT_COLUMNS = "cik, input, period, period_end, value, accession, known_at"
_ACCOUNT_COLUMNS = "symbol, input, period_end, currency, value, known_at"
_LOT_COLUMNS = "exchange, ticker, lot, isin, known_at"
_BAR_COLUMNS = "symbol, session, close, volume, change, known_at"


class HeldBar(NamedTuple):
    """A stored session as the screen reads it in bulk (no validation per row)."""

    symbol: str
    session: date
    close: float
    volume: float | None
    change: float | None


def _read[T](table: str, row: sqlite3.Row, make: Callable[[], T]) -> T:
    try:
        return make()
    except ValueError as error:
        raise StoreError(f"{table} row {tuple(row)[:3]!r} cannot be read: {error}") from None


# ── listings ──


def _snapshot(row: sqlite3.Row) -> ListingSnapshot:
    return _read(
        "stock_snapshots",
        row,
        lambda: ListingSnapshot(
            snapshot_id=row["snapshot_id"],
            known_at=read_stamp(row["known_at"], "stock_snapshots", "known_at"),
            listed=row["listed"],
            content_sha256=row["content_sha256"],
        ),
    )


def latest_snapshot_held(store: Store) -> ListingSnapshot | None:
    """The newest snapshot in the store (the collector's comparison base)."""
    row = store.execute(
        "SELECT snapshot_id, known_at, listed, content_sha256 FROM stock_snapshots "
        "ORDER BY snapshot_id DESC LIMIT 1"
    ).fetchone()
    return None if row is None else _snapshot(row)


def save_snapshot(
    store: Store, listings: Sequence[StockListing], *, known_at: datetime, content_sha256: str
) -> tuple[ListingSnapshot, tuple[LeftListing, ...]]:
    """Keep a snapshot whole, the words of each name not held yet, and every name the previous
    snapshot listed that this one does not, as left_listing."""
    if not listings:
        raise StoreError("a snapshot lists at least one name")
    with store.transaction():
        previous = latest_snapshot_held(store)
        cursor = store.execute(
            "INSERT INTO stock_snapshots (known_at, listed, content_sha256) VALUES (?, ?, ?)",
            (stamp_text(known_at), len(listings), content_sha256),
        )
        snapshot_id = cursor.lastrowid
        if snapshot_id is None:  # pragma: no cover - sqlite always assigns one
            raise StoreError("the snapshot was not given an id")
        store.executemany(
            "INSERT INTO stock_members (snapshot_id, ticker, cik) VALUES (?, ?, ?) "
            "ON CONFLICT DO NOTHING",
            [(snapshot_id, listing.ticker, listing.cik) for listing in listings],
        )
        store.executemany(
            "INSERT INTO stock_names (ticker, cik, name, exchange, venue, known_at) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
            [
                (s.ticker, s.cik, s.name, s.exchange, s.venue, stamp_text(known_at))
                for s in listings
            ],
        )
        left: list[LeftListing] = []
        if previous is not None:
            now = {(listing.ticker, listing.cik) for listing in listings}
            before = store.execute(
                "SELECT ticker, cik FROM stock_members WHERE snapshot_id = ? ORDER BY ticker, cik",
                (previous.snapshot_id,),
            ).fetchall()
            gone = [(row["ticker"], row["cik"]) for row in before if (row[0], row[1]) not in now]
            store.executemany(
                "INSERT INTO stock_left (ticker, cik, last_snapshot, left_snapshot) "
                "VALUES (?, ?, ?, ?)",
                [(ticker, cik, previous.snapshot_id, snapshot_id) for ticker, cik in gone],
            )
            left = [
                LeftListing(
                    cik=cik, ticker=ticker, last_seen_at=previous.known_at, left_at=known_at
                )
                for ticker, cik in gone
            ]
    snapshot = ListingSnapshot(
        snapshot_id=snapshot_id,
        known_at=known_at,
        listed=len(listings),
        content_sha256=content_sha256,
    )
    return snapshot, tuple(left)


def snapshot_as_of(store: Store, *, as_of: date, first: bool = False) -> ListingSnapshot | None:
    """The newest snapshot collected by the end of ``as_of`` (the oldest with ``first``)."""
    order = "ASC" if first else "DESC"
    row = store.execute(
        "SELECT snapshot_id, known_at, listed, content_sha256 FROM stock_snapshots "
        f"WHERE known_at < ? ORDER BY snapshot_id {order} LIMIT 1",
        (cutoff_text(as_of),),
    ).fetchone()
    return None if row is None else _snapshot(row)


def listed(store: Store, snapshot: ListingSnapshot) -> tuple[StockListing, ...]:
    """Every name ``snapshot`` kept, by ticker."""
    rows = store.execute(
        "SELECT m.ticker, m.cik, n.name, n.exchange, n.venue FROM stock_members m "
        "JOIN stock_names n ON n.ticker = m.ticker AND n.cik = m.cik "
        "WHERE m.snapshot_id = ? ORDER BY m.ticker, m.cik",
        (snapshot.snapshot_id,),
    ).fetchall()
    return tuple(_listing(row) for row in rows)


def _listing(row: sqlite3.Row) -> StockListing:
    return _read(
        "stock_members",
        row,
        lambda: StockListing(
            cik=row["cik"],
            ticker=row["ticker"],
            name=row["name"],
            exchange=row["exchange"],
            venue=row["venue"],
        ),
    )


def left_listings(store: Store, *, as_of: date) -> tuple[LeftListing, ...]:
    """Every name that left the listings by the end of ``as_of``, oldest first."""
    rows = store.execute(
        "SELECT l.ticker, l.cik, a.known_at AS last_seen_at, b.known_at AS left_at "
        "FROM stock_left l JOIN stock_snapshots a ON a.snapshot_id = l.last_snapshot "
        "JOIN stock_snapshots b ON b.snapshot_id = l.left_snapshot "
        "WHERE b.known_at < ? ORDER BY b.snapshot_id, l.ticker",
        (cutoff_text(as_of),),
    ).fetchall()
    return tuple(_left(row) for row in rows)


def _left(row: sqlite3.Row) -> LeftListing:
    return _read(
        "stock_left",
        row,
        lambda: LeftListing(
            cik=row["cik"],
            ticker=row["ticker"],
            last_seen_at=read_stamp(row["last_seen_at"], "stock_left", "last_seen_at"),
            left_at=read_stamp(row["left_at"], "stock_left", "left_at"),
        ),
    )


def symbol_ciks(store: Store, *, as_of: date) -> dict[str, int]:
    """Every ticker ever listed by the end of ``as_of``, with its company (current and gone)."""
    rows = store.execute(
        "SELECT ticker, cik FROM stock_names WHERE known_at < ? ORDER BY ticker, known_at",
        (cutoff_text(as_of),),
    ).fetchall()
    return {row["ticker"]: row["cik"] for row in rows}


def names_held(store: Store, *, as_of: date) -> tuple[tuple[str, int], ...]:
    """Every ticker a company has been listed under by the end of ``as_of``, with the company, by
    ticker: a ticker two have had is there twice."""
    rows = store.execute(
        "SELECT ticker, cik FROM stock_names WHERE known_at < ? ORDER BY ticker, cik",
        (cutoff_text(as_of),),
    )
    return tuple((row["ticker"], row["cik"]) for row in rows)


def handed_over(store: Store, *, as_of: date) -> dict[str, date]:
    """The tickers more than one company has had by the end of ``as_of``, with the day the last to
    take it was first seen under it: the bars before that day are another company's."""
    rows = store.execute(
        "SELECT ticker, MAX(known_at) AS taken FROM stock_names WHERE known_at < ? "
        "GROUP BY ticker HAVING COUNT(*) > 1",
        (cutoff_text(as_of),),
    ).fetchall()
    return {
        row["ticker"]: read_stamp(row["taken"], "stock_names", "known_at").date() for row in rows
    }


# ── companies ──


def ciks_without_sic(store: Store, *, limit: int) -> tuple[int, ...]:
    """Companies of the newest snapshot whose submissions were never read for their SIC or their
    incorporation, at most ``limit``."""
    rows = store.execute(
        "SELECT DISTINCT m.cik FROM stock_members m "
        "LEFT JOIN stock_companies c ON c.cik = m.cik "
        "LEFT JOIN stock_incorporations i ON i.cik = m.cik "
        "WHERE m.snapshot_id = (SELECT MAX(snapshot_id) FROM stock_snapshots) "
        "AND (c.cik IS NULL OR i.cik IS NULL) ORDER BY m.cik LIMIT ?",
        (limit,),
    ).fetchall()
    return tuple(row["cik"] for row in rows)


def save_company(
    store: Store,
    cik: int,
    sic: int | None,
    *,
    known_at: datetime,
    incorporated: str | None = None,
) -> None:
    """A company's SIC and EDGAR incorporation code as its submissions state them; what is
    already held is kept."""
    with store.transaction():
        store.execute(
            "INSERT INTO stock_companies (cik, sic, known_at) VALUES (?, ?, ?) "
            "ON CONFLICT (cik) DO NOTHING",
            (cik, sic, stamp_text(known_at)),
        )
        store.execute(
            "INSERT INTO stock_incorporations (cik, code, known_at) VALUES (?, ?, ?) "
            "ON CONFLICT (cik) DO NOTHING",
            (cik, incorporated, stamp_text(known_at)),
        )


def incorporation(store: Store, cik: int, *, as_of: date) -> str | None:
    """A company's EDGAR incorporation code known by the end of ``as_of``; ``None`` when the SEC
    states none or it was not read by then."""
    row = store.execute(
        "SELECT code FROM stock_incorporations WHERE cik = ? AND known_at < ?",
        (cik, cutoff_text(as_of)),
    ).fetchone()
    return None if row is None else row["code"]


def company_sics(store: Store, *, as_of: date) -> dict[int, int | None]:
    """Each company's SIC known by the end of ``as_of`` (``None``: the SEC states none)."""
    rows = store.execute(
        "SELECT cik, sic FROM stock_companies WHERE known_at < ?", (cutoff_text(as_of),)
    ).fetchall()
    return {row["cik"]: row["sic"] for row in rows}


# ── fundamentals ──


def _fact(row: sqlite3.Row) -> StockFact:
    return _read(
        "stock_facts",
        row,
        lambda: StockFact(
            cik=row["cik"],
            input=row["input"],
            period=row["period"],
            period_end=read_date(row["period_end"], "stock_facts", "period_end"),
            value=row["value"],
            accession=row["accession"],
            known_at=read_stamp(row["known_at"], "stock_facts", "known_at"),
        ),
    )


def save_facts(store: Store, facts: Iterable[StockFact]) -> int:
    """Store each value that differs from the newest held for its company, input and period
    (or is the first); return how many were new. Nothing held is changed."""
    saved = 0
    with store.transaction():
        for fact in facts:
            held = store.execute(
                f"SELECT {_FACT_COLUMNS} FROM stock_facts WHERE cik = ? AND input = ? "
                "AND period = ? ORDER BY known_at DESC LIMIT 1",
                (fact.cik, fact.input, fact.period),
            ).fetchone()
            if held is not None:
                same = _fact(held)
                if (same.value, same.period_end, same.accession) == (
                    fact.value,
                    fact.period_end,
                    fact.accession,
                ):
                    continue
            store.execute(
                f"INSERT INTO stock_facts ({_FACT_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT DO NOTHING",
                (
                    fact.cik,
                    fact.input,
                    fact.period,
                    date_text(fact.period_end),
                    fact.value,
                    fact.accession,
                    stamp_text(fact.known_at),
                ),
            )
            saved += 1
    return saved


def facts(store: Store, *, as_of: date) -> tuple[StockFact, ...]:
    """For each company, input and period, the newest value read by the end of ``as_of``."""
    rows = store.execute(
        f"SELECT {_FACT_COLUMNS} FROM stock_facts f WHERE known_at = ("
        "SELECT MAX(known_at) FROM stock_facts g WHERE g.cik = f.cik AND g.input = f.input "
        "AND g.period = f.period AND g.known_at < ?) ORDER BY cik, input, period",
        (cutoff_text(as_of),),
    ).fetchall()
    return tuple(_fact(row) for row in rows)


# ── accounts abroad ──


def accounts(store: Store, *, as_of: date) -> tuple[StockAccount, ...]:
    """For each symbol, input and year, the newest value read by the end of ``as_of``."""
    rows = store.execute(
        f"SELECT {_ACCOUNT_COLUMNS} FROM stock_accounts a WHERE known_at = ("
        "SELECT MAX(known_at) FROM stock_accounts b WHERE b.symbol = a.symbol "
        "AND b.input = a.input AND b.period_end = a.period_end AND b.known_at < ?) "
        "ORDER BY symbol, input, period_end",
        (cutoff_text(as_of),),
    ).fetchall()
    return tuple(_account(row) for row in rows)


def _account(row: sqlite3.Row) -> StockAccount:
    return _read(
        "stock_accounts",
        row,
        lambda: StockAccount(
            symbol=row["symbol"],
            input=row["input"],
            period_end=read_date(row["period_end"], "stock_accounts", "period_end"),
            currency=row["currency"],
            value=row["value"],
            known_at=read_stamp(row["known_at"], "stock_accounts", "known_at"),
        ),
    )


def save_accounts(store: Store, found: Iterable[StockAccount]) -> int:
    """Store each value that differs from the newest held for its symbol, input and year (or is
    the first); return how many were new. Nothing held is changed."""
    saved = 0
    with store.transaction():
        for account in found:
            held = store.execute(
                f"SELECT {_ACCOUNT_COLUMNS} FROM stock_accounts WHERE symbol = ? AND input = ? "
                "AND period_end = ? ORDER BY known_at DESC LIMIT 1",
                (account.symbol, account.input, date_text(account.period_end)),
            ).fetchone()
            if held is not None:
                same = _account(held)
                if (same.value, same.currency) == (account.value, account.currency):
                    continue
            store.execute(
                f"INSERT INTO stock_accounts ({_ACCOUNT_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT DO NOTHING",
                (
                    account.symbol,
                    account.input,
                    date_text(account.period_end),
                    account.currency,
                    account.value,
                    stamp_text(account.known_at),
                ),
            )
            saved += 1
    return saved


# ── board lots ──


def board_lots(store: Store, *, as_of: date) -> dict[tuple[str, str], BoardLot]:
    """The newest lot stated by the end of ``as_of`` for each share, by exchange and ticker."""
    rows = store.execute(
        f"SELECT {_LOT_COLUMNS} FROM board_lots a WHERE known_at = ("
        "SELECT MAX(known_at) FROM board_lots b WHERE b.exchange = a.exchange "
        "AND b.ticker = a.ticker AND b.known_at < ?)",
        (cutoff_text(as_of),),
    ).fetchall()
    return {(lot.exchange, lot.ticker): lot for lot in map(_lot, rows)}


def _lot(row: sqlite3.Row) -> BoardLot:
    return _read(
        "board_lots",
        row,
        lambda: BoardLot(
            exchange=row["exchange"],
            ticker=row["ticker"],
            lot=row["lot"],
            isin=row["isin"],
            known_at=read_stamp(row["known_at"], "board_lots", "known_at"),
        ),
    )


def save_board_lots(store: Store, lots: Sequence[BoardLot]) -> int:
    """Store each lot that differs from the newest held for its share (or is the first); return
    how many were new. Nothing held is changed."""
    saved = 0
    with store.transaction():
        rows = store.execute(
            f"SELECT {_LOT_COLUMNS}, MAX(known_at) FROM board_lots GROUP BY exchange, ticker"
        ).fetchall()
        held = {(row["exchange"], row["ticker"]): (row["lot"], row["isin"]) for row in rows}
        for lot in lots:
            if held.get((lot.exchange, lot.ticker)) == (lot.lot, lot.isin):
                continue
            store.execute(
                f"INSERT INTO board_lots ({_LOT_COLUMNS}) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT DO NOTHING",
                (lot.exchange, lot.ticker, lot.lot, lot.isin, stamp_text(lot.known_at)),
            )
            saved += 1
    return saved


# ── ISINs ──


def isin_data_sets(store: Store) -> frozenset[str]:
    """The quarters held (what the collector need not ask for again)."""
    return frozenset(
        row["data_set"] for row in store.execute("SELECT data_set FROM isin_data_sets")
    )


def save_filed_isins(store: Store, data_set: IsinDataSet, filed: Sequence[FiledIsin]) -> None:
    """Keep one quarter's ISINs whole."""
    with store.transaction():
        store.execute(
            "INSERT INTO isin_data_sets (data_set, ended_on, known_at) VALUES (?, ?, ?)",
            (data_set.data_set, date_text(data_set.ended_on), stamp_text(data_set.known_at)),
        )
        store.executemany(
            "INSERT INTO filed_isins (data_set, ticker, currency, isin, filers) "
            "VALUES (?, ?, ?, ?, ?)",
            [(data_set.data_set, f.ticker, f.currency, f.isin, f.filers) for f in filed],
        )


def filed_isins(
    store: Store, *, ticker: str, currency: str, as_of: date
) -> tuple[IsinDataSet, tuple[FiledIsin, ...]] | None:
    """The newest quarter held by the end of ``as_of`` and the ISINs its funds state for
    ``ticker`` in ``currency``, most stated first; ``None`` while no quarter is held."""
    row = store.execute(
        "SELECT data_set, ended_on, known_at FROM isin_data_sets WHERE known_at < ? "
        "ORDER BY ended_on DESC LIMIT 1",
        (cutoff_text(as_of),),
    ).fetchone()
    if row is None:
        return None
    data_set = _read(
        "isin_data_sets",
        row,
        lambda: IsinDataSet(
            data_set=row["data_set"],
            ended_on=read_date(row["ended_on"], "isin_data_sets", "ended_on"),
            known_at=read_stamp(row["known_at"], "isin_data_sets", "known_at"),
        ),
    )
    rows = store.execute(
        "SELECT ticker, currency, isin, filers FROM filed_isins "
        "WHERE data_set = ? AND ticker = ? AND currency = ? ORDER BY filers DESC, isin",
        (data_set.data_set, ticker, currency),
    ).fetchall()
    return data_set, _read(
        "filed_isins",
        row,
        lambda: tuple(
            FiledIsin(
                ticker=found["ticker"],
                currency=found["currency"],
                isin=found["isin"],
                filers=found["filers"],
            )
            for found in rows
        ),
    )


# ── bars ──


def last_sessions(store: Store) -> dict[str, date]:
    """Each symbol's newest session held (what its next read starts from)."""
    rows = store.execute("SELECT symbol, MAX(session) AS last FROM stock_bars GROUP BY symbol")
    return {row["symbol"]: read_date(row["last"], "stock_bars", "session") for row in rows}


def save_bars(store: Store, bars: Sequence[StockBar]) -> int:
    """Store the sessions not held yet; a session held is never replaced."""
    if not bars:
        return 0
    with store.transaction():
        before = store.connection.total_changes
        store.executemany(
            f"INSERT INTO stock_bars ({_BAR_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (symbol, session) DO NOTHING",
            [
                (
                    bar.symbol,
                    date_text(bar.session),
                    bar.close,
                    bar.volume,
                    bar.change,
                    stamp_text(bar.known_at),
                )
                for bar in bars
            ],
        )
        return store.connection.total_changes - before


def first_session(store: Store, *, as_of: date) -> date | None:
    """The oldest session of any bar collected by the end of ``as_of``."""
    row = store.execute(
        "SELECT MIN(session) AS first FROM stock_bars WHERE known_at < ? AND session <= ?",
        (cutoff_text(as_of), date_text(as_of)),
    ).fetchone()
    return (
        None
        if row is None or row["first"] is None
        else read_date(row["first"], "stock_bars", "session")
    )


def bars_since(store: Store, *, since: date, as_of: date) -> tuple[HeldBar, ...]:
    """Every bar of a session from ``since`` to ``as_of`` collected by the end of ``as_of``, by
    symbol and session."""
    rows = store.execute(
        "SELECT symbol, session, close, volume, change FROM stock_bars "
        "WHERE known_at < ? AND session >= ? AND session <= ? ORDER BY symbol, session",
        (cutoff_text(as_of), date_text(since), date_text(as_of)),
    ).fetchall()
    return tuple(
        HeldBar(row[0], date.fromisoformat(row[1]), row[2], row[3], row[4]) for row in rows
    )


def bars_of(store: Store, symbol: str, *, as_of: date) -> tuple[HeldBar, ...]:
    """Every bar of a symbol to ``as_of`` collected by its end, by session."""
    rows = store.execute(
        "SELECT symbol, session, close, volume, change FROM stock_bars "
        "WHERE symbol = ? AND known_at < ? AND session <= ? ORDER BY session",
        (symbol, cutoff_text(as_of), date_text(as_of)),
    )
    return tuple(
        HeldBar(row[0], date.fromisoformat(row[1]), row[2], row[3], row[4]) for row in rows
    )


def changes(store: Store, *, as_of: date) -> Iterator[tuple[str, date, float]]:
    """Every change of a session to ``as_of`` collected by its end, with its symbol, one at a time:
    there are millions."""
    for row in store.execute(
        "SELECT symbol, session, change FROM stock_bars "
        "WHERE change IS NOT NULL AND known_at < ? AND session <= ?",
        (cutoff_text(as_of), date_text(as_of)),
    ):
        yield row[0], date.fromisoformat(row[1]), row[2]


def recent_bars(store: Store, *, sessions: int, as_of: date) -> tuple[HeldBar, ...]:
    """Each symbol's last ``sessions`` bars to ``as_of`` collected by its end, by symbol and
    session."""
    rows = store.execute(
        "SELECT symbol, session, close, volume, change FROM ("
        "SELECT symbol, session, close, volume, change, ROW_NUMBER() OVER ("
        "PARTITION BY symbol ORDER BY session DESC) AS n FROM stock_bars "
        "WHERE known_at < ? AND session <= ?) WHERE n <= ? ORDER BY symbol, session",
        (cutoff_text(as_of), date_text(as_of), sessions),
    ).fetchall()
    return tuple(
        HeldBar(row[0], date.fromisoformat(row[1]), row[2], row[3], row[4]) for row in rows
    )
