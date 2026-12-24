"""The shape of the off-hours alarm's configuration (``config/defaults/market_alarm.yaml``;
MASTER_PLAN §5.11).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from typing import Annotated, Self

from pydantic import Field, PositiveFloat, PositiveInt, model_validator

from ..domain.base import Conid, NonEmptyText
from .base import FrozenModel
from .schema_engines import QuotedFraction


class AlarmIndexConfig(FrozenModel):
    """A fund whose fall is the market's, under the name the owner reads."""

    conid: Conid
    name: NonEmptyText


class AlarmHoldingConfig(FrozenModel):
    """What a sharp fall is for a holding: a multiple of its own volatility within two bounds."""

    floor: QuotedFraction
    ceiling: QuotedFraction
    volatility_multiple: PositiveFloat
    volatility_sessions: Annotated[int, Field(ge=2)]

    @model_validator(mode="after")
    def _floor_below_ceiling(self) -> Self:
        if self.floor > self.ceiling:
            raise ValueError("floor sits at or below ceiling")
        return self


class MarketAlarmConfig(FrozenModel):
    enabled: bool
    indexes: Annotated[tuple[AlarmIndexConfig, ...], Field(min_length=1)]
    index_fall: QuotedFraction
    holding: AlarmHoldingConfig
    history_days: PositiveInt
    confirm_after_minutes: PositiveInt
    max_quote_age_minutes: PositiveInt
    standstill_minutes: PositiveInt
    timeout_seconds: PositiveInt
    retry_minutes: PositiveInt
    message_gap_minutes: PositiveInt
    blind_alert_minutes: PositiveInt

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if len({index.conid for index in self.indexes}) != len(self.indexes):
            raise ValueError("indexes names a fund twice")
        if self.standstill_minutes <= self.confirm_after_minutes:
            raise ValueError("standstill_minutes sits beyond confirm_after_minutes")
        # A session's closes need more calendar days than sessions.
        if self.history_days <= self.holding.volatility_sessions:
            raise ValueError("history_days covers more than holding.volatility_sessions")
        return self
