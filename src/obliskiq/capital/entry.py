"""What an idea of the analyst needs before real money buys it (MASTER_PLAN §5.5, §5.19; DECISIONS
D232).

Three conditions, each met, not met or untested (``Criterion.passed`` is ``None``); only three met
let it in, so nothing missing or unreadable ever does:

1. **a recorded pass**: the last exam that decided on the model that wrote the idea says "go on",
   its estimate reaches what pays for its trading and, in the exam on companies' filings (H20,
   DECISIONS D235), its favourites beat the world fund. "Cannot tell" decides nothing: it is no
   pass, and an earlier one stands;
2. **the weeks of paper**: ``promotion.paper_weeks`` of days, not necessarily running, on which the
   account was in paper and held an idea of that model bought there. The live account's own store
   holds no paper trade: it has those days as the paper account's store counted them
   (``store/live_store.py``, DECISIONS D245);
3. **what a trade costs at this size**: a normal idea opens in one of the configured examples with
   its round trip within ``thesis.analyst_max_round_trip_cost`` (``capital/viability.py``).

``obliskiq promotion status`` shows them for the trading segment's model at the capital the owner
named; the thesis book asks them of every model with an idea waiting, at the account's own
(``decision/rebalance_thesis.py``). The owner's ideas ask for none. The exams' readings come from
whoever assembles the reader (``scoreboard/exams.py``): the live path never reads research (D64).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

from ..config.schema import ObliskConfig
from ..domain.orders import ExecutionMode
from ..domain.research import ExamReading
from ..engines.fx.rates import BaseRates
from ..errors import ObliskError
from ..store import analyst as analyst_repo
from ..store import orders as order_repo
from ..store.db import Store
from ..store.live_store import latest_evidence
from .allocation import first_live_shares, recorded_shares
from .ideas import idea_trades
from .marks import store_marks
from .viability import Viability, analyst_settings, first_idea

#: Days in a week.
DAYS_PER_WEEK = 7
#: Reads the exams' readings; raises when they cannot be read.
type ExamSource = Callable[[], Sequence[ExamReading]]


@dataclass(frozen=True, slots=True)
class Criterion:
    """One condition: ``passed`` is ``None`` when it could not be measured."""

    name: str
    passed: bool | None
    detail: str


@dataclass(frozen=True, slots=True)
class AnalystEntry:
    """The trading segment, the model that writes its ideas and what they need before real money
    buys them."""

    segment: str
    model_id: str
    criteria: tuple[Criterion, ...]


def missing(criteria: Sequence[Criterion]) -> str | None:
    """The conditions not met, by name; ``None`` when all are."""
    failing = [
        f"{c.name} ({'untested' if c.passed is None else 'not met'})"
        for c in criteria
        if c.passed is not True
    ]
    if not criteria:
        return "its conditions, which were not read"
    return ", ".join(failing) or None


def _exam(model_id: str, readings: Sequence[ExamReading] | str) -> Criterion:
    name = "an exam its model passed"
    if isinstance(readings, str):
        return Criterion(name, None, f"the exams cannot be read: {readings}")
    mine = sorted((r for r in readings if r.model_id == model_id), key=lambda r: r.read_on)
    if not mine:
        return Criterion(name, None, f"no exam of {model_id} is recorded")
    decided = [reading for reading in mine if reading.reading != "cannot_tell"]
    last = decided[-1] if decided else mine[-1]
    estimate = "none" if last.estimate is None else f"{last.estimate:+.4f}"
    fund = {None: "", True: "; it beat the world fund", False: "; it did not beat the world fund"}
    return Criterion(
        name,
        last.passed,
        f"{last.exam} read {last.reading.replace('_', ' ')} for {model_id} on "
        f"{last.read_on.isoformat()}, estimate {estimate} ({last.theta} needed)"
        f"{fund[last.beats_fund]}",
    )


def _paper_periods(store: Store, now: datetime) -> list[tuple[date, date]]:
    """The days the account was in paper, by the mode audit; what it does not date counts for
    nothing."""
    changes = [change for change in order_repo.mode_changes(store) if change.at <= now]
    ends = [change.at for change in changes[1:]] + [now]
    return [
        (change.at.date(), end.date())
        for change, end in zip(changes, ends, strict=False)
        if change.to_mode is ExecutionMode.PAPER
    ]


def days_on_paper(
    store: Store, settings: ObliskConfig, *, now: datetime
) -> dict[str, frozenset[date]]:
    """By model, the days on which the account was in paper and held one of its ideas: counted
    from the trades in this store, or as the paper account's store counted them."""
    carried = latest_evidence(store)
    if carried is not None:
        return dict(carried.idea_days)
    models = analyst_repo.thesis_models(store)
    today = now.date()
    periods = _paper_periods(store, now)
    trades = idea_trades(store, "paper", store_marks(store, settings, as_of=today), until=today)
    days: dict[str, set[date]] = {}
    for thesis_id, bought in trades.first_buy.items():
        model = models.get(thesis_id)
        if model is None:
            continue
        closed = trades.theses[thesis_id].closed_at
        until = today if closed is None else closed.date()
        for first, last in periods:
            start, end = max(first, bought), min(last, until)
            days.setdefault(model, set()).update(
                start + timedelta(days=n) for n in range((end - start).days + 1)
            )
    return {model: frozenset(held) for model, held in days.items()}


def _paper(days: Collection[date], weeks_needed: int) -> Criterion:
    weeks = len(days) // DAYS_PER_WEEK
    return Criterion(
        f"{weeks_needed} weeks of its ideas on paper",
        weeks >= weeks_needed if days else None,
        f"{weeks} weeks ({len(days)} days with one of them held)"
        if days
        else "none of its ideas has been held on paper",
    )


def _cost(store: Store, settings: ObliskConfig, capital: Decimal | None, on: date) -> Criterion:
    judged = analyst_settings(settings)
    found = first_idea(
        judged,
        first_live_shares(settings, recorded_shares(store)),
        Viability(judged, rate_to_base=BaseRates(store, settings, as_of=on).to_base, on=on),
        named=capital,
    )
    return Criterion(
        f"a normal idea's round trip within {settings.thesis.analyst_max_round_trip_cost:.1%} at "
        "the account's size",
        found.opens,
        found.detail,
    )


def analyst_entry(
    store: Store,
    settings: ObliskConfig,
    model_ids: Collection[str],
    *,
    exams: ExamSource,
    capital: Decimal | None,
    now: datetime,
) -> dict[str, tuple[Criterion, ...]]:
    """The three conditions of each model's ideas, for a live account of ``capital`` (``None``: no
    capital is named)."""
    try:
        readings: Sequence[ExamReading] | str = exams()
    except ObliskError as exc:
        readings = str(exc)
    days = days_on_paper(store, settings, now=now)
    cost = _cost(store, settings, capital, now.date())
    return {
        model: (
            _exam(model, readings),
            _paper(days.get(model, frozenset()), settings.promotion.paper_weeks),
            cost,
        )
        for model in model_ids
    }
