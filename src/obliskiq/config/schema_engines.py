"""The shape of the engines' configuration: the options sleeve and its zombie test, the risk
engine's stops and rules, the FX engine and the commodity engine (lite's ``option_sleeve``,
``zombie_test``, ``equity_risk``, ``portfolio_circuit_breaker``, ``fx_inflation`` and
``commodities`` keys they read).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import itertools
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import Field, PositiveFloat, PositiveInt, model_validator

from ..domain.base import CurrencyCode, NonEmptyText
from .base import FrozenModel, Identifier
from .schema_sources import SeriesId

#: A probability or a share, inside (0, 1).
type Share = Annotated[float, Field(gt=0, lt=1)]
#: A money multiple or share, quoted, finite and positive.
type PositiveDecimal = Annotated[Decimal, Field(gt=0, allow_inf_nan=False)]

#: A fraction of a value, quoted, inside (0, 1).
type QuotedFraction = Annotated[Decimal, Field(gt=0, lt=1, allow_inf_nan=False)]

type ExitReason = Literal["target", "time_window", "trailing_stop"]
type Wrapper = Literal["eu_listed_physical_etc", "producer_equity", "futures_tracking_wrapper"]

#: The wrapper the contango ceiling refuses while it is breached.
FUTURES_TRACKING_WRAPPER = "futures_tracking_wrapper"


class SleeveActivationConfig(FrozenModel):
    """The sleeve's activation condition (DECISIONS D66): its hypothesis and the friction gate."""

    hypothesis: NonEmptyText
    friction_max_share_of_premium: Annotated[Decimal, Field(gt=0, lt=1, allow_inf_nan=False)]


class ScaledExitConfig(FrozenModel):
    """The scaled exit of an option block: at ``premium_multiple`` times the premium paid,
    ``fraction`` of the contracts is sold, once."""

    premium_multiple: Annotated[Decimal, Field(gt=1, allow_inf_nan=False)]
    fraction: Annotated[Decimal, Field(gt=0, lt=1, allow_inf_nan=False)]


class OptionSleeveConfig(FrozenModel):
    """lite's ``option_sleeve`` keys, less ``budget_pct`` (``capital.budgets.option_premium``)."""

    loss_penalty_multiple: PositiveDecimal
    recovery_basis: Literal["realised_gains"]
    qualifying_exit_reasons: list[ExitReason] = Field(min_length=1)
    min_payoff_ratio: PositiveFloat
    max_concurrent_positions: PositiveInt
    min_premium_base_currency: PositiveDecimal
    block_share: Annotated[Decimal, Field(gt=0, le=1, allow_inf_nan=False)]
    scaled_exit: ScaledExitConfig
    activation: SleeveActivationConfig

    @model_validator(mode="after")
    def _distinct(self) -> Self:
        if len(set(self.qualifying_exit_reasons)) != len(self.qualifying_exit_reasons):
            raise ValueError("qualifying_exit_reasons lists a reason twice")
        return self


class ZombieTestConfig(FrozenModel):
    """lite's ``zombie_test``: four conditions, all on consecutive review sessions."""

    max_delta: Share
    max_dte: PositiveInt
    max_prob_target: Share
    max_prob_ratio_vs_entry: Share
    min_recoverable_pct_of_premium: Share
    consecutive_sessions_required: PositiveInt
    prob_vol_source: Literal["strike_smile_iv"]
    book_penalty_at: Literal["detection", "close"]


class EquityRiskConfig(FrozenModel):
    """lite's ``equity_risk`` keys and the ATR window its stops are scaled by."""

    stop_type: Literal["volatility_scaled"]
    stop_atr_multiple: PositiveFloat
    trailing_stop_enabled: bool
    trailing_stop_atr_multiple: PositiveFloat
    atr_period: PositiveInt
    allow_averaging_down: bool
    pre_earnings_rule: Literal["hold", "flag_and_size", "force_reduce"]
    pre_earnings_range_decile_trigger: Share


class LossBrakeStep(FrozenModel):
    """From a fall of ``fall`` on, a new thesis is entered at ``entry_size`` of its size."""

    fall: QuotedFraction
    entry_size: Annotated[Decimal, Field(ge=0, lt=1, allow_inf_nan=False)]


class LossBrakeConfig(FrozenModel):
    """The loss brake's steps, each deeper and smaller than the one before (DECISIONS D193)."""

    steps: Annotated[tuple[LossBrakeStep, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def _steps_deepen(self) -> Self:
        for before, after in itertools.pairwise(self.steps):
            if after.fall <= before.fall or after.entry_size >= before.entry_size:
                raise ValueError("each step has a deeper fall and a smaller entry_size")
        return self


class PortfolioCircuitBreakerConfig(FrozenModel):
    """lite's ``portfolio_circuit_breaker`` keys, the hard breaker's threshold and what both
    are measured with (MASTER_PLAN §5.11)."""

    monthly_drawdown_pct: QuotedFraction
    action: Literal["freeze_new_buys_and_audit"]
    window_days: PositiveInt
    min_observations: Annotated[int, Field(ge=2)]
    hard_drawdown_pct: QuotedFraction
    close_cycle: Identifier
    max_close_age_days: PositiveInt
    loss_brake: LossBrakeConfig
    equity_reference_conid: PositiveInt

    @model_validator(mode="after")
    def _hard_beyond_the_freeze(self) -> Self:
        if self.hard_drawdown_pct <= self.monthly_drawdown_pct:
            raise ValueError("hard_drawdown_pct sits beyond monthly_drawdown_pct")
        return self


class CurrencySeriesConfig(FrozenModel):
    """The series of a currency no macro-board region is in: its rate against the base, its
    inflation year on year and its policy rate (``null``: no source here serves it)."""

    fx: SeriesId | None
    inflation: SeriesId | None
    policy: SeriesId | None

    @model_validator(mode="after")
    def _forecastable(self) -> Self:
        if self.inflation is None and self.policy is None:
            raise ValueError("a currency needs its inflation or its policy rate")
        return self


class CurrencyOutlookConfig(FrozenModel):
    """What the currency outlook counts and reads (``engines/fx/outlook.py``)."""

    min_gap: PositiveFloat
    max_reading_age_days: PositiveInt
    currencies: dict[CurrencyCode, CurrencySeriesConfig]


class FxInflationConfig(FrozenModel):
    """lite's ``fx_inflation`` keys the FX engine reads, and the currency outlook's."""

    require_four_way_decomposition: bool
    high_inflation_cpi_yoy: PositiveFloat
    high_depreciation_3y_annualised: PositiveFloat
    depreciation_window_years: PositiveInt
    carry_illusion_tolerance: PositiveFloat
    outlook: CurrencyOutlookConfig
    #: The rate series of a currency nothing here is bought in, whose amounts are still read.
    valued: dict[CurrencyCode, SeriesId]


class CommodityTermStructureConfig(FrozenModel):
    contango_max_annualised_for_futures_wrapper: PositiveFloat


class CommodityCotConfig(FrozenModel):
    extreme_percentile: Annotated[float, Field(gt=0.5, lt=1)]
    require_price_confirmation: bool


class CommodityHistoryConfig(FrozenModel):
    seasonal_adjustment: bool


class CommodityInventoryConfig(FrozenModel):
    seasonal_window_years: PositiveInt
    seasonal_week_halfwidth: Annotated[int, Field(ge=0)]
    min_band_observations: Annotated[int, Field(ge=2)]


class CommoditiesConfig(FrozenModel):
    """The keys of lite's ``commodities`` block the commodity engine reads."""

    term_structure: CommodityTermStructureConfig
    preferred_wrapper_order: list[Wrapper] = Field(min_length=1)
    cot: CommodityCotConfig
    history: CommodityHistoryConfig
    inventory: CommodityInventoryConfig

    @model_validator(mode="after")
    def _wrappers(self) -> Self:
        order = self.preferred_wrapper_order
        if len(set(order)) != len(order):
            raise ValueError("preferred_wrapper_order lists a wrapper twice")
        if order == [FUTURES_TRACKING_WRAPPER]:
            raise ValueError(
                "preferred_wrapper_order needs a wrapper besides the futures-tracking one, which "
                "the contango ceiling refuses"
            )
        return self
