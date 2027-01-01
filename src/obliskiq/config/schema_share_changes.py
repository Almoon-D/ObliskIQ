"""The shape of the splits' configuration (``config/defaults/share_changes.yaml``; MASTER_PLAN
§5.15).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from math import gcd
from typing import Annotated, Self

from pydantic import AfterValidator, Field, PositiveInt, model_validator

from .base import FrozenModel
from .schema_engines import QuotedFraction


def split_terms(text: str) -> tuple[int, int]:
    """``"3:2"`` as three new shares for two old ones; ``ValueError`` when it is no split."""
    new, colon, old = text.partition(":")
    if not (colon and new.isdigit() and old.isdigit()):
        raise ValueError(f"{text!r} is not new shares for old ones, such as 3:2")
    terms = int(new), int(old)
    if 0 in terms or terms[0] == terms[1] or gcd(*terms) != 1:
        raise ValueError(f"{text!r} is not a split in its lowest terms")
    return terms


def _terms(text: str) -> str:
    split_terms(text)
    return text


type SplitText = Annotated[str, AfterValidator(_terms)]


class ShareChangesConfig(FrozenModel):
    look_move: QuotedFraction
    doubt_move: QuotedFraction
    history_days: PositiveInt
    tolerance: QuotedFraction
    most_for_one: Annotated[int, Field(ge=2)]
    others: tuple[SplitText, ...]
    tell_days: PositiveInt
    ended_sessions: PositiveInt

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.doubt_move <= self.look_move:
            raise ValueError("doubt_move sits beyond look_move")
        return self
