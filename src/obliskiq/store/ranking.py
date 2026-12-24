"""What the analyst's models add to the facts they are shown, in the replay's own store
(027_analyst_ranking; H18): each sheet date's names in the draw's order, each batch asked, and the
memory probe's answers. No other registration's grading reads these tables, and what they cost
counts in the replay's spend (``store/replay.py``).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal

from ..domain.analyst import REPLAY
from ..domain.sources import ExtractionStatus
from .db import Store
from .mappers import date_text, read_date, read_stamp, stamp_text
from .replay import PROBE_COLUMNS, ProbeAnswer, probe_of, probe_values

type Setting = Literal["first", "fallback"]


@dataclass(frozen=True, slots=True)
class RankedName:
    """A company the exam may ask about on a sheet date: its place in the draw, the facts shown
    of it (in the registration's order, not rounded) and the screen's score, which is not."""

    sheet_date: date
    place: int
    cik: int
    ticker: str
    name: str
    industry: str
    score: float
    facts: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class RankingCall:
    """One batch asked of a model, and the probability it gave each company (empty: invalid)."""

    provider: str
    model_id: str
    setting: Setting
    sheet_date: date
    batch: int
    turn: int
    status: ExtractionStatus
    asked: int
    output: str
    error: str | None
    prompt_sha256: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    produced_at: datetime
    answers: Mapping[int, float] = field(default_factory=dict)

    @property
    def valid(self) -> bool:
        return self.status is ExtractionStatus.OK


# ── the names ──


def record_names(store: Store, exam: str, names: Sequence[RankedName]) -> None:
    """A sheet date's names, together or none."""
    with store.transaction():
        store.executemany(
            "INSERT INTO ranking_names (exam, sheet_date, place, cik, ticker, name, industry, "
            "score, facts) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    exam,
                    date_text(n.sheet_date),
                    n.place,
                    n.cik,
                    n.ticker,
                    n.name,
                    n.industry,
                    n.score,
                    json.dumps(n.facts),
                )
                for n in names
            ],
        )


def named_sheets(store: Store, exam: str) -> set[date]:
    """The sheet dates whose names are held."""
    rows = store.execute(
        "SELECT DISTINCT sheet_date FROM ranking_names WHERE exam = ?", (exam,)
    ).fetchall()
    return {read_date(row["sheet_date"], "ranking_names", "sheet_date") for row in rows}


def names_of(
    store: Store, exam: str, sheet_date: date, *, first: int | None = None
) -> list[RankedName]:
    """A sheet date's names in the draw's order; the first ``first`` of them."""
    rows = store.execute(
        "SELECT place, cik, ticker, name, industry, score, facts FROM ranking_names "
        "WHERE exam = ? AND sheet_date = ? AND (? IS NULL OR place <= ?) ORDER BY place",
        (exam, date_text(sheet_date), first, first),
    ).fetchall()
    return [
        RankedName(
            sheet_date=sheet_date,
            place=int(row["place"]),
            cik=int(row["cik"]),
            ticker=str(row["ticker"]),
            name=str(row["name"]),
            industry=str(row["industry"]),
            score=float(row["score"]),
            facts=tuple(float(value) for value in json.loads(row["facts"])),
        )
        for row in rows
    ]


# ── the batches ──


def record_call(store: Store, exam: str, call: RankingCall) -> None:
    with store.transaction():
        store.execute(
            "INSERT INTO ranking_calls (exam, provider, model_id, setting, sheet_date, batch, "
            "turn, status, asked, answers, output, error, prompt_sha256, input_tokens, "
            "output_tokens, cost_usd, produced_at, record) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                exam,
                call.provider,
                call.model_id,
                call.setting,
                date_text(call.sheet_date),
                call.batch,
                call.turn,
                call.status.value,
                call.asked,
                json.dumps({str(cik): p for cik, p in call.answers.items()}),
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


def calls(store: Store, exam: str) -> list[RankingCall]:
    """Every batch asked, in the order asked."""
    rows = store.execute(
        "SELECT provider, model_id, setting, sheet_date, batch, turn, status, asked, answers, "
        "output, error, prompt_sha256, input_tokens, output_tokens, cost_usd, produced_at "
        "FROM ranking_calls WHERE exam = ? ORDER BY call_id",
        (exam,),
    ).fetchall()
    return [
        RankingCall(
            provider=row["provider"],
            model_id=row["model_id"],
            setting=row["setting"],
            sheet_date=read_date(row["sheet_date"], "ranking_calls", "sheet_date"),
            batch=int(row["batch"]),
            turn=int(row["turn"]),
            status=ExtractionStatus(row["status"]),
            asked=int(row["asked"]),
            output=row["output"],
            error=row["error"],
            prompt_sha256=row["prompt_sha256"],
            input_tokens=int(row["input_tokens"]),
            output_tokens=int(row["output_tokens"]),
            cost_usd=float(row["cost_usd"]),
            produced_at=read_stamp(row["produced_at"], "ranking_calls", "produced_at"),
            answers={int(cik): float(p) for cik, p in json.loads(row["answers"]).items()},
        )
        for row in rows
    ]


# ── the probe ──


def record_probes(store: Store, exam: str, answers: Sequence[ProbeAnswer]) -> None:
    """A call's answers, together or none."""
    with store.transaction():
        store.executemany(
            f"INSERT INTO ranking_probes ({PROBE_COLUMNS}, exam, record) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(*probe_values(answer), exam, REPLAY) for answer in answers],
        )


def probes(store: Store, exam: str) -> list[ProbeAnswer]:
    """This exam's probe answers, by model, quarter and question."""
    rows = store.execute(
        f"SELECT {PROBE_COLUMNS} FROM ranking_probes WHERE exam = ? "
        "ORDER BY model_id, quarter, seq",
        (exam,),
    ).fetchall()
    return [probe_of(row, "ranking_probes") for row in rows]
