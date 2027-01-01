"""Execution modes: explicit, audited upgrades; automatic downgrades; what each mode may write.

Adapted from the legacy paper gate (Inversor-Inteligente's tests/test_paper_gate.py,
``test_assert_live_trading_allowed_raises_when_not_pass``): the live levels stay blocked until
the promotion gate exists and passes; here it does not exist yet, so they are refused outright.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from pathlib import Path
from typing import Any

import pytest

from obliskiq.config import ObliskConfig
from obliskiq.domain.orders import ExecutionMode
from obliskiq.errors import ModeChangeRefusedError, StoreError
from obliskiq.execution.modes import (
    PROMOTION_UNTESTED,
    Modes,
    PromotionCheck,
    _one_level_up,
    forced_shadow_on,
    forced_shadow_path,
    write_refusal,
    wrong_store,
)
from obliskiq.store import Store, open_database
from obliskiq.store import orders as repo
from obliskiq.store.worker import StoreWorker


@pytest.fixture
async def fresh(shipped_settings: ObliskConfig, tmp_path: Path) -> Any:
    worker = StoreWorker(
        lambda: open_database(tmp_path / "modes.db", busy_timeout_ms=1000, synchronous="NORMAL")
    )
    yield worker
    await worker.aclose()


async def test_the_initial_mode_comes_from_configuration(
    fresh: StoreWorker, shipped_settings: ObliskConfig
) -> None:
    modes = Modes(fresh, shipped_settings, profile="paper")
    assert await modes.current() is shipped_settings.execution.modes.initial
    assert await modes.current() is ExecutionMode.SHADOW


async def test_an_upgrade_to_paper_is_an_audited_owner_command(
    fresh: StoreWorker, shipped_settings: ObliskConfig
) -> None:
    modes = Modes(fresh, shipped_settings, profile="paper")
    change = await modes.upgrade(ExecutionMode.PAPER, actor="owner", reason="ten clean days")
    assert await modes.current() is ExecutionMode.PAPER
    recorded = await fresh.run(repo.latest_mode_change)
    assert recorded == change.model_copy(update={"at": change.at.replace(microsecond=0)})
    assert recorded is not None
    assert PROMOTION_UNTESTED in recorded.reason
    assert recorded.direction == "upgrade"
    assert recorded.actor == "owner"


@pytest.mark.parametrize("profile", ["live", None])
async def test_paper_needs_the_paper_profile(
    fresh: StoreWorker, shipped_settings: ObliskConfig, profile: Any
) -> None:
    modes = Modes(fresh, shipped_settings, profile=profile)
    with pytest.raises(ModeChangeRefusedError):
        await modes.upgrade(ExecutionMode.PAPER, actor="owner", reason="r")
    assert await modes.current() is ExecutionMode.SHADOW


@pytest.mark.parametrize("target", [ExecutionMode.LIVE_SMALL, ExecutionMode.LIVE])
@pytest.mark.parametrize("profile", ["paper", "live"])
@pytest.mark.parametrize("passed", [None, False])
async def test_the_live_levels_need_the_promotion_gate_s_passed_verdict(
    fresh: StoreWorker,
    shipped_settings: ObliskConfig,
    target: ExecutionMode,
    profile: Any,
    passed: bool | None,
) -> None:
    modes = Modes(fresh, shipped_settings, profile=profile)
    check = None if passed is None else PromotionCheck(target, passed, "not met")
    with pytest.raises(ModeChangeRefusedError, match="promotion_gate_not_passed"):
        await modes.upgrade(target, actor="owner", reason="r", promotion=check)
    assert await fresh.run(repo.latest_mode_change) is None


async def test_a_passed_verdict_on_another_level_is_refused(
    fresh: StoreWorker, shipped_settings: ObliskConfig
) -> None:
    modes = Modes(fresh, shipped_settings, profile="live")
    check = PromotionCheck(ExecutionMode.LIVE_SMALL, True, "met")
    with pytest.raises(ModeChangeRefusedError, match="not live"):
        await modes.upgrade(ExecutionMode.LIVE, actor="owner", reason="r", promotion=check)


def _as_the_live_account_s(store: Store) -> None:
    """What `obliskiq live start` marks a store with."""
    store.execute(
        "INSERT INTO live_store (singleton, started_at, started_by, version) "
        "VALUES (1, '2027-01-04T18:00:00Z', 'owner', '1')"
    )


@pytest.fixture
async def live_account(fresh: StoreWorker) -> StoreWorker:
    await fresh.run(_as_the_live_account_s)
    return fresh


def met(target: ExecutionMode) -> PromotionCheck:
    return PromotionCheck(target, True, f"{target.value}: every criterion is met")


async def test_a_passed_verdict_cannot_skip_a_level(
    live_account: StoreWorker, shipped_settings: ObliskConfig
) -> None:
    modes = Modes(live_account, shipped_settings, profile="live")
    with pytest.raises(ModeChangeRefusedError, match="one level at a time"):
        await modes.upgrade(
            ExecutionMode.LIVE, actor="owner", reason="r", promotion=met(ExecutionMode.LIVE)
        )


async def test_a_passed_verdict_still_needs_the_live_profile(
    live_account: StoreWorker, shipped_settings: ObliskConfig
) -> None:
    modes = Modes(live_account, shipped_settings, profile="paper")
    check = PromotionCheck(ExecutionMode.LIVE_SMALL, True, "met")
    with pytest.raises(ModeChangeRefusedError, match="profile live"):
        await modes.upgrade(ExecutionMode.LIVE_SMALL, actor="owner", reason="r", promotion=check)


async def test_real_money_needs_a_store_started_for_it(
    fresh: StoreWorker, shipped_settings: ObliskConfig
) -> None:
    """DECISIONS D246: an empty store has no paper order and no paper record either."""
    modes = Modes(fresh, shipped_settings, profile="live")
    with pytest.raises(ModeChangeRefusedError, match="not_a_live_store"):
        await modes.upgrade(
            ExecutionMode.LIVE_SMALL,
            actor="owner",
            reason="r",
            promotion=met(ExecutionMode.LIVE_SMALL),
        )
    assert await fresh.run(repo.latest_mode_change) is None


async def test_the_live_account_s_store_starts_in_shadow_and_never_holds_paper(
    live_account: StoreWorker, shipped_settings: ObliskConfig
) -> None:
    initial = shipped_settings.execution.modes.model_copy(update={"initial": ExecutionMode.PAPER})
    execution = shipped_settings.execution.model_copy(update={"modes": initial})
    settings = shipped_settings.model_copy(update={"execution": execution})
    modes = Modes(live_account, settings, profile="paper")
    assert await modes.current() is ExecutionMode.SHADOW
    with pytest.raises(ModeChangeRefusedError, match="live_store: this store was started for"):
        await modes.upgrade(ExecutionMode.PAPER, actor="owner", reason="r")


async def test_a_passed_verdict_under_the_live_profile_upgrades_and_is_audited(
    live_account: StoreWorker, shipped_settings: ObliskConfig
) -> None:
    modes = Modes(live_account, shipped_settings, profile="live")
    change = await modes.upgrade(
        ExecutionMode.LIVE_SMALL,
        actor="owner",
        reason="r",
        promotion=met(ExecutionMode.LIVE_SMALL),
    )
    assert change.to_mode is ExecutionMode.LIVE_SMALL
    assert "promotion gate: live-small: every criterion is met" in change.reason
    assert await modes.current() is ExecutionMode.LIVE_SMALL


async def test_real_money_is_refused_on_a_store_of_the_paper_account(order_rig: Any) -> None:
    """DECISIONS D243: one order for the paper account is enough, whatever the verdict says."""
    await order_rig.intent()
    settings, worker = order_rig.settings, order_rig.worker
    small = Modes(worker, settings, profile="live")
    check = PromotionCheck(ExecutionMode.LIVE_SMALL, True, "met")
    with pytest.raises(ModeChangeRefusedError, match="paper_store: this store holds 1 orders"):
        await small.upgrade(ExecutionMode.LIVE_SMALL, actor="owner", reason="r", promotion=check)
    assert await small.current() is ExecutionMode.PAPER


async def test_each_account_has_a_store_of_its_own(fresh: StoreWorker) -> None:
    assert await fresh.run(wrong_store, "paper") is None
    assert "not_a_live_store" in (await fresh.run(wrong_store, "live") or "")
    await fresh.run(_as_the_live_account_s)
    assert await fresh.run(wrong_store, "live") is None
    assert "started for the live account on 2027-01-04" in (
        await fresh.run(wrong_store, "paper") or ""
    )


# ── the way back after a stand-down (DECISIONS D246) ──


@pytest.mark.parametrize("left", [ExecutionMode.LIVE_SMALL, ExecutionMode.LIVE])
async def test_the_owner_may_go_back_to_the_level_a_stand_down_left(
    live_account: StoreWorker, shipped_settings: ObliskConfig, left: ExecutionMode
) -> None:
    modes = Modes(live_account, shipped_settings, profile="live")
    for level in (ExecutionMode.LIVE_SMALL, ExecutionMode.LIVE)[: left.rank - 1]:
        await modes.upgrade(level, actor="owner", reason="r", promotion=met(level))
    assert await modes.current() is left
    await modes.stand_down(actor="breaker", reason="it fell")
    assert await modes.current() is ExecutionMode.SHADOW
    untested = PromotionCheck(left, False, "not met (1 trading day of shadow)")
    for check in (None, untested):
        with pytest.raises(ModeChangeRefusedError, match="promotion_gate_not_passed"):
            await modes.upgrade(left, actor="owner", reason="r", promotion=check)
    if left is ExecutionMode.LIVE_SMALL:
        with pytest.raises(ModeChangeRefusedError, match="nor the one a stand-down left"):
            await modes.upgrade(
                ExecutionMode.LIVE, actor="owner", reason="r", promotion=met(ExecutionMode.LIVE)
            )
    await modes.upgrade(left, actor="owner", reason="seen and mended", promotion=met(left))
    assert await modes.current() is left


async def test_a_stand_down_the_file_holds_is_recorded_once_the_store_takes_it(
    live_account: StoreWorker, shipped_settings: ObliskConfig, tmp_path: Path
) -> None:
    """From that row the gate counts the days in shadow; the file goes on holding the mode."""
    modes = Modes(live_account, shipped_settings, profile="live", data_dir=tmp_path)
    small = ExecutionMode.LIVE_SMALL
    await modes.upgrade(small, actor="owner", reason="r", promotion=met(small))
    assert await modes.record_forced(actor="service") is None
    forced_shadow_path(tmp_path).write_text(
        '{"at": "2027-02-01T10:00:00Z", "actor": "breaker", "reason": "it fell"}', encoding="utf-8"
    )
    late = await modes.record_forced(actor="service")
    assert late is not None
    assert (late.from_mode, late.to_mode) == (small, ExecutionMode.SHADOW)
    assert "breaker at 2027-02-01T10:00:00Z: it fell" in late.reason
    assert await modes.record_forced(actor="service") is None
    assert forced_shadow_on(tmp_path)
    await modes.upgrade(small, actor="owner", reason="back", promotion=met(small))
    assert not forced_shadow_on(tmp_path)
    assert await modes.current() is small
    assert len(await live_account.run(repo.mode_changes)) == 3


async def test_paper_records_the_gate_s_verdict_when_given(
    fresh: StoreWorker, shipped_settings: ObliskConfig
) -> None:
    modes = Modes(fresh, shipped_settings, profile="paper")
    check = PromotionCheck(ExecutionMode.PAPER, False, "paper: not met (10 trading days)")
    change = await modes.upgrade(ExecutionMode.PAPER, actor="owner", reason="r", promotion=check)
    assert "promotion gate: paper: not met" in change.reason


async def test_an_upgrade_must_go_up(fresh: StoreWorker, shipped_settings: ObliskConfig) -> None:
    modes = Modes(fresh, shipped_settings, profile="paper")
    with pytest.raises(ModeChangeRefusedError):
        await modes.upgrade(ExecutionMode.SHADOW, actor="owner", reason="r")
    # Nor to the mode it is in: recorded again, its days would count from today.
    await modes.upgrade(ExecutionMode.PAPER, actor="owner", reason="r")
    with pytest.raises(ModeChangeRefusedError, match="paper is not above the current paper"):
        await modes.upgrade(ExecutionMode.PAPER, actor="owner", reason="r")


async def test_downgrades_are_automatic_and_audited(
    fresh: StoreWorker, shipped_settings: ObliskConfig
) -> None:
    modes = Modes(fresh, shipped_settings, profile="paper")
    assert await modes.downgrade(ExecutionMode.SHADOW, actor="system", reason="r") is None
    await modes.upgrade(ExecutionMode.PAPER, actor="owner", reason="r")
    change = await modes.downgrade(ExecutionMode.SHADOW, actor="system", reason="breaker")
    assert change is not None
    assert change.direction == "downgrade"
    assert await modes.current() is ExecutionMode.SHADOW
    assert modes.profile == "paper"


def test_what_each_mode_may_write() -> None:
    assert write_refusal(ExecutionMode.SHADOW, "paper") is not None
    assert write_refusal(ExecutionMode.SHADOW, "live") is not None
    assert write_refusal(ExecutionMode.PAPER, "paper") is None
    assert write_refusal(ExecutionMode.PAPER, "live") is not None
    assert write_refusal(ExecutionMode.PAPER, None) is not None
    # The live levels write only under the live profile (reached through the promotion gate).
    for mode in (ExecutionMode.LIVE_SMALL, ExecutionMode.LIVE):
        assert write_refusal(mode, "live") is None
        for profile in ("paper", None):
            refusal = write_refusal(mode, profile)  # type: ignore[arg-type]
            assert refusal is not None
            assert "profile live" in refusal


# ── edges a small change could move unseen (docs/AUDIT.md, Session 20a) ──


@pytest.mark.parametrize("current", [ExecutionMode.PAPER, ExecutionMode.LIVE])
def test_only_the_first_live_level_leads_to_the_second(current: ExecutionMode) -> None:
    assert _one_level_up(ExecutionMode.LIVE, ExecutionMode.LIVE_SMALL, ())
    assert not _one_level_up(ExecutionMode.LIVE, current, ())


async def test_a_stand_down_is_held_by_a_file_even_without_the_data_directory(
    shipped_settings: ObliskConfig, tmp_path: Path
) -> None:
    """The store cannot be opened because its whole directory is gone."""
    gone = tmp_path / "moved" / "data"

    def unopenable() -> Store:
        raise StoreError(f"{gone} does not exist")

    worker = StoreWorker(unopenable)
    modes = Modes(worker, shipped_settings, profile="paper", data_dir=gone)
    try:
        stood = await modes.stand_down(actor="breaker", reason="it fell")
    finally:
        await worker.aclose()
    assert stood.by_file
    assert forced_shadow_on(gone)
