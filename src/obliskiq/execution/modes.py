"""Execution modes: shadow, paper, live-small, live (MASTER_PLAN §5.12, §5.19).

* ``shadow`` sends the broker nothing but the protective stops of the positions it holds
  (DECISIONS D204): fills are simulated with the cost model (``execution/shadow.py``).
  ``paper`` writes to the IBKR paper account, under profile ``paper`` only. ``live-small``
  and ``live`` write to the live account, under profile ``live`` only.
* **Upgrades** are explicit owner commands and are audited, with the promotion gate's verdict on
  the level (``scoreboard/promotion.py``, MASTER_PLAN §5.19) in the audit row. ``shadow → paper``
  is allowed whatever the verdict says (paper risks no money, and the owner's order test needs
  it); a verdict not handed in is recorded as untested, never as passed. A live level needs the
  gate's passed verdict for that very level, handed in by the owner's command, and profile
  ``live``; otherwise it is refused (``promotion_gate_not_passed``).
* **Downgrades** are automatic and always allowed; they are audited too.
* The current mode is the latest audited change, else ``execution.modes.initial``. It is read
  from the store before every write, so a downgrade by another process takes effect at the next
  write; a store that cannot be read refuses the write.
* **Standing down** (:meth:`Modes.stand_down`: the hard breaker, the failed cycles) is a downgrade
  to shadow that works when the store does not: where the audit row cannot be written, the file
  ``FORCED_SHADOW`` in the data directory holds the mode at shadow, read before the store and
  counted as set when it cannot be checked. The missed audit row is written as soon as the store
  takes it (:meth:`Modes.record_forced`) and the owner's next upgrade removes the file. Its name
  is fixed in code, as the kill switch's is.
* An upgrade is refused while the broker book's hard breaker is latched (``store/breakers.py``):
  the owner resets it first (``obliskiq breakers reset``).
* **Each account has a store of its own** (:func:`wrong_store`, DECISIONS D243, D246). The live
  account's is started from the paper account's by ``obliskiq live start``, without its orders,
  positions, cash or tax lots, which would be read as the live account's; any other store is
  refused for real money, and the live account's for paper. The refusal holds here and for every
  order path (``execution/runtime.py``).
* **On the live account's store** the mode starts in shadow whatever the configuration says, the
  first level up is ``live-small``, and after a stand-down the owner may go back to the level the
  account fell from, with the gate's verdict on the way back (DECISIONS D246).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import asyncio
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final, Literal

from ..config.schema import ObliskConfig
from ..domain.orders import ExecutionMode, ModeChange, fallen_from
from ..errors import ExecutionError, ModeChangeRefusedError
from ..logging_setup import get_logger
from ..store import breakers as breaker_repo
from ..store import orders as repo
from ..store.db import Store
from ..store.live_store import live_start, recorded_mode
from ..store.worker import StoreWorker
from ..util.timeutil import utc_now, utc_stamp

log = get_logger("execution.modes")

type Profile = Literal["paper", "live"]

#: The profile each writing mode requires.
_PROFILE_FOR: dict[ExecutionMode, Profile] = {
    ExecutionMode.PAPER: "paper",
    ExecutionMode.LIVE_SMALL: "live",
    ExecutionMode.LIVE: "live",
}

PROMOTION_UNTESTED = "promotion criteria untested (no verdict of the promotion gate was given)"


@dataclass(frozen=True, slots=True)
class PromotionCheck:
    """The promotion gate's verdict on an upgrade to ``target``, as the owner's command hands it
    in (the gate reads the scoreboard, which the order path never imports)."""

    target: ExecutionMode
    passed: bool
    summary: str


#: How the audit row of a stand-down the store could not take at the time begins.
RECORDED_LATE: Final = "recorded late, the store could not take it then"
#: The file that holds the mode at shadow when the store could not record a stand-down. Fixed,
#: so it is read without configuration.
FORCED_SHADOW_FILE: Final = "FORCED_SHADOW"


def forced_shadow_path(data_dir: Path) -> Path:
    return data_dir / FORCED_SHADOW_FILE


def forced_shadow_on(data_dir: Path) -> bool:
    """Whether the file holds the mode at shadow; a file that cannot be checked counts as set
    (the entry itself is ``lstat``-ed, as the kill switch's is)."""
    try:
        forced_shadow_path(data_dir).lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def _set_forced_shadow(data_dir: Path, *, actor: str, reason: str, at: datetime) -> None:
    path = forced_shadow_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_name(f".{FORCED_SHADOW_FILE}.tmp")
    staging.write_text(
        json.dumps({"at": utc_stamp(at), "actor": actor, "reason": reason}) + "\n",
        encoding="utf-8",
    )
    staging.replace(path)


def _forced_shadow_note(data_dir: Path) -> str:
    """What the file says of the stand-down it holds, for the audit row written late."""
    try:
        note = json.loads(forced_shadow_path(data_dir).read_text(encoding="utf-8"))
        return f"{note['actor']} at {note['at']}: {note['reason']}"
    except OSError, ValueError, KeyError, TypeError:
        return "the file cannot be read"


@dataclass(frozen=True, slots=True)
class StandDown:
    """A stand-down to shadow: the audited change (``None``: the mode was already shadow, or the
    store could not record it) and whether the file holds it."""

    change: ModeChange | None
    by_file: bool


def write_refusal(
    mode: ExecutionMode, profile: Profile | None, *, protective: bool = False
) -> str | None:
    """Why ``mode`` under ``profile`` may not place or modify an order; ``None`` if it may.
    ``protective``: a protective stop selling a position the broker holds, which shadow mode
    still keeps under the profile's account (DECISIONS D204); the account guard still applies."""
    if mode is ExecutionMode.SHADOW:
        if not protective:
            return "shadow mode sends no order to the broker"
        if profile is None:
            return "shadow mode keeps the broker's stops only under a broker profile"
        return None
    required = _PROFILE_FOR[mode]
    if profile != required:
        return f"mode {mode.value} writes only under profile {required} (profile is {profile})"
    return None


def wrong_store(store: Store, profile: Profile) -> str | None:
    """Why ``store`` is not ``profile``'s account's own; ``None`` when it is."""
    started = live_start(store)
    if profile == "paper":
        if started is None:
            return None
        return (
            "live_store: this store was started for the live account on "
            f"{started.started_at.date().isoformat()}; the paper account keeps its own "
            "(OBLISK_DATA_DIR on its directory)"
        )
    orders = repo.paper_account_orders(store)
    if orders:
        return (
            f"paper_store: this store holds {orders} orders of a paper account, whose positions, "
            "cash and tax lots would be taken for the live account's; real money needs a store of "
            "its own (obliskiq live start)"
        )
    if started is None:
        return (
            "not_a_live_store: this store was not started for the live account, so it lacks the "
            "paper account's record (obliskiq live start, run on the paper account's)"
        )
    return None


def _one_level_up(to: ExecutionMode, current: ExecutionMode, changes: Sequence[ModeChange]) -> bool:
    """Whether the live account may go from ``current`` to ``to``: from shadow to the first level
    or to the one it stood down from, and from the first level to the second."""
    if current is ExecutionMode.SHADOW:
        return to in (ExecutionMode.LIVE_SMALL, fallen_from(changes))
    return current is ExecutionMode.LIVE_SMALL and to is ExecutionMode.LIVE


def crosses_modes(
    intent_mode: ExecutionMode, mode: ExecutionMode, *, protective: bool, adds_risk: bool
) -> bool:
    """Whether an intent made in ``intent_mode`` may not be written in ``mode``. A protective
    stop crosses to or from shadow (a stop placed in paper is still kept after a stand-down), and
    an order that adds no risk crosses between the two levels of the live account, whose book is
    one: its stops and exits go on after either change of level. A buy made for another level
    does not, and nothing crosses between paper and live."""
    if intent_mode is mode:
        return False
    if protective and ExecutionMode.SHADOW in (intent_mode, mode):
        return False
    return adds_risk or not mode.shares_book(intent_mode)


class Modes:
    """The current mode, its audited changes, and what it permits."""

    def __init__(
        self,
        worker: StoreWorker,
        settings: ObliskConfig,
        *,
        profile: Profile | None,
        data_dir: Path | None = None,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._worker = worker
        self._initial = settings.execution.modes.initial
        self._profile = profile
        self._data_dir = data_dir
        self._now = now

    @property
    def profile(self) -> Profile | None:
        return self._profile

    async def _forced(self) -> bool:
        if self._data_dir is None:
            return False
        return await asyncio.to_thread(forced_shadow_on, self._data_dir)

    async def _recorded(self) -> ExecutionMode:
        return await self._worker.run(recorded_mode, self._initial)

    async def current(self) -> ExecutionMode:
        """Shadow while the file holds it there, whatever the store says or fails to say; else
        the latest audited change."""
        if await self._forced():
            return ExecutionMode.SHADOW
        return await self._recorded()

    async def upgrade(
        self,
        to: ExecutionMode,
        *,
        actor: str,
        reason: str,
        promotion: PromotionCheck | None = None,
    ) -> ModeChange:
        """An owner's explicit upgrade, with the promotion gate's verdict on ``to``; refused when
        the rules do not allow it."""
        current = await self.current()
        if to.rank <= current.rank:
            raise ModeChangeRefusedError(f"{to.value} is not above the current {current.value}")
        if promotion is not None and promotion.target is not to:
            raise ModeChangeRefusedError(
                f"the promotion verdict is on {promotion.target.value}, not {to.value}"
            )
        if to.real_money and (promotion is None or not promotion.passed):
            raise ModeChangeRefusedError(
                f"promotion_gate_not_passed: {to.value} needs the promotion gate's passed "
                "verdict and an owner command"
                + ("" if promotion is None else f" ({promotion.summary})")
            )
        refusal = write_refusal(to, self._profile)
        if refusal is None and self._profile is not None:
            refusal = await self._worker.run(wrong_store, self._profile)
        if refusal is not None:
            raise ModeChangeRefusedError(refusal)
        await self.record_forced(actor=actor)
        if to.real_money and not _one_level_up(
            to, current, await self._worker.run(repo.mode_changes)
        ):
            raise ModeChangeRefusedError(
                f"promotion_gate_not_passed: {to.value} is not the level above {current.value}, "
                "nor the one a stand-down left; the ladder is climbed one level at a time"
            )
        latched = await self._worker.run(breaker_repo.tripped, "broker")
        if latched is not None:
            raise ModeChangeRefusedError(
                f"the hard breaker tripped at {latched.at.isoformat()} ({latched.detail}); "
                "reset it first with `obliskiq breakers reset`"
            )
        await self._release_forced()
        change = ModeChange(
            at=self._now(),
            from_mode=current,
            to_mode=to,
            direction="upgrade",
            actor=actor,
            reason=f"{reason}; "
            + (PROMOTION_UNTESTED if promotion is None else f"promotion gate: {promotion.summary}"),
        )
        await self._worker.run(repo.record_mode_change, change)
        return change

    async def record_forced(self, *, actor: str) -> ModeChange | None:
        """Give the stand-down the file holds the audit row the store could not take then, dated
        now; ``None`` when there is nothing to record. The file stays and goes on holding the
        mode. From that row the gate counts the days in shadow, so the service tries at every
        heartbeat."""
        data_dir = self._data_dir
        if data_dir is None or not await self._forced():
            return None
        recorded = await self._recorded()
        if recorded is ExecutionMode.SHADOW:
            return None
        note = await asyncio.to_thread(_forced_shadow_note, data_dir)
        change = ModeChange(
            at=self._now(),
            from_mode=recorded,
            to_mode=ExecutionMode.SHADOW,
            direction="downgrade",
            actor=actor,
            reason=f"{RECORDED_LATE} ({note})",
        )
        await self._worker.run(repo.record_mode_change, change)
        return change

    async def _release_forced(self) -> None:
        """Remove the file that holds the mode at shadow, its stand-down recorded."""
        data_dir = self._data_dir
        if data_dir is None or not await self._forced():
            return
        await asyncio.to_thread(forced_shadow_path(data_dir).unlink, missing_ok=True)
        if await self._forced():
            raise ModeChangeRefusedError(f"the file {FORCED_SHADOW_FILE} cannot be removed")

    async def downgrade(self, to: ExecutionMode, *, actor: str, reason: str) -> ModeChange | None:
        """Lower the mode; ``None`` when it is already at or below ``to``."""
        current = await self.current()
        if to.rank >= current.rank:
            return None
        change = ModeChange(
            at=self._now(),
            from_mode=current,
            to_mode=to,
            direction="downgrade",
            actor=actor,
            reason=reason,
        )
        await self._worker.run(repo.record_mode_change, change)
        return change

    async def stand_down(self, *, actor: str, reason: str) -> StandDown:
        """Shadow, whatever is failing: the audited downgrade, and where the store cannot record
        it the file that holds the mode at shadow. Raises only when neither can be written."""
        try:
            return StandDown(
                await self.downgrade(ExecutionMode.SHADOW, actor=actor, reason=reason), False
            )
        except Exception as exc:
            log.warning(
                "the stand-down cannot be recorded in the store; the file holds it",
                extra={"error": type(exc).__name__},
            )
            if self._data_dir is None:
                raise
            try:
                await asyncio.to_thread(
                    _set_forced_shadow, self._data_dir, actor=actor, reason=reason, at=self._now()
                )
            except OSError as failed:
                raise ExecutionError(
                    f"the stand-down to shadow could not be recorded: the store "
                    f"({type(exc).__name__}) and the file ({failed}) both failed"
                ) from exc
            return StandDown(None, True)
