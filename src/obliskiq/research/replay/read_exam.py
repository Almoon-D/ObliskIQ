"""The exam on companies' filings graded (H20): what the model reads in them beyond simple facts.

**The measure** (:class:`Statistic`) is that of ``research/explore/special_situations/power.py``
(``Exam``), whose hash the registration fixes; a test holds the two to the same figures. In each
calendar month of filing, answers and outcomes become ranks. Both are cleared, by least squares over
all the events, of the month, the kind of event, the industry (two digits of its code, ten events or
more) and the in-month rank of every fact shown, with a mark where one is missing. The estimate is
the correlation of what is left. Its error adds each month's part with Newey-West lags, never less
than without them, times M / (M - 1), and its interval is Student's with M - 1 degrees of freedom.

**The reading** (:func:`read`) follows the registration's order. "Go on" needs an interval above
zero that reaches θ and, on the events filed since the model's weights were public, half of θ. It
does not say that the model beats an index fund: the second yardstick does, the fifth of the events
it likes best, in euros and after a round trip, less the fund over the same sessions. That fifth is
drawn from the whole window at once; :class:`KnownThen` makes the comparison again on the filings
picked with what was known on their day (:mod:`.read_forward`), and real money needs both.

**Each reading is made once** (:func:`make_reading`), after its day, once every one of its events
has been asked and every outcome is over. The first one says nothing by size. Nothing here applies
anything: the report proposes and the owner decides.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import bisect
import math
from collections import defaultdict
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Final, Literal

import numpy as np

from ...config.schema import ObliskConfig
from ...errors import ReplayRefusedError
from ...quant.inference import student_t_quantile
from ...store import ranking as ranking_repo
from ...store import reading as reading_repo
from ...store.db import Store
from ...store.reading import Part, ReadingCall, ReadingEvent, Setting
from ..decide import Outcome
from ..prereg_forward_fund import ForwardFundSpec
from ..prereg_reading import AnalystReadingSpec, EventKind, Group
from .grade import StockCosts
from .prices import History
from .probe import QuarterRecall, quarter_of, score
from .read_forward import Answered, picked
from .read_measure import FIFTH, SINGULAR, Mask, basis_of, cleared
from .read_panel import MONTHS_A_YEAR, HorizonPath, Priced, Prices, Share
from .read_run import ExamState, due_group, exam_state, unfinished
from .read_sheet import chosen
from .read_sources import FX_SYMBOL, Files, outcomes

type Reading = Literal["go_on", "stop", "cannot_tell"]
type Why = Literal[
    "adds",
    "ruled_out",
    "remembering",
    "undecided",
    "few_months",
    "few_graded",
    "all_alike",
    "not_evaluable",
]

#: A kind of event with fewer is given as a count alone.
FEW: Final = 30
#: The registration's prose: what a pick needs on this scale for 50 % a year, by group, and the
#: sizes of an idea its costs are worked out for beside the reading.
BAR: Final[Mapping[Group, float]] = {"all": 0.193, "small": 0.167}
TRADE_VALUES: Final = (Decimal(345), Decimal(10000))
#: The most a close or a rate may be away from its day in the cost model, as H19's.
MAX_AGE_DAYS: Final = 7


# ── the measure ──


@dataclass(frozen=True, slots=True)
class Graded:
    """An event with the model's answer and an outcome over one horizon."""

    event: ReadingEvent
    p: float
    entry: date
    path: HorizonPath


@dataclass(frozen=True, slots=True)
class Figure:
    """The correlation of what is left, with its interval, over ``n`` events of ``months``."""

    estimate: float
    low: float
    high: float
    n: int
    months: int


class Statistic:
    """The registered measure over the graded events of one reading."""

    def __init__(self, rows: Sequence[Graded], spec: AnalystReadingSpec) -> None:
        self.rows = rows
        self._spec = spec
        self._n = len(rows)
        filed = [row.event.filed for row in rows]
        month = np.array([day.year * MONTHS_A_YEAR + day.month for day in filed])
        self._months: list[Mask] = [month == m for m in np.unique(month)]
        basis = basis_of([row.event for row in rows], self._months)
        self._outcome = cleared(np.array([row.path.own for row in rows]), self._months, basis)
        self._answer = cleared(np.array([row.p for row in rows]), self._months, basis)

    def figure(self) -> Figure | None:
        """The estimate and its interval; ``None`` with one month, or when nothing is left."""
        many = len(self._months)
        scale = self._scale(np.ones(self._n, bool))
        if many < 2 or scale is None:
            return None
        statistic = self._spec.statistic
        product = self._answer * self._outcome / scale
        parts = np.array([product[mask].sum() for mask in self._months])
        estimate = float(parts.sum())
        apart = parts - estimate * np.array([mask.mean() for mask in self._months])
        own = float((apart**2).sum())
        total = own
        for lag in range(1, min(statistic.newey_west_lags, many - 1) + 1):
            weight = 1 - lag / (statistic.newey_west_lags + 1)
            total += 2 * weight * float((apart[lag:] * apart[:-lag]).sum())
        error = math.sqrt(max(total, own) * many / (many - 1))
        level = 1 - float(statistic.alpha) / statistic.readings_counted
        reach = student_t_quantile(level, many - 1) * error
        return Figure(estimate, estimate - reach, estimate + reach, self._n, many)

    def _scale(self, mask: Mask) -> float | None:
        squares = float((self._answer[mask] ** 2).sum() * (self._outcome[mask] ** 2).sum())
        return math.sqrt(squares) if squares > SINGULAR**2 else None

    def among(self, belongs: Callable[[ReadingEvent], bool]) -> float | None:
        """The correlation of what is left on some of the events; ``None`` without any."""
        mask = np.array([belongs(row.event) for row in self.rows], bool)
        scale = self._scale(mask)
        if scale is None:
            return None
        return float((self._answer[mask] * self._outcome[mask]).sum()) / scale

    def liked_best(self) -> list[int]:
        """The places of the fifth of the events the answers like best, once cleared."""
        return [int(n) for n in np.argsort(-self._answer, kind="stable")[: self._n // FIFTH]]


# ── the reading ──


def read(
    *,
    evaluable: bool,
    enough_graded: bool,
    enough_months: bool,
    figure: Figure | None,
    since_release: float | None,
    theta: float,
) -> tuple[Reading, Why]:
    """The registration's reading, in its order."""
    if not evaluable:
        return "cannot_tell", "not_evaluable"
    if not enough_graded:
        return "cannot_tell", "few_graded"
    if not enough_months:
        return "cannot_tell", "few_months"
    if figure is None:
        return "cannot_tell", "all_alike"
    if figure.high < theta:
        return "stop", "ruled_out"
    if figure.low <= 0:
        return "cannot_tell", "undecided"
    if since_release is None or since_release < theta / 2:
        return "cannot_tell", "remembering"
    return "go_on", "adds"


def outcome_of(figure: Figure | None, theta: float) -> Outcome:
    """D62's outcome, stated beside the reading."""
    if figure is None:
        return Outcome.NOT_EVALUABLE
    if figure.low >= theta:
        return Outcome.SUFFICIENT
    return Outcome.INSUFFICIENT if figure.high < theta else Outcome.INCONCLUSIVE


# ── the yardstick of the fund ──


class Closes:
    """The closes of the fund, or of the euro in dollars, as they were read."""

    def __init__(self, text: str) -> None:
        rows = [line.split(",") for line in text.split()]
        self._days = [date.fromisoformat(day) for day, _ in rows]
        self._closes = [float(close) for _, close in rows]

    def at(self, day: date) -> float:
        """The newest close by ``day``."""
        place = bisect.bisect_right(self._days, day) - 1
        if place < 0:
            raise ReplayRefusedError(f"no close of the fund or of the euro by {day.isoformat()}")
        return self._closes[place]

    @property
    def last(self) -> date:
        return self._days[-1]


def less_fund(row: Graded, fund: Closes, euro: Closes) -> float:
    """An event's return in euros less the fund's over the same sessions."""
    start, end = row.entry, row.path.end
    held = math.exp(row.path.growth) * euro.at(start) / euro.at(end)
    return held - fund.at(end) / fund.at(start)


@dataclass(frozen=True, slots=True)
class FundYardstick:
    """The fifth it likes best against the fund, a pick, over the horizon."""

    #: The average event less the fund, before costs.
    every_event: float
    #: The fifth less the fund, before costs and after the registered round trip.
    gross: float
    net: float
    picks: int
    #: The same after the cost model's round trip, by the size of the idea; the picks it can price.
    by_size: tuple[tuple[Decimal, float | None, int], ...]

    @property
    def beats(self) -> bool:
        return self.net > 0


@dataclass(frozen=True, slots=True)
class KnownThen:
    """The filings picked with what was known on their day against the fund (DECISIONS D242)."""

    #: The picks that count, those of them with an outcome, and those in the exam's own fifth.
    picks: int
    graded: int
    shared: int
    #: A pick less the fund, before costs and after the registered round trip.
    gross: float
    net: float
    #: After it too: each month given the same money, and the picks filed since the weights were
    #: public, with their number.
    by_month: float
    since_release: tuple[float | None, int]
    by_size: tuple[tuple[Decimal, float | None, int], ...]
    #: Whether enough of the picks have an outcome.
    enough: bool

    @property
    def beats(self) -> bool:
        return self.enough and self.net > 0


def mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def history_of(share: Share, sessions: Sequence[date]) -> History:
    """A share's sessions as the cost model reads them."""
    known = [int(n) for n in np.flatnonzero(np.isfinite(share.close))]
    return History(
        tuple(sessions[n] for n in known),
        tuple(float(share.close[n]) for n in known),
        tuple(float(share.growth[n]) for n in known),
    )


# ── a group graded ──


@dataclass(frozen=True, slots=True)
class KindFigure:
    kind: EventKind
    events: int
    estimate: float | None


@dataclass(frozen=True, slots=True)
class GroupResult:
    """One reading of one group, with everything reported beside it."""

    group: Group
    model_id: str
    state: ExamState
    reading: Reading
    why: Why
    outcome: Outcome
    figure: Figure | None = None
    #: The events of the reading, those answered, those graded too, and those left after trimming.
    asked: int = 0
    answered: int = 0
    graded: int = 0
    kept: int = 0
    #: Events the rules found without a price, and the share of the graded no longer at Yahoo.
    unpriced: int = 0
    gone_share: float = 0.0
    before_release: float | None = None
    since_release: float | None = None
    recalls: tuple[QuarterRecall, ...] = ()
    trimmed: tuple[str, ...] = ()
    untrimmed: Figure | None = None
    kinds: tuple[KindFigure, ...] = ()
    beside: Mapping[int, Figure | None] = field(default_factory=dict)
    fund: FundYardstick | None = None
    #: The same on the filings picked on their day; ``None``: none of them has an outcome.
    known_then: KnownThen | None = None
    asked_on: tuple[date, date] | None = None


def of_kind(kind: EventKind) -> Callable[[ReadingEvent], bool]:
    return lambda event: event.kind == kind


class Grader:
    """Grades one group's answers on the closes held."""

    def __init__(
        self,
        store: Store,
        settings: ObliskConfig,
        spec: AnalystReadingSpec,
        forward: ForwardFundSpec,
        *,
        files: Files,
        priced: Mapping[int, Priced],
        prices: Prices,
    ) -> None:
        self._store = store
        self._settings = settings
        self._spec = spec
        self._forward = forward
        self._priced = priced
        self._prices = prices
        fund = spec.yardsticks.fund
        self._fund = Closes(files.closes(fund.symbol).read_text(encoding="utf-8"))
        euro = files.closes(FX_SYMBOL.format(currency=fund.currency))
        self._euro = Closes(euro.read_text(encoding="utf-8"))

    def _rows(
        self, events: Sequence[ReadingEvent], answers: Mapping[int, float], horizon: int
    ) -> list[Graded]:
        found = []
        for event in events:
            priced, p = self._priced[event.event_id], answers.get(event.event_id)
            path = priced.paths.get(horizon)
            if p is not None and path is not None and priced.entry is not None:
                found.append(Graded(event, p, priced.entry, path))
        return found

    def _figure(self, rows: Sequence[Graded]) -> Figure | None:
        return Statistic(rows, self._spec).figure() if rows else None

    def grade(
        self,
        group: Group,
        state: ExamState,
        events: Sequence[ReadingEvent],
        recalls: Sequence[QuarterRecall],
        *,
        model_id: str,
        unpriced: int,
        asked_on: tuple[date, date] | None,
    ) -> GroupResult:
        spec, horizon = self._spec, self._spec.outcome.horizon_sessions
        probe, theta = spec.probe, float(spec.statistic.theta[group])
        trimmed = tuple(
            r.quarter
            for r in recalls
            if r.quarter in probe.quarters and r.recalled(float(probe.alpha_a_quarter))
        )
        every = self._rows(events, state.answers, horizon)
        kept = [row for row in every if quarter_of(row.event.filed) not in trimmed]
        statistic = Statistic(kept, spec) if kept else None
        figure = None if statistic is None else statistic.figure()
        release = spec.model.weights_public_from
        since = None if statistic is None else statistic.among(lambda e: e.filed >= release)
        months = len({(row.event.filed.year, row.event.filed.month) for row in kept})
        reading, why = read(
            evaluable=state.evaluable,
            enough_graded=len(every) >= float(spec.outcome.min_graded) * len(events),
            enough_months=months >= spec.statistic.min_months,
            figure=figure,
            since_release=since,
            theta=theta,
        )
        beside = {}
        for other in spec.outcome.beside_sessions:
            rows = self._rows(events, state.answers, other)
            beside[other] = self._figure(
                [row for row in rows if quarter_of(row.event.filed) not in trimmed]
            )
        kinds = []
        for kind in spec.events.kinds:
            count = sum(1 for row in kept if row.event.kind == kind)
            estimate = (
                statistic.among(of_kind(kind)) if statistic is not None and count >= FEW else None
            )
            kinds.append(KindFigure(kind, count, estimate))
        gone = sum(1 for row in every if self._priced[row.event.event_id].source == "gone")
        return GroupResult(
            group=group,
            model_id=model_id,
            state=state,
            reading=reading,
            why=why,
            outcome=outcome_of(figure, theta),
            figure=figure,
            asked=len(events),
            answered=sum(1 for event in events if event.event_id in state.answers),
            graded=len(every),
            kept=len(kept),
            unpriced=unpriced,
            gone_share=gone / len(every) if every else 0.0,
            before_release=(
                None if statistic is None else statistic.among(lambda e: e.filed < release)
            ),
            since_release=since,
            recalls=tuple(recalls),
            trimmed=trimmed,
            untrimmed=self._figure(every) if trimmed else figure,
            kinds=tuple(kinds),
            beside=beside,
            fund=self._against_fund(statistic) if statistic is not None else None,
            known_then=self._known_then(
                [
                    Answered(event, state.answers[event.event_id], self._entry(event))
                    for event in events
                    if event.event_id in state.answers
                ],
                {row.event.event_id: row for row in every},
                trimmed=trimmed,
                fifth=set()
                if statistic is None
                else {kept[n].event.event_id for n in statistic.liked_best()},
            ),
            asked_on=asked_on,
        )

    def _entry(self, event: ReadingEvent) -> date | None:
        return self._priced[event.event_id].entry

    def _against_fund(self, statistic: Statistic) -> FundYardstick | None:
        rows, best = statistic.rows, statistic.liked_best()
        if not best:
            return None
        gaps = [less_fund(row, self._fund, self._euro) for row in rows]
        gross = sum(gaps[n] for n in best) / len(best)
        return FundYardstick(
            every_event=sum(gaps) / len(gaps),
            gross=gross,
            net=gross - self._round_trip,
            picks=len(best),
            by_size=self._by_size([(rows[n], gaps[n]) for n in best]),
        )

    def _known_then(
        self,
        answered: Sequence[Answered],
        graded: Mapping[int, Graded],
        *,
        trimmed: Sequence[str],
        fifth: Collection[int],
    ) -> KnownThen | None:
        """The registered comparison on the filings picked on their day; its choice sees neither
        an outcome nor a quarter's trimming."""
        picks = [
            answered[n].event
            for n in picked(answered, self._forward.rule)
            if quarter_of(answered[n].event.filed) not in trimmed
        ]
        rows = [graded[event.event_id] for event in picks if event.event_id in graded]
        if not rows:
            return None
        gaps = [less_fund(row, self._fund, self._euro) for row in rows]
        gross = sum(gaps) / len(gaps)
        months: dict[tuple[int, int], list[float]] = defaultdict(list)
        for row, gap in zip(rows, gaps, strict=True):
            months[row.event.filed.year, row.event.filed.month].append(gap - self._round_trip)
        release = self._spec.model.weights_public_from
        since = [
            gap - self._round_trip
            for row, gap in zip(rows, gaps, strict=True)
            if row.event.filed >= release
        ]
        return KnownThen(
            picks=len(picks),
            graded=len(rows),
            shared=sum(1 for event in picks if event.event_id in fifth),
            gross=gross,
            net=gross - self._round_trip,
            by_month=sum(sum(month) / len(month) for month in months.values()) / len(months),
            since_release=(mean(since), len(since)),
            by_size=self._by_size(list(zip(rows, gaps, strict=True))),
            enough=len(rows) >= float(self._forward.outcome.min_picks_graded) * len(picks),
        )

    @property
    def _round_trip(self) -> float:
        return float(self._spec.yardsticks.fund.round_trip_cost)

    def _by_size(
        self, held: Sequence[tuple[Graded, float]]
    ) -> tuple[tuple[Decimal, float | None, int], ...]:
        """The mean of the gaps after the cost model's round trip, by the size of the idea, and the
        picks it can price."""
        priced = [(share, row, gap) for row, gap in held if (share := self._share(row)) is not None]
        costs = StockCosts(
            self._store,
            self._settings,
            {share.symbol: history_of(share, self._prices.sessions) for share, _, _ in priced},
            max_age_days=MAX_AGE_DAYS,
        )
        by_size = []
        for value in TRADE_VALUES:
            net = []
            for share, row, gap in priced:
                cost = costs.round_trip(share.symbol, row.entry, row.path.end, trade_value=value)
                if not isinstance(cost, str):
                    net.append(gap - cost)
            by_size.append((value, mean(net), len(net)))
        return tuple(by_size)

    def _share(self, row: Graded) -> Share | None:
        """The share the event was priced on, if Yahoo still serves it."""
        if self._priced[row.event.event_id].source != "listed":
            return None
        return self._prices.listed(row.event.cik)


# ── a reading made ──


@dataclass(frozen=True, slots=True)
class Made:
    """A reading and, beside the second one, companies of all sizes graded again."""

    result: GroupResult
    again: GroupResult | None = None


def parts_of(group: Group) -> tuple[Part, ...]:
    return ("first",) if group == "all" else ("first", "second")


def refuse_early(
    store: Store, spec: AnalystReadingSpec, model_id: str, group: Group, *, today: date
) -> None:
    """No outcome is read before the reading's day and before its last event has been asked."""
    left = unfinished(store, spec, model_id, group)
    if left is not None:
        raise ReplayRefusedError(
            f"the {spec.group(group).reading} reading is not made yet ({left}): no result is shown "
            "before every one of its events has been asked (obliskiq research replay read)"
        )
    day = spec.group(group).read_from
    if today < day:
        raise ReplayRefusedError(
            f"the {spec.group(group).reading} reading is made from {day.isoformat()}, its last "
            "outcomes over: nothing is shown before"
        )


def _over(prices: Prices, spec: AnalystReadingSpec, group: Group) -> None:
    """Refuse a reading whose last outcomes are not over on the closes held."""
    last = spec.group(group).last_filed
    end = bisect.bisect_right(prices.sessions, last) + spec.outcome.horizon_sessions
    if end >= prices.n:
        raise ReplayRefusedError(
            f"the closes held end on {prices.sessions[-1].isoformat()}, before the outcomes of the "
            f"filings of {last.isoformat()} are over: load again"
        )


def _asked_on(
    calls: Sequence[ReadingCall], events: Sequence[ReadingEvent], setting: Setting
) -> tuple[date, date] | None:
    mine = {event.event_id for event in events}
    days = [c.produced_at.date() for c in calls if c.event_id in mine and c.setting == setting]
    return (min(days), max(days)) if days else None


def make_reading(
    store: Store,
    settings: ObliskConfig,
    spec: AnalystReadingSpec,
    forward: ForwardFundSpec,
    *,
    files: Files,
    today: date,
) -> Made:
    """The reading due, graded; refused before its time."""
    group = due_group(store, spec)
    if group is None:
        raise ReplayRefusedError("both readings are made: each is made once")
    model_id = settings.llm.models[spec.model.name].model_id
    refuse_early(store, spec, model_id, group, today=today)
    state = exam_state(store, spec, model_id, group)
    if not state.evaluable:  # nothing was asked of its events: no outcome to read
        none = GroupResult(
            group, model_id, state, "cannot_tell", "not_evaluable", Outcome.NOT_EVALUABLE
        )
        return Made(none)
    groups: tuple[Group, ...] = ("all",) if group == "all" else ("small", "all")
    held = {one: reading_repo.events(store, spec.id, *parts_of(one)) for one in groups}
    asked = {one: chosen(held[one], spec, one) for one in groups}
    priced, prices = outcomes(
        store,
        files,
        spec,
        list({e.event_id: e for one in groups for e in asked[one]}.values()),
    )
    _over(prices, spec, group)
    grader = Grader(store, settings, spec, forward, files=files, priced=priced, prices=prices)
    calls = [c for c in reading_repo.calls(store, spec.id) if c.model_id == model_id]
    answers = [a for a in ranking_repo.probes(store, spec.id) if a.model_id == model_id]
    recalls = score(answers)

    def graded(one: Group) -> GroupResult:
        found = exam_state(store, spec, model_id, one)
        return grader.grade(
            one,
            found,
            asked[one],
            recalls,
            model_id=model_id,
            unpriced=sum(1 for event in held[one] if event.price is None),
            asked_on=_asked_on(calls, asked[one], found.setting),
        )

    return Made(graded(group), graded("all") if group == "small" else None)
