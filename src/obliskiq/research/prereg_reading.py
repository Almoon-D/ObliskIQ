"""Whether a model that reads what a company has just filed picks the ones that go on to win
(``kind: analyst_reading``, H20; DECISIONS D235): its pre-registration's front matter.

A special situation (a spin-off, a merger paid in shares, a tender, a sale, a buyback, insiders
buying) is described in a filing. The model reads its text and says how likely the share is to beat
its industry. The front matter fixes the model, the events and the hashes of their rules, the two
readings, the question, the outcome, the statistic, the memory probe, the yardsticks and what a
result may never touch. Every field is checked here against the others, so a file that contradicts
itself is refused before anything reads it. ``research/replay/read_*.py`` runs and grades it.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import re
from datetime import date, timedelta
from decimal import Decimal
from typing import Annotated, Final, Literal, Self, get_args

from pydantic import Field, PositiveInt, model_validator

from ..config.base import FrozenModel
from ..config.schema_costs import Rate
from ..domain.base import CurrencyCode, NonEmptyText
from ..domain.research import Sha256

type _Name = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]
type _Month = Annotated[str, Field(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")]
type _Quarter = Annotated[str, Field(pattern=r"^[0-9]{4}Q[1-4]$")]
type _Positive = Annotated[Decimal, Field(gt=0, allow_inf_nan=False)]
type _Share = Annotated[Decimal, Field(gt=0, le=1, allow_inf_nan=False)]
type _Probability = Annotated[Decimal, Field(ge=0, le=1, allow_inf_nan=False)]
type _Correlation = Annotated[Decimal, Field(gt=0, lt=1, allow_inf_nan=False)]

EventKind = Literal[
    "spin",
    "merger",
    "tender_own",
    "tender_target",
    "exit",
    "sale",
    "buyback",
    "buyback_results",
    "cluster",
]
KINDS: Final[tuple[EventKind, ...]] = get_args(EventKind)
#: What the question shows of a company, each known on the filing's date.
ReadingFact = Literal[
    "value", "traded", "last_month", "momentum", "volatility", "book", "filing_day"
]
FACTS: Final[tuple[ReadingFact, ...]] = get_args(ReadingFact)
#: The companies a reading is about: of every size, or the small ones alone.
Group = Literal["all", "small"]
GROUPS: Final[tuple[Group, ...]] = get_args(Group)
#: What the answers and the outcomes are cleared of besides the facts shown.
CLEARED: Final = ("month_of_filing", "kind", "industry")
#: What the exam never touches (the registration names all of them).
Never = Literal["capital", "size", "slot", "gate", "h13", "h14", "h15", "h19", "pooled_records"]
NEVER: Final[tuple[Never, ...]] = get_args(Never)
READINGS: Final = ("go_on", "stop", "cannot_tell")
#: The exploration whose rules the registration fixes by their hashes.
RULE_FILES: Final = ("events.py", "panel.py", "power.py")
#: The order the first check's events are taken in: a hash of the seed and the filing's number.
FIRST_CHECK_ORDER: Final = re.compile(r"sha256 of '(\d+):<accession>', ascending")


class ReadingModelSpec(FrozenModel):
    """The model examined: its config name, its provider's id, the cutoff its provider states and
    the day from which nothing new can be in its weights."""

    name: _Name
    model_id: NonEmptyText
    provider: Literal["gemini_api_free_plan"]
    training_cutoff: _Month
    cutoff_source: Literal["stated", "inherited"]
    cutoff_read: date
    cutoff_evidence: NonEmptyText
    weights_public_from: date


class FloorsSpec(FrozenModel):
    price_usd: _Positive
    traded_usd_a_day: _Positive


class ReadingEventsSpec(FrozenModel):
    rules: NonEmptyText
    #: The SHA-256 of each file of the exploration that holds a rule, as registered.
    sha256: dict[str, Sha256]
    kinds: list[EventKind]
    floors: FloorsSpec
    first: date

    @model_validator(mode="after")
    def _whole(self) -> Self:
        if tuple(self.kinds) != KINDS:
            raise ValueError(f"the kinds are {', '.join(KINDS)}, in that order")
        if set(self.sha256) != set(RULE_FILES):
            raise ValueError(f"the hashes are those of {', '.join(RULE_FILES)}")
        return self


class GroupSpec(FrozenModel):
    """One reading: whose companies, the last day a filing counts and when it may be read."""

    name: Group
    reading: Literal["first", "second"]
    last_filed: date
    read_from: date
    value_under_usd: _Positive | None = None

    @model_validator(mode="after")
    def _later(self) -> Self:
        if self.read_from <= self.last_filed:
            raise ValueError("a reading is made after its last filing")
        if (self.name == "small") != (self.value_under_usd is not None):
            raise ValueError("the small companies have a value they stay under, and only they")
        return self


class ReadingFirstCheckSpec(FrozenModel):
    events: PositiveInt
    min_valid: PositiveInt
    side: Literal["before"]
    order: Annotated[str, Field(pattern=FIRST_CHECK_ORDER)]

    @model_validator(mode="after")
    def _possible(self) -> Self:
        if self.min_valid > self.events:
            raise ValueError("the first check asks for more valid answers than it has events")
        return self


class ReadingFallbackSpec(FrozenModel):
    temperature: Literal["provider_default"]


class ReadingQuestionSpec(FrozenModel):
    facts: list[ReadingFact]
    event_words: dict[EventKind, NonEmptyText]
    events_a_call: Literal[1]
    characters: PositiveInt
    prompt: Literal["fixed_below"]
    temperature: Annotated[Decimal, Field(ge=0)]
    reasoning: Literal["high"]
    tools: Literal["none"]
    attempts: Literal[1]
    second_pass: Literal["invalid_answers_once_after_all_others"]
    output_tokens: PositiveInt
    first_check: ReadingFirstCheckSpec
    fallback: ReadingFallbackSpec
    #: Under this many calls a day the exam is not run as registered.
    least_calls_a_day: PositiveInt

    @model_validator(mode="after")
    def _whole(self) -> Self:
        if tuple(self.facts) != FACTS:
            raise ValueError(f"the question shows {', '.join(FACTS)}, in that order")
        if set(self.event_words) != set(KINDS):
            raise ValueError("every kind of event has its words, and nothing else has")
        return self


class ReadingOutcomeSpec(FrozenModel):
    horizon_sessions: PositiveInt
    beside_sessions: list[PositiveInt] = Field(min_length=1)
    start: Literal["first_close_after_the_filing_date"]
    measure: Literal["log_total_return_less_its_industry"]
    gone_waits_sessions: PositiveInt
    min_graded: _Share

    @model_validator(mode="after")
    def _apart(self) -> Self:
        if self.horizon_sessions in self.beside_sessions:
            raise ValueError("the horizon that decides is not one of those beside it")
        return self


class ReadingStatisticSpec(FrozenModel):
    rank: Literal["within_the_month_of_filing"]
    cleared_of: list[NonEmptyText]
    estimate: Literal["correlation_of_what_is_left"]
    newey_west_lags: PositiveInt
    interval: Literal["student_t_months_less_one"]
    alpha: Rate
    adjustment: Literal["bonferroni_over_readings"]
    readings_counted: PositiveInt
    #: The smallest effect worth having, a correlation, and the excess return a pick that one unit
    #: of it is worth over the horizon, both by group.
    theta: dict[Group, _Correlation]
    excess_per_unit: dict[Group, _Positive]
    since_release_at_least: Literal["half_of_theta"]
    min_months: Annotated[int, Field(ge=2)]


class ReadingProbeSpec(FrozenModel):
    rule: Literal["analyst-replay"]
    quarters: list[_Quarter] = Field(min_length=1)
    control_quarters: list[_Quarter] = Field(min_length=1)
    alpha_a_quarter: Rate
    questions_per_quarter: PositiveInt
    questions_a_call: PositiveInt
    min_call_answers: _Share
    sessions: PositiveInt
    seed: int
    attempts: PositiveInt
    asked: Literal["before_any_event"]

    @model_validator(mode="after")
    def _whole_calls(self) -> Self:
        if self.questions_per_quarter % self.questions_a_call:
            raise ValueError(
                f"{self.questions_per_quarter} questions a quarter are not whole calls"
            )
        if max(self.control_quarters) >= min(self.quarters):
            raise ValueError("the control quarters end before the first one the exam reads")
        return self


class FundYardstickSpec(FrozenModel):
    symbol: NonEmptyText
    currency: CurrencyCode
    round_trip_cost: _Positive
    of: Literal["fifth_liked_best"]


class YardsticksSpec(FrozenModel):
    facts: Literal["cleared_in_the_statistic"]
    fund: FundYardstickSpec


class ReadingPowerSpec(FrozenModel):
    """What the simulation gave before any call."""

    go_on_at_theta: dict[Group, _Probability]
    go_on_with_no_edge_at_most: _Probability


class AnalystReadingSpec(FrozenModel):
    """What a model reads in a company's filing beyond simple facts (``kind: analyst_reading``)."""

    id: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]*$")]
    title: NonEmptyText
    kind: Literal["analyst_reading"]
    hypothesis: Annotated[str, Field(pattern=r"^H[0-9]+$")]
    mechanism: NonEmptyText
    citation: NonEmptyText
    universe: NonEmptyText
    data_status: NonEmptyText
    model: ReadingModelSpec
    events: ReadingEventsSpec
    groups: list[GroupSpec]
    question: ReadingQuestionSpec
    outcome: ReadingOutcomeSpec
    statistic: ReadingStatisticSpec
    probe: ReadingProbeSpec
    yardsticks: YardsticksSpec
    readings: list[Literal["go_on", "stop", "cannot_tell"]]
    read_when: Literal["every_event_of_the_reading_has_been_asked"]
    never: list[Never]
    budget_key: Literal["llm.replay.max_usd"]
    #: The exam is free or it is not run.
    max_usd: Annotated[Decimal, Field(ge=0, le=0)]
    trial_budget: Literal[0]
    power: ReadingPowerSpec

    @model_validator(mode="after")
    def _coherent(self) -> Self:
        if [(g.name, g.reading) for g in self.groups] != [("all", "first"), ("small", "second")]:
            raise ValueError("the first reading is of all the companies, the second of small ones")
        first, second = self.groups
        if second.last_filed <= first.last_filed or second.read_from <= first.read_from:
            raise ValueError("the second reading takes later filings and is made later")
        cutoff = date.fromisoformat(f"{self.model.training_cutoff}-28") + timedelta(days=4)
        if self.events.first < cutoff.replace(day=1):
            raise ValueError("the events start after the model's training cutoff")
        if not self.events.first < self.model.weights_public_from <= first.last_filed:
            raise ValueError("the weights were made public inside the window")
        for what, by_group in (
            ("theta", self.statistic.theta),
            ("the excess a unit is worth", self.statistic.excess_per_unit),
            ("the power", self.power.go_on_at_theta),
        ):
            if set(by_group) != set(GROUPS):
                raise ValueError(f"{what} is given for both groups")
        if self.statistic.cleared_of != [*CLEARED, *self.question.facts]:
            raise ValueError(
                "the answers are cleared of the month, the kind, the industry and every fact shown"
            )
        if self.probe.sessions != self.outcome.horizon_sessions:
            raise ValueError("the memory questions are about the outcome's own horizon")
        if tuple(self.readings) != READINGS:
            raise ValueError(f"the readings are {', '.join(READINGS)}")
        if set(self.never) != set(NEVER) or len(self.never) != len(NEVER):
            raise ValueError(f"the exam reaches none of {', '.join(NEVER)}")
        return self

    def group(self, name: Group) -> GroupSpec:
        return next(group for group in self.groups if group.name == name)

    @property
    def first_check_seed(self) -> int:
        found = FIRST_CHECK_ORDER.search(self.question.first_check.order)
        assert found is not None  # the field's pattern
        return int(found.group(1))
