"""What the analyst's models add to the facts they are shown (``kind: analyst_ranking``, H19;
DECISIONS D214, D217, D221): its pre-registration's front matter.

On past sheet dates after its training cutoff a model is asked how likely each of many shares is
to beat the median one, given a few simple facts. The front matter fixes the models and their
cutoffs, the dates, the question (its facts, names, batches, allowance and fallback), the outcome,
the statistic, the leak rule, the memory probe, power and what a result may never touch. Every
field is checked here against the others, so a file that contradicts itself is refused before
anything reads it. ``research/replay/rank_*.py`` runs and grades it. The locked files of H17 and
H18, replaced before they ran, stay readable: a field one does not state has the value its text
gives it.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from datetime import date, timedelta
from decimal import Decimal
from typing import Annotated, Final, Literal, Self, get_args

from pydantic import Field, NonNegativeInt, PositiveInt, model_validator

from ..config.base import FrozenModel
from ..config.schema_costs import Rate
from ..domain.base import NonEmptyText
from .prereg_replay import ReplayModelSpec

type _Name = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]
type _Positive = Annotated[Decimal, Field(gt=0, allow_inf_nan=False)]
type _Share = Annotated[Decimal, Field(gt=0, le=1, allow_inf_nan=False)]
type _Probability = Annotated[Decimal, Field(ge=0, le=1, allow_inf_nan=False)]

#: What the question shows of a share, each known by the sheet date.
FactName = Literal[
    "earnings_to_price",
    "gross_profit_to_assets",
    "industry_12_1",
    "mom_12_1",
    "last_month",
    "volatility",
    "traded_musd",
]
FACTS: Final[tuple[FactName, ...]] = get_args(FactName)
#: What the answers and the outcomes are cleared of: the batch, and every fact shown.
BATCH: Final = "batch"
#: What the exam never touches (the registration names all of them).
NEVER: Final = ("capital", "size", "slot", "gate", "h13", "h14", "h15", "pooled_records")
READINGS: Final = ("go_on", "stop", "cannot_tell")
WEEK: Final = timedelta(days=7)


class RankingWindowSpec(FrozenModel):
    first: date
    last: date
    sheets: PositiveInt
    every_weeks: PositiveInt

    @property
    def days(self) -> tuple[date, ...]:
        return tuple(self.first + WEEK * self.every_weeks * n for n in range(self.sheets))

    @model_validator(mode="after")
    def _adds_up(self) -> Self:
        if self.days[-1] != self.last:
            raise ValueError(
                f"{self.sheets} sheets, one every {self.every_weeks} weeks from {self.first}, end "
                f"on {self.days[-1]}, not on {self.last}"
            )
        return self


class RankingDatesSpec(FrozenModel):
    #: ``analyst-replay``: the windows H15's registration fixes. ``to_the_last_outcome``: its margin
    #: after the cutoff, then every Monday whose horizon had ended when the exam was registered.
    rule: Literal["analyst-replay", "to_the_last_outcome"]
    after: RankingWindowSpec
    before: RankingWindowSpec

    @model_validator(mode="after")
    def _apart(self) -> Self:
        if self.before.last >= self.after.first:
            raise ValueError("the control ends before the window after the cutoff starts")
        return self


class ShownSpec(FrozenModel):
    """The decimals each number is shown with."""

    ratios_decimals: NonNegativeInt
    percents_decimals: NonNegativeInt
    traded_musd_decimals: NonNegativeInt


class FirstCheckSpec(FrozenModel):
    batches: PositiveInt
    min_valid: PositiveInt
    side: Literal["before"]

    @model_validator(mode="after")
    def _possible(self) -> Self:
        if self.min_valid > self.batches:
            raise ValueError("the first check asks for more valid batches than it has")
        return self


class FallbackSpec(FrozenModel):
    names_a_sheet: PositiveInt
    #: On a sheet before the cutoff; unstated, as many as after it.
    control_names_a_sheet: PositiveInt | None = None
    #: Unstated, the first setting's.
    names_a_batch: PositiveInt | None = None
    output_tokens: dict[_Name, PositiveInt] = Field(min_length=1)


class QuestionSpec(FrozenModel):
    facts: list[FactName] = Field(min_length=1)
    names_a_sheet: PositiveInt
    #: On a sheet before the cutoff; unstated, as many as after it.
    control_names_a_sheet: PositiveInt | None = None
    names_a_batch: PositiveInt
    draw: NonEmptyText
    prompt: Literal["fixed_below"]
    shown: ShownSpec
    temperature: Annotated[Decimal, Field(ge=0)]
    reasoning: Literal["provider_default"]
    tools: Literal["none"]
    attempts: Literal[1]
    second_pass: Literal["invalid_batches_once_after_all_others_within_the_cap"]
    min_batch_answers: _Share
    output_tokens: dict[_Name, PositiveInt] = Field(min_length=1)
    first_check: FirstCheckSpec
    fallback: FallbackSpec

    @model_validator(mode="after")
    def _coherent(self) -> Self:
        if tuple(self.facts) != FACTS:
            raise ValueError(f"the question shows {', '.join(FACTS)}, in that order")
        for held, batch in (
            (self, self.names_a_batch),
            (self.fallback, self.fallback_names_a_batch),
        ):
            control = held.control_names_a_sheet or held.names_a_sheet
            for names in (held.names_a_sheet, control):
                if names % batch:
                    raise ValueError(f"{names} names a sheet are not whole batches")
            if control > held.names_a_sheet:
                raise ValueError("a control sheet asks about no more names than the others")
        if self.fallback.names_a_sheet > self.names_a_sheet:
            raise ValueError("the fallback asks for no more names than the first setting")
        return self

    @property
    def fallback_names_a_batch(self) -> int:
        return self.fallback.names_a_batch or self.names_a_batch


class RankingOutcomeSpec(FrozenModel):
    horizon_sessions: PositiveInt
    start: Literal["first_close_after_sheet_date"]
    measure: Literal["log_total_return"]
    max_mark_age_days: PositiveInt
    min_graded_a_sheet: PositiveInt
    #: The sizes, in euros, at which the best fifth's round trip is priced beside the verdict.
    beside_trade_values_eur: list[_Positive] = Field(min_length=1)


class LagsSpec(FrozenModel):
    after: PositiveInt
    before: PositiveInt


class RankingStatisticSpec(FrozenModel):
    weekly: Literal["rank_correlation_after_clearing"]
    cleared_of: list[NonEmptyText] = Field(min_length=1)
    estimate: Literal["mean_of_weeks"]
    newey_west_lags: LagsSpec
    lag_counts: Literal["weeks_kept_in_order"]
    alpha: Rate
    adjustment: Literal["bonferroni_over_models"]
    #: The smallest effect worth having, a correlation, and the excess log return a pick that one
    #: unit of it is worth.
    theta: Annotated[Decimal, Field(gt=0, lt=1, allow_inf_nan=False)]
    excess_per_unit: _Positive
    min_weeks: Annotated[int, Field(ge=2)]


class RankingLeakSpec(FrozenModel):
    remembering: NonEmptyText
    control_unread: Literal["go_on_reads_cannot_tell"]


class RankingProbeSpec(FrozenModel):
    rule: Literal["analyst-replay"]
    pool: Literal["names_the_draw_could_take_with_an_outcome"]
    questions_per_quarter: PositiveInt
    questions_a_call: PositiveInt = 1
    #: The share of a call's questions its reply must answer, or it is asked for again.
    min_call_answers: _Share = Decimal(1)
    seed: int
    attempts: PositiveInt
    asked: Literal["before_any_batch"]
    output_tokens: dict[_Name, PositiveInt] = Field(min_length=1)

    @model_validator(mode="after")
    def _whole_calls(self) -> Self:
        if self.questions_per_quarter % self.questions_a_call:
            raise ValueError(
                f"{self.questions_per_quarter} questions a quarter are not whole calls"
            )
        return self


class RankingPowerSpec(FrozenModel):
    """What the simulation gave before any call: excess log returns a pick, and shares."""

    difference_at_half: _Positive
    difference_at_four_fifths: _Positive
    go_on_at_theta: _Probability
    cannot_tell_at_most: _Probability


class AnalystRankingSpec(FrozenModel):
    """What a model's answers hold beyond the facts it is shown (``kind: analyst_ranking``)."""

    id: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]*$")]
    title: NonEmptyText
    kind: Literal["analyst_ranking"]
    hypothesis: Annotated[str, Field(pattern=r"^H[0-9]+$")]
    mechanism: NonEmptyText
    citation: NonEmptyText
    universe: NonEmptyText
    data_status: NonEmptyText
    models: list[ReplayModelSpec] = Field(min_length=1)
    dates: RankingDatesSpec
    question: QuestionSpec
    outcome: RankingOutcomeSpec
    statistic: RankingStatisticSpec
    leak: RankingLeakSpec
    probe: RankingProbeSpec
    readings: list[Literal["go_on", "stop", "cannot_tell"]]
    read_when: Literal["every_batch_and_question_of_every_model_has_been_asked"]
    never: list[
        Literal["capital", "size", "slot", "gate", "h13", "h14", "h15", "pooled_records"]
    ] = Field(min_length=len(NEVER))
    budget_key: Literal["llm.replay.max_usd"]
    trial_budget: Literal[0]
    power: RankingPowerSpec

    @model_validator(mode="after")
    def _coherent(self) -> Self:
        names = {model.name for model in self.models}
        if len(names) != len(self.models):
            raise ValueError("a model is registered once")
        for what, allowance in (
            ("the question", self.question.output_tokens),
            ("the fallback", self.question.fallback.output_tokens),
            ("the probe", self.probe.output_tokens),
        ):
            if set(allowance) != names:
                raise ValueError(f"{what} gives an output allowance to every model and no other")
        if len({model.training_cutoff for model in self.models}) != 1:
            raise ValueError("the dates are one cutoff's: every model has the same")
        if self.statistic.cleared_of != [BATCH, *self.question.facts]:
            raise ValueError("the answers are cleared of the batch and of every fact shown")
        fallback = self.question.fallback
        fewest = fallback.control_names_a_sheet or fallback.names_a_sheet
        if self.outcome.min_graded_a_sheet > fewest:
            raise ValueError("a week needs more graded names than the fallback asks about")
        if self.statistic.min_weeks > min(self.dates.after.sheets, self.dates.before.sheets):
            raise ValueError("a model needs more weeks than a side has")
        if self.power.difference_at_half > self.power.difference_at_four_fifths:
            raise ValueError(
                "what is found half the time is found no later than four times in five"
            )
        if tuple(self.readings) != READINGS:
            raise ValueError(f"the readings are {', '.join(READINGS)}")
        if set(self.never) != set(NEVER):
            raise ValueError("the exam reaches no capital, size, slot, gate, H13, H14, H15 or pool")
        return self

    @property
    def cutoff(self) -> str:
        """The models' one training cutoff (``YYYY-MM``)."""
        return self.models[0].training_cutoff
