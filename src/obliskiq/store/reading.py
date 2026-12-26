"""Whether a model that reads a company's filing picks the winners, in the replay's own store
(033_analyst_reading; H20): the events of each part of the exam with the facts and the text shown,
the memory questions, each event asked, and each reading. No other registration's grading reads
these tables, and what they cost counts in the replay's spend (``store/replay.py``).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import json
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal

from ..domain.analyst import REPLAY
from ..domain.sources import ExtractionStatus
from .db import Store
from .mappers import date_text, read_date, read_stamp, stamp_text

type Setting = Literal["first", "fallback"]
#: What is fixed together: the first check's year, the first reading's window, and what the second
#: adds to it.
type Part = Literal["check", "first", "second"]


@dataclass(frozen=True, slots=True)
class ReadingEvent:
    """A special situation with what was known of its company on the filing's date (``facts`` in log
    returns and dollars, those known), and where its prices come from (``None``: nowhere)."""

    kind: str
    cik: int
    filed: date
    accession: str
    company: str
    ticker: str | None
    industry: str
    sic: str
    source: str | None
    price: float | None
    facts: Mapping[str, float] = field(default_factory=dict)
    #: A cluster's purchases, a line each, and the 8-K with results read beside them.
    purchases: str | None = None
    results: str | None = None
    event_id: int = 0


@dataclass(frozen=True, slots=True)
class MemoryQuestion:
    quarter: str
    seq: int
    sheet_date: date
    ticker: str
    company: str
    rose: bool


@dataclass(frozen=True, slots=True)
class ReadingCall:
    """One event asked of the model and the probability it gave (``None``: an invalid answer)."""

    event_id: int
    provider: str
    model_id: str
    setting: Setting
    turn: int
    status: ExtractionStatus
    probability: float | None
    output: str
    error: str | None
    prompt_sha256: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    produced_at: datetime

    @property
    def valid(self) -> bool:
        return self.status is ExtractionStatus.OK


@dataclass(frozen=True, slots=True)
class ReadingReport:
    """A reading as it was made: ``beats_fund`` is the second yardstick (``None``: not measured)."""

    companies: Literal["all", "small"]
    read_on: date
    reading: Literal["go_on", "stop", "cannot_tell"]
    estimate: float | None
    beats_fund: bool | None
    report: str


# ── the events and their texts ──


def fix_part(
    store: Store,
    exam: str,
    part: Part,
    events: Sequence[ReadingEvent],
    questions: Sequence[MemoryQuestion] = (),
    *,
    at: datetime,
) -> None:
    """A part's events, with the memory questions drawn with it, together or none."""
    with store.transaction():
        store.execute(
            "INSERT INTO reading_parts (exam, part, fixed_at) VALUES (?, ?, ?)",
            (exam, part, stamp_text(at)),
        )
        store.executemany(
            "INSERT INTO reading_events (exam, part, kind, cik, filed, accession, company, ticker, "
            "industry, sic, source, price, facts, purchases, results) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    exam,
                    part,
                    e.kind,
                    e.cik,
                    date_text(e.filed),
                    e.accession,
                    e.company,
                    e.ticker,
                    e.industry,
                    e.sic,
                    e.source,
                    e.price,
                    json.dumps(dict(e.facts)),
                    e.purchases,
                    e.results,
                )
                for e in events
            ],
        )
        store.executemany(
            "INSERT INTO reading_questions (exam, quarter, seq, sheet_date, ticker, company, rose) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (exam, q.quarter, q.seq, date_text(q.sheet_date), q.ticker, q.company, int(q.rose))
                for q in questions
            ],
        )


def fixed_parts(store: Store, exam: str) -> set[Part]:
    rows = store.execute("SELECT part FROM reading_parts WHERE exam = ?", (exam,)).fetchall()
    return {row["part"] for row in rows}


def _event(row: sqlite3.Row) -> ReadingEvent:
    return ReadingEvent(
        kind=row["kind"],
        cik=int(row["cik"]),
        filed=read_date(row["filed"], "reading_events", "filed"),
        accession=row["accession"],
        company=row["company"],
        ticker=row["ticker"],
        industry=row["industry"],
        sic=row["sic"],
        source=row["source"],
        price=row["price"],
        facts={name: float(value) for name, value in json.loads(row["facts"]).items()},
        purchases=row["purchases"],
        results=row["results"],
        event_id=int(row["event_id"]),
    )


def events(store: Store, exam: str, *parts: Part) -> list[ReadingEvent]:
    """The events of ``parts``, by filing date, kind and company."""
    rows = store.execute(
        "SELECT event_id, kind, cik, filed, accession, company, ticker, industry, sic, source, "
        "price, facts, purchases, results FROM reading_events "
        f"WHERE exam = ? AND part IN ({', '.join('?' * len(parts))}) ORDER BY filed, kind, cik",
        (exam, *parts),
    ).fetchall()
    return [_event(row) for row in rows]


def questions(store: Store, exam: str) -> list[MemoryQuestion]:
    rows = store.execute(
        "SELECT quarter, seq, sheet_date, ticker, company, rose FROM reading_questions "
        "WHERE exam = ? ORDER BY quarter, seq",
        (exam,),
    ).fetchall()
    return [
        MemoryQuestion(
            quarter=row["quarter"],
            seq=int(row["seq"]),
            sheet_date=read_date(row["sheet_date"], "reading_questions", "sheet_date"),
            ticker=row["ticker"],
            company=row["company"],
            rose=bool(row["rose"]),
        )
        for row in rows
    ]


def save_text(store: Store, event_id: int, text: str) -> None:
    with store.transaction():
        store.execute(
            "INSERT INTO reading_texts (event_id, text) VALUES (?, ?)",
            (event_id, text),
        )


def text_of(store: Store, event_id: int) -> str | None:
    row = store.execute("SELECT text FROM reading_texts WHERE event_id = ?", (event_id,)).fetchone()
    return None if row is None else str(row["text"])


def with_text(store: Store) -> set[int]:
    """The events whose text is held."""
    return {row["event_id"] for row in store.execute("SELECT event_id FROM reading_texts")}


# ── the calls ──


def record_call(store: Store, call: ReadingCall) -> None:
    with store.transaction():
        store.execute(
            "INSERT INTO reading_calls (event_id, provider, model_id, setting, turn, status, "
            "probability, output, error, prompt_sha256, input_tokens, output_tokens, cost_usd, "
            "produced_at, record) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                call.event_id,
                call.provider,
                call.model_id,
                call.setting,
                call.turn,
                call.status.value,
                call.probability,
                call.output,
                call.error,
                call.prompt_sha256,
                call.input_tokens,
                call.output_tokens,
                call.cost_usd,
                stamp_text(call.produced_at),
                REPLAY,
            ),
        )


def calls(store: Store, exam: str) -> list[ReadingCall]:
    """Every event asked, in the order asked."""
    rows = store.execute(
        "SELECT c.event_id, provider, model_id, setting, turn, status, probability, output, error, "
        "prompt_sha256, input_tokens, output_tokens, cost_usd, produced_at FROM reading_calls c "
        "JOIN reading_events e ON e.event_id = c.event_id WHERE e.exam = ? ORDER BY call_id",
        (exam,),
    ).fetchall()
    return [
        ReadingCall(
            event_id=int(row["event_id"]),
            provider=row["provider"],
            model_id=row["model_id"],
            setting=row["setting"],
            turn=int(row["turn"]),
            status=ExtractionStatus(row["status"]),
            probability=row["probability"],
            output=row["output"],
            error=row["error"],
            prompt_sha256=row["prompt_sha256"],
            input_tokens=int(row["input_tokens"]),
            output_tokens=int(row["output_tokens"]),
            cost_usd=float(row["cost_usd"]),
            produced_at=read_stamp(row["produced_at"], "reading_calls", "produced_at"),
        )
        for row in rows
    ]


# ── the readings ──


def record_report(store: Store, exam: str, made: ReadingReport) -> None:
    with store.transaction():
        store.execute(
            "INSERT INTO reading_reports (exam, companies, read_on, reading, estimate, beats_fund, "
            "report) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                exam,
                made.companies,
                date_text(made.read_on),
                made.reading,
                made.estimate,
                None if made.beats_fund is None else int(made.beats_fund),
                made.report,
            ),
        )


def reports(store: Store, exam: str) -> list[ReadingReport]:
    """The readings made, in the order they were."""
    rows = store.execute(
        "SELECT companies, read_on, reading, estimate, beats_fund, report FROM reading_reports "
        "WHERE exam = ? ORDER BY companies",
        (exam,),
    ).fetchall()
    return [
        ReadingReport(
            companies=row["companies"],
            read_on=read_date(row["read_on"], "reading_reports", "read_on"),
            reading=row["reading"],
            estimate=row["estimate"],
            beats_fund=None if row["beats_fund"] is None else bool(row["beats_fund"]),
            report=row["report"],
        )
        for row in rows
    ]
