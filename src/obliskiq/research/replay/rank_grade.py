"""The exam graded (H18): what each model's answers hold beyond the facts it was shown.

**A week's figure.** Over the names answered and with an outcome, the ranks of the answers and
the ranks of the outcomes are both cleared, by least squares, of the batch each name was asked in
and of the ranks of every fact shown; the figure is the correlation of what is left. Answers with
nothing left added nothing: the week counts as zero.

**A model's record** on a side is the mean of its weeks with a Newey-West standard error over the
weeks kept, in order, and its interval at the registered level, adjusted for the models past the
minimum. After the cutoff the weeks of a quarter the probe says it recalls are left out.

**The reading** (:func:`read`) follows the registration's order: not evaluable or too few weeks
is "cannot tell"; remembering is "stop"; then the interval against zero and θ. A miss is never a
"stop" by itself, and a "go on" whose control cannot be read is "cannot tell". Nothing here
applies anything: the report proposes, the owner decides.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final, Literal

import numpy as np
import numpy.typing as npt

from ...config.schema import ObliskConfig
from ...errors import ReplayRefusedError
from ...grid.stock_screen import percentile_ranks
from ...quant.inference import MeanEstimate, newey_west_mean
from ...store import ranking as ranking_repo
from ...store import replay as replay_repo
from ...store.db import Store
from ...store.ranking import RankedName
from ..decide import Outcome
from ..prereg_ranking import FACTS, AnalystRankingSpec
from ..stats import critical_value
from .grade import StockCosts
from .plan import Side
from .prices import History, Sessions
from .probe import QuarterRecall, Question, quarter_of, score
from .rank_run import ModelState, model_state, outcome

type Reading = Literal["go_on", "stop", "cannot_tell"]
type Why = Literal[
    "adds", "ruled_out", "remembering", "undecided", "few_weeks", "control_unread", "not_evaluable"
]
type Floats = npt.NDArray[np.float64]

#: The fact 12-1 momentum is, among those shown.
MOMENTUM: Final = FACTS.index("mom_12_1")
#: One of this many of a week's names, those the model likes best.
FIFTH: Final = 5
#: Below this share of its own variance, what is left of a rank after clearing is rounding.
NOTHING_LEFT: Final = 1e-12


@dataclass(frozen=True, slots=True)
class Answered:
    """A name a model answered about, with its gross return over the horizon."""

    name: RankedName
    batch: int
    p: float
    growth: float


@dataclass(frozen=True, slots=True)
class Week:
    """One sheet's answers with an outcome, and what was missing."""

    sheet: date
    side: Side
    answered: tuple[Answered, ...]
    asked: int
    no_outcome: int


# ── a week's figure ──


def _ranks(values: Sequence[float]) -> Floats:
    return np.array(percentile_ranks(values), dtype=np.float64)


def cleared_correlation(
    answers: Sequence[float], outcomes: Sequence[float], cleared_of: Sequence[Sequence[float]]
) -> float:
    """The correlation of the ranks of ``answers`` and ``outcomes`` once both are cleared, by
    least squares, of ``cleared_of`` (columns that span a constant); zero when nothing is left."""
    columns = np.array(cleared_of, dtype=np.float64).T
    ranks = np.array([_ranks(answers), _ranks(outcomes)]).T
    fitted = columns @ np.linalg.lstsq(columns, ranks)[0]
    left = ranks - fitted
    spread = (ranks - ranks.mean(axis=0)) ** 2
    squares = (left**2).sum(axis=0)
    if np.any(squares <= NOTHING_LEFT * np.maximum(spread.sum(axis=0), NOTHING_LEFT)):
        return 0.0
    return float((left[:, 0] * left[:, 1]).sum() / math.sqrt(squares[0] * squares[1]))


def _batches(week: Week) -> list[list[float]]:
    held = sorted({a.batch for a in week.answered})
    return [[float(a.batch == batch) for a in week.answered] for batch in held]


def _figure(week: Week, cleared_of: Sequence[Sequence[float]]) -> float:
    return cleared_correlation(
        [a.p for a in week.answered],
        [a.growth for a in week.answered],
        [*_batches(week), *(list(_ranks(column)) for column in cleared_of)],
    )


def adds(week: Week) -> float:
    """The registered figure: cleared of the batch and of every fact shown."""
    return _figure(week, [[a.name.facts[i] for a in week.answered] for i in range(len(FACTS))])


def adds_to_two(week: Week) -> float:
    """Beside it: cleared of the batch, the screen's score and 12-1 momentum alone."""
    return _figure(
        week,
        [
            [a.name.score for a in week.answered],
            [a.name.facts[MOMENTUM] for a in week.answered],
        ],
    )


def rank_correlation(week: Week, by: Callable[[Answered], float]) -> float:
    """The plain rank correlation of a figure of each name with its outcome."""
    constant = [[1.0] * len(week.answered)]
    return cleared_correlation(
        [by(a) for a in week.answered], [a.growth for a in week.answered], constant
    )


def over_screen(week: Week) -> float:
    return rank_correlation(week, lambda a: a.p) - rank_correlation(week, lambda a: a.name.score)


def over_momentum(week: Week) -> float:
    return rank_correlation(week, lambda a: a.p) - rank_correlation(
        week, lambda a: a.name.facts[MOMENTUM]
    )


def best_fifth(week: Week) -> list[Answered]:
    """The fifth of a week's names the model likes best; an earlier place wins a tie."""
    ordered = sorted(week.answered, key=lambda a: (-a.p, a.name.place))
    return ordered[: len(ordered) // FIFTH]


# ── a model's record ──


@dataclass(frozen=True, slots=True)
class Leak:
    """Before the cutoff minus after it, with the interval of the difference."""

    difference: float
    interval: tuple[float, float]


@dataclass(frozen=True, slots=True)
class Fifth:
    """The mean excess of the best fifth over the names asked, a pick, after a round trip on a
    trade of ``trade_value``; the picks the cost model cannot price are counted out."""

    trade_value: Decimal
    mean: float | None
    priced: int
    unpriced: int


@dataclass(frozen=True, slots=True)
class Beside:
    """What is reported beside the verdict and never decides."""

    two: MeanEstimate
    screen: MeanEstimate
    momentum: MeanEstimate
    without_best: MeanEstimate
    untrimmed: MeanEstimate
    halves: tuple[MeanEstimate, MeanEstimate]
    fifth_gross: float | None
    fifths: tuple[Fifth, ...]


@dataclass(frozen=True, slots=True)
class ModelResult:
    """One model's exam."""

    name: str
    model_id: str
    state: ModelState
    after: MeanEstimate
    before: MeanEstimate
    leak: Leak | None
    remembering: bool
    reading: Reading
    why: Why
    outcome: Outcome
    trimmed: tuple[str, ...]
    probe: tuple[QuarterRecall, ...]
    #: The first and the last day it was asked: an exam on a free plan takes many.
    asked_on: tuple[date, date]
    #: Names asked about without a valid answer, names answered without an outcome, and weeks
    #: with too few graded names, under the model's setting.
    unanswered: int
    no_outcome: int
    small_weeks: int
    beside: Beside


@dataclass(frozen=True, slots=True)
class RankBook:
    """Every model's result, and what the exam cost."""

    models: tuple[ModelResult, ...]
    tests: int
    spent: float
    #: The share of each side's companies with no ticker or price today, where it is known.
    missing: Mapping[Side, float | None]


def read(
    *,
    evaluable: bool,
    after: MeanEstimate,
    before: MeanEstimate,
    remembering: bool,
    theta: float,
) -> tuple[Reading, Why]:
    """The registration's reading, in its order."""
    if not evaluable:
        return "cannot_tell", "not_evaluable"
    if after.ci is None:
        return "cannot_tell", "few_weeks"
    if remembering:
        return "stop", "remembering"
    low, high = after.ci
    if high < theta:
        return "stop", "ruled_out"
    if low <= 0:
        return "cannot_tell", "undecided"
    if before.ci is None:
        return "cannot_tell", "control_unread"
    return "go_on", "adds"


def outcome_of(found: MeanEstimate, theta: float) -> Outcome:
    """D62's outcome, stated beside the reading."""
    if found.ci is None:
        return Outcome.NOT_EVALUABLE
    if found.ci[0] >= theta:
        return Outcome.SUFFICIENT
    return Outcome.INSUFFICIENT if found.ci[1] < theta else Outcome.INCONCLUSIVE


def leak_of(before: MeanEstimate, after: MeanEstimate, *, z: float) -> Leak | None:
    """Before minus after, the two sides taken as independent; ``None`` when one is not read."""
    if before.mean is None or before.se is None or after.mean is None or after.se is None:
        return None
    difference = before.mean - after.mean
    spread = z * math.hypot(before.se, after.se)
    return Leak(difference, (difference - spread, difference + spread))


def is_remembering(before: MeanEstimate, after: MeanEstimate, leak: Leak | None) -> bool:
    """It adds before the cutoff, not after it, and the drop itself is above zero."""
    if before.ci is None or after.ci is None or leak is None:
        return False
    return before.ci[0] > 0 and after.ci[0] <= 0 and leak.interval[0] > 0


# ── grading ──


def model_weeks(
    store: Store,
    spec: AnalystRankingSpec,
    state: ModelState,
    model_id: str,
    *,
    histories: Mapping[str, History],
    sessions: Sessions,
) -> list[Week]:
    """Every sheet a model answered about under its setting, in date order."""
    answers: dict[date, dict[int, tuple[int, float]]] = {}
    asked: dict[date, dict[int, int]] = {}
    for call in ranking_repo.calls(store, spec.id):
        if call.model_id != model_id or call.setting != state.setting:
            continue
        asked.setdefault(call.sheet_date, {})[call.batch] = call.asked
        for cik, p in call.answers.items():
            answers.setdefault(call.sheet_date, {})[cik] = (call.batch, p)
    after = set(spec.dates.after.days)
    weeks = []
    for sheet in sorted(asked):
        horizon = sessions.horizon(sheet, spec.outcome.horizon_sessions)
        held = answers.get(sheet, {})
        found = []
        for name in ranking_repo.names_of(store, spec.id, sheet, first=spec.question.names_a_sheet):
            if name.cik not in held:
                continue
            growth = outcome(
                histories.get(name.ticker), horizon, max_age_days=spec.outcome.max_mark_age_days
            )
            if growth is not None:
                batch, p = held[name.cik]
                found.append(Answered(name, batch, p, growth))
        weeks.append(
            Week(
                sheet=sheet,
                side="after" if sheet in after else "before",
                answered=tuple(found),
                asked=sum(asked[sheet].values()),
                no_outcome=len(held) - len(found),
            )
        )
    return weeks


class RankGrader:
    """Grades every model's exam on the replay's store, once it is whole."""

    def __init__(
        self,
        store: Store,
        settings: ObliskConfig,
        spec: AnalystRankingSpec,
        *,
        histories: Mapping[str, History],
        sessions: Sessions,
    ) -> None:
        self._store = store
        self._settings = settings
        self._spec = spec
        self._histories = histories
        self._sessions = sessions
        calls = ranking_repo.calls(store, spec.id)
        self._states = {
            model.name: model_state(spec, settings, model.name, calls) for model in spec.models
        }

    def unfinished(self, questions: Sequence[Question]) -> str | None:
        """What no model has been asked even once, or ``None``: no outcome is shown before."""
        probes = ranking_repo.probes(self._store, self._spec.id)
        owed = []
        for name, state in self._states.items():
            model_id = self._settings.llm.models[name].model_id
            done = {(p.quarter, p.seq) for p in probes if p.model_id == model_id}
            left = sum(1 for q in questions if (q.quarter, q.seq) not in done)
            if left or state.pending:
                owed.append(f"{name}: {left} memory questions and {len(state.pending)} batches")
        return "; ".join(owed) or None

    def grade(self, questions: Sequence[Question]) -> RankBook:
        unfinished = self.unfinished(questions)
        if unfinished is not None:
            raise ReplayRefusedError(
                f"the exam is not finished ({unfinished} left): no result is shown before the "
                "last question is asked (obliskiq research replay rank)"
            )
        weeks = {name: self._weeks(name) for name in self._states}
        recalls = {name: self._recalls(name) for name in self._states}
        kept = {
            name: [
                w
                for w in weeks[name]
                if w.side == "after"
                and self._whole(w)
                and quarter_of(w.sheet) not in self._trimmed(recalls[name])
            ]
            for name in self._states
        }
        minimum = self._spec.statistic.min_weeks
        tests = max(
            1,
            sum(
                1
                for name, state in self._states.items()
                if state.evaluable and len(kept[name]) >= minimum
            ),
        )
        return RankBook(
            models=tuple(
                self._result(name, weeks[name], kept[name], recalls[name], tests)
                for name in self._states
            ),
            tests=tests,
            spent=replay_repo.replay_spend(self._store),
            missing=self._missing(),
        )

    def _weeks(self, name: str) -> list[Week]:
        """A model's weeks, however few their graded names; none when it is not evaluable."""
        state = self._states[name]
        if not state.evaluable:
            return []
        return model_weeks(
            self._store,
            self._spec,
            state,
            self._settings.llm.models[name].model_id,
            histories=self._histories,
            sessions=self._sessions,
        )

    def _whole(self, week: Week) -> bool:
        return len(week.answered) >= self._spec.outcome.min_graded_a_sheet

    def _recalls(self, name: str) -> tuple[QuarterRecall, ...]:
        model_id = self._settings.llm.models[name].model_id
        answers = ranking_repo.probes(self._store, self._spec.id)
        return tuple(score([a for a in answers if a.model_id == model_id]))

    def _asked_on(self, name: str) -> tuple[date, date]:
        model_id = self._settings.llm.models[name].model_id
        exam = self._spec.id
        calls, probes = (
            ranking_repo.calls(self._store, exam),
            ranking_repo.probes(self._store, exam),
        )
        days = [c.produced_at.date() for c in calls if c.model_id == model_id]
        days += [p.produced_at.date() for p in probes if p.model_id == model_id]
        return min(days), max(days)

    def _trimmed(self, recalls: Sequence[QuarterRecall]) -> tuple[str, ...]:
        """The quarters after the cutoff a model recalls, at the registered level (H15's too)."""
        first = quarter_of(self._spec.dates.after.first)
        alpha = float(self._spec.statistic.alpha)
        return tuple(r.quarter for r in recalls if r.quarter >= first and r.recalled(alpha))

    def _missing(self) -> dict[Side, float | None]:
        held = replay_repo.cohorts(self._store)
        found: dict[Side, float | None] = {}
        sides: tuple[tuple[Side, tuple[date, ...]], ...] = (
            ("before", self._spec.dates.before.days),
            ("after", self._spec.dates.after.days),
        )
        for side, days in sides:
            cohorts = [held[day] for day in days if day in held]
            universe = sum(c.universe for c in cohorts)
            found[side] = 1 - sum(c.evaluable for c in cohorts) / universe if universe else None
        return found

    def _mean(
        self, weeks: Sequence[Week], figure: Callable[[Week], float], *, tests: int
    ) -> MeanEstimate:
        statistic = self._spec.statistic
        lags = statistic.newey_west_lags
        side = weeks[0].side if weeks else "after"
        return newey_west_mean(
            [figure(week) for week in weeks],
            lags.after if side == "after" else lags.before,
            alpha=2 * float(statistic.alpha) / tests,
            min_points=statistic.min_weeks,
        )

    def _result(
        self,
        name: str,
        every: Sequence[Week],
        kept: Sequence[Week],
        recalls: tuple[QuarterRecall, ...],
        tests: int,
    ) -> ModelResult:
        state = self._states[name]
        weeks = [week for week in every if self._whole(week)]
        theta = float(self._spec.statistic.theta)
        after = self._mean(kept, adds, tests=tests)
        before = self._mean([w for w in weeks if w.side == "before"], adds, tests=tests)
        leak = leak_of(before, after, z=critical_value(float(self._spec.statistic.alpha), tests))
        remembering = is_remembering(before, after, leak)
        reading, why = read(
            evaluable=state.evaluable,
            after=after,
            before=before,
            remembering=remembering,
            theta=theta,
        )
        return ModelResult(
            name=name,
            model_id=self._settings.llm.models[name].model_id,
            state=state,
            after=after,
            before=before,
            leak=leak,
            remembering=remembering,
            reading=reading,
            why=why,
            outcome=outcome_of(after, theta),
            trimmed=self._trimmed(recalls),
            probe=recalls,
            asked_on=self._asked_on(name),
            unanswered=sum(w.asked - len(w.answered) - w.no_outcome for w in every),
            no_outcome=sum(w.no_outcome for w in every),
            small_weeks=len(every) - len(weeks),
            beside=self._beside(weeks, kept, tests),
        )

    def _beside(self, weeks: Sequence[Week], kept: Sequence[Week], tests: int) -> Beside:
        best = max(kept, key=adds, default=None)
        days = self._spec.dates.after.days
        middle = days[len(days) // 2]
        halves = (
            self._mean([w for w in kept if w.sheet < middle], adds, tests=tests),
            self._mean([w for w in kept if w.sheet >= middle], adds, tests=tests),
        )
        gross, fifths = self._fifths(kept)
        return Beside(
            two=self._mean(kept, adds_to_two, tests=tests),
            screen=self._mean(kept, over_screen, tests=tests),
            momentum=self._mean(kept, over_momentum, tests=tests),
            without_best=self._mean([w for w in kept if w is not best], adds, tests=tests),
            untrimmed=self._mean([w for w in weeks if w.side == "after"], adds, tests=tests),
            halves=halves,
            fifth_gross=gross,
            fifths=fifths,
        )

    def _fifths(self, kept: Sequence[Week]) -> tuple[float | None, tuple[Fifth, ...]]:
        """The best fifth's mean log excess a pick over the names asked, before costs and at each
        size after them."""
        costs = StockCosts(
            self._store,
            self._settings,
            self._histories,
            max_age_days=self._spec.outcome.max_mark_age_days,
        )
        picks: list[tuple[str, date, date, float]] = []
        for week in kept:
            horizon = self._sessions.horizon(week.sheet, self._spec.outcome.horizon_sessions)
            assert horizon is not None  # a week with outcomes has one
            mean = sum(math.log(a.growth) for a in week.answered) / len(week.answered)
            picks += [
                (a.name.ticker, *horizon, math.log(a.growth) - mean) for a in best_fifth(week)
            ]
        found = []
        for value in self._spec.outcome.beside_trade_values_eur:
            net = []
            for ticker, start, end, excess in picks:
                cost = costs.round_trip(ticker, start, end, trade_value=value)
                if not isinstance(cost, str):
                    net.append(excess - cost)
            found.append(
                Fifth(value, sum(net) / len(net) if net else None, len(net), len(picks) - len(net))
            )
        gross = sum(excess for *_, excess in picks) / len(picks) if picks else None
        return gross, tuple(found)
