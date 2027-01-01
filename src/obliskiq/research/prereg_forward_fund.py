"""Whether the filings an exam's model likes best, chosen on their day, beat the world fund
(``kind: forward_fund_yardstick``; DECISIONS D242): its pre-registration's front matter.

H20 (``prereg_reading.py``) compares with a world fund the fifth of the filings its model likes best
in the whole window, a list nobody could have drawn up at the time. This registers the same
comparison on a list that could have been bought: each filing is judged against those known by its
day. It is a second yardstick of that exam, with no reading, trial or call of its own, and real
money needs both. ``research/replay/read_forward.py`` draws the list.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from decimal import Decimal
from typing import Annotated, Final, Literal, Self, get_args

from pydantic import Field, PositiveInt, model_validator

from ..config.base import FrozenModel
from ..domain.base import NonEmptyText
from ..domain.research import Sha256
from .prereg_reading import CLEARED, FACTS, GROUPS, Group

type _Share = Annotated[Decimal, Field(gt=0, le=1, allow_inf_nan=False)]
type _Probability = Annotated[Decimal, Field(ge=0, le=1, allow_inf_nan=False)]

#: What the answers are cleared of: H20's own but the month, for those of a day are one group.
CLEARED_THEN: Final = (*CLEARED[1:], *FACTS)
NeverThen = Literal[
    "h20s_reading", "capital", "size", "slot", "h13", "h14", "h15", "h19", "pooled_records"
]
Beside = Literal[
    "picks",
    "before_costs",
    "each_month_alike",
    "since_weights_were_public",
    "cost_model_by_size",
    "shared_with_h20s_fifth",
]


class YardstickOfSpec(FrozenModel):
    """The registration it is a yardstick of, and its text's hash."""

    preregistration: NonEmptyText
    sha256: Sha256


class KnownOnSpec(FrozenModel):
    """The day an event is known: a new share's facts need its first close."""

    spin: Literal["entry"]
    exit: Literal["entry"]
    every_other_kind: Literal["filing_date"]


class ForwardRuleSpec(FrozenModel):
    """How a filing is picked with what was known on its day."""

    code: NonEmptyText
    sha256: Sha256
    among: Literal["answered_events_of_the_reading"]
    known_on: KnownOnSpec
    compared_with: Literal["every_one_known_by_that_day_that_day_included"]
    least_events: PositiveInt
    rank: Literal["among_those_events"]
    cleared_of: list[NonEmptyText]
    industry_events: PositiveInt
    picked: Literal["among_the_greatest_fifth_of_what_is_left"]

    @model_validator(mode="after")
    def _as_the_exam(self) -> Self:
        if tuple(self.cleared_of) != CLEARED_THEN:
            raise ValueError("the answers are cleared of the kind, the industry and every fact")
        return self


class ForwardOutcomeSpec(FrozenModel):
    measure: Literal["mean_over_the_picks_in_euros_less_the_fund_less_the_round_trip"]
    not_counted: tuple[Literal["quarter_trimmed_by_h20s_probe"], Literal["no_outcome"]]
    min_picks_graded: _Share


class ForwardAnswersSpec(FrozenModel):
    beats: Literal["mean_above_zero"]
    does_not_beat: Literal["anything_else"]


class ForwardPowerSpec(FrozenModel):
    """What the simulation gave before any call."""

    beats_at_theta: dict[Group, _Probability]
    beats_at_the_bar: dict[Group, _Probability]
    beats_with_no_edge_at_most: _Probability


class ForwardFundSpec(FrozenModel):
    """An exam's favourites, chosen on their day, against the world fund."""

    id: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]*$")]
    title: NonEmptyText
    kind: Literal["forward_fund_yardstick"]
    hypothesis: Annotated[str, Field(pattern=r"^H[0-9]+$")]
    yardstick_of: YardstickOfSpec
    rule: ForwardRuleSpec
    outcome: ForwardOutcomeSpec
    answers: ForwardAnswersSpec
    groups: list[Group]
    made_with: Literal["h20s_reading_of_the_same_group"]
    beside: list[Beside]
    real_money_needs: tuple[Literal["h20s_own_yardstick_of_the_fund"], Literal["this_one"]]
    never: list[NeverThen]
    trials_added: Literal[0]
    calls_added: Literal[0]
    power: ForwardPowerSpec

    @model_validator(mode="after")
    def _whole(self) -> Self:
        if tuple(self.groups) != GROUPS:
            raise ValueError("the comparison is made of both groups")
        for what, given, every in (
            ("the figures given beside it", self.beside, get_args(Beside)),
            ("what it never touches", self.never, get_args(NeverThen)),
        ):
            if sorted(given) != sorted(every):
                raise ValueError(f"{what} are {', '.join(every)}")
        if {*self.power.beats_at_theta} != {*GROUPS} or {*self.power.beats_at_the_bar} != {*GROUPS}:
            raise ValueError("the power is given for both groups")
        return self
