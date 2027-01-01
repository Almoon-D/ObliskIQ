"""The executor (MASTER_PLAN §5.12): an intent becomes a filled, protected, reconciled position.

Each :meth:`Executor.cycle`:

1. **Sync.** The live orders and the trades are read; each order's intent and each fill recorded.
2. **Settle exits** (I5): stops cut for an exit that ended unfilled are restored
   (``ExitCoordinator.settle``; a ``restore_failed`` one is tried again).
3. **Expire.** An intent past its ``expires_at`` ends: one not yet sent expires; a working order is
   cancelled first, and one whose answer was lost ends only on a list of orders read whole. A
   protective stop is left resting: it protects the position, and its intent only governs its
   modifies. An order still working past the grace period although its intent ended is cancelled.
4. **Follow fills.** A new holding is assigned to the sleeve whose entry filled it, and an entry
   that carries a protective spec gets its stop, resized with each fill
   (``ProtectiveManager.protect``). The stop is placed on the first fill: IBKR's attached orders
   are not used (DECISIONS D99).
5. **Brake.** While a breaker of a book holds its buys (``execution/brake.py``), that book's buy
   working at the broker, and the conversion that funds one, is cancelled, whatever the mode is
   now; one waiting to fill in shadow ends. What filled before the cancel arrived is kept and
   protected. Buys not sent yet wait, unfunded, until the brake lifts or they expire. A brake
   that cannot be read holds new buys and cancels nothing. A buy or a conversion the mode of now
   would not send (the mode was lowered, or the level of the live account changed) is cancelled
   likewise. A cancel that fails alerts and is tried again by the next cycle. Sells and stops are
   never touched (DECISIONS D211, D252).
6. **Reprice or cancel.** A working entry or exit at a patient limit is repriced toward the touch
   every ``pricing.reprice_interval_minutes``, each a modify the gate clears for its new terms;
   after the last reprice, or when its venue's window ends before the next reprice would, it is
   cancelled (a cancelled exit's stops are restored in the same regular session, I5) and
   retried at the next tradable window by a successor intent priced afresh, for what the first
   left, never above the entry's price cap (D228). An entry's reprice is
   refused while the kill switch is on; a stop is never touched here. In shadow mode an unfilled
   simulated order is repriced on the same clock (its terms change; nothing is sent) and given up
   the same way (DECISIONS D103).
7. **Place.** Proposed intents that need no approval are approved and approved ones staged (one
   that adds risk waits while reconciliation freezes new risk). Staged buys in a foreign currency
   are funded first (``CurrencyManager.fund``): a buy whose conversion has not filled is not
   placed, and one made for another level is neither funded nor placed. Each is cleared and placed
   — an exit through ``ExitCoordinator.place_exit`` — or, in shadow mode, checked
   (``PretradeGate.check(simulated=True)``) and filled by ``ShadowFiller``.
   A refusal that may pass later leaves the intent staged until it expires; any other rejects
   it. A submitted intent whose outcome is unknown is placed again once the grace period has
   passed, its cOID looked up first. An exit that never arrived and cannot be sent now is ended,
   so the stop cut for it comes back, and retried at the next window (DECISIONS D252).
8. **Protect.** The stop check (``ProtectiveManager.verify``) and the gap repricing.
9. **Repatriate** foreign cash above its buffer.
10. **Reconcile** (``Reconciler.run``): drift freezes new risk.

:meth:`Executor.resume` runs once after a restart: every intent that may be at the broker is looked
up by its cOID; one found is followed, one not found is placed again by the next cycle only once
the grace period has passed, the lookup first. A crash after a placement never sends a second
order. One process runs the executor (DECISIONS D47).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Final, Protocol
from uuid import UUID

from ..calendars.service import Calendars
from ..config.schema import ObliskConfig
from ..domain.enums import AssetClass
from ..domain.orders import (
    ENDED_UNFILLED,
    ApprovalDecision,
    ClearanceAction,
    ExecutionMode,
    IntentRole,
    IntentState,
    LimitPrice,
    OrderIntent,
    OrderSide,
    ReconcileRun,
)
from ..domain.share_change import written_before
from ..errors import CalendarError, ObliskError
from ..ibkr.models import Algo, ContractRules
from ..ibkr.order_decode import LiveOrders
from ..ibkr.orders import Lookup, OrderClient, PlacementStatus, is_live
from ..logging_setup import get_logger
from ..store import orders as repo
from ..store.orders import StoredIntent
from ..store.share_changes import changes as share_changes
from ..store.worker import StoreWorker
from ..util.timeutil import utc_now
from .account import AccountReader
from .boundary import OrderAlert, OrderAlertHook, OrderAlertKind, WriteBoundary, raise_alert
from .brake import BrakeVerdict, BuyBrake, held_by
from .currency import ConversionOutcome, CurrencyManager
from .exits import ExitCoordinator
from .freeze import new_risk_frozen
from .instruments import InstrumentDirectory
from .intents import new_intent
from .modes import Modes, crosses_modes
from .pretrade import PretradeGate, PretradeRefusal, Reason
from .pricing import Pricer, cost_venue
from .protective import ProtectiveManager, ProtectOutcome
from .reconcile import Reconciler
from .shadow import ShadowFiller
from .state import BROKER_STATES, IntentBook

log = get_logger("execution.executor")

ZERO = Decimal(0)

#: The fact every reprice is recorded under, so the reprices done can be counted.
REPRICED = "repriced"
#: The fact an order cancelled for want of a fill carries: a successor follows at the next window.
RETRY_NEXT_WINDOW = "cancelled to retry at the next tradable window"

#: What a cycle says of an order that adds risk while reconciliation freezes it.
FROZEN_DETAIL = "reconciliation freezes new risk"

#: Refusals no later moment can lift: the intent is rejected. Any other leaves it staged.
PERMANENT_REFUSALS: Final = frozenset(
    {
        Reason.INTENT_UNKNOWN,
        Reason.INTENT_STATE,
        Reason.INTENT_EXPIRED,
        Reason.SHARES_CHANGED,
        Reason.TERMS_MISMATCH,
        Reason.CONVERSION_PAIR,
        Reason.PAPER_GUARD,
        Reason.PROFILE_MISMATCH,
        Reason.INSTRUMENT_UNKNOWN,
        Reason.PROHIBITED_PRODUCT,
        Reason.INELIGIBLE,
        Reason.MANDATORY_CLOSE,
        Reason.OPTION_EXPIRED,
        Reason.PROTECTIVE_SPEC,
        Reason.HOLDING_UNMANAGED,
        Reason.HOLDING_OTHER_SLEEVE,
        Reason.WRITTEN_OPTION,
        Reason.ORDER_NOTIONAL_CAP,
        Reason.PRICE_CAP,
    }
)

#: Roles whose intents their own managers place: the executor never stages or places them.
_MANAGED_ROLES = frozenset({IntentRole.PROTECTIVE, IntentRole.CONVERSION})


class ContractReader(Protocol):
    """A contract's trading rules and the algos IBKR offers on it."""

    async def rules(
        self, conid: int, *, exchange: str | None = None, is_buy: bool = True
    ) -> ContractRules: ...

    async def algos(self, conid: int) -> tuple[Algo, ...]: ...


@dataclass(frozen=True, slots=True)
class Step:
    """What a cycle did with one intent."""

    intent_id: UUID
    action: str
    detail: str


@dataclass
class CycleReport:
    """One cycle: what it did with each intent, the stops, the conversions and the
    reconciliation it ended with."""

    steps: list[Step] = field(default_factory=list)
    protective: list[ProtectOutcome] = field(default_factory=list)
    conversions: list[ConversionOutcome] = field(default_factory=list)
    reconcile: ReconcileRun | None = None

    def add(self, intent_id: UUID, action: str, detail: str) -> None:
        self.steps.append(Step(intent_id, action, detail))


def adds_risk(intent: OrderIntent) -> bool:
    """Every buy and conversion adds risk; a sell reduces it (the gate decides it exactly)."""
    return intent.side is OrderSide.BUY or intent.terms.conversion


class Executor:
    """Runs intents through funding, pricing, placement, protection and reconciliation."""

    def __init__(
        self,
        settings: ObliskConfig,
        *,
        orders: OrderClient,
        gate: PretradeGate,
        boundary: WriteBoundary,
        book: IntentBook,
        worker: StoreWorker,
        reader: AccountReader,
        contracts: ContractReader,
        directory: InstrumentDirectory,
        calendars: Calendars,
        modes: Modes,
        coordinator: ExitCoordinator,
        currency: CurrencyManager,
        pricer: Pricer,
        protective: ProtectiveManager,
        reconciler: Reconciler,
        shadow: ShadowFiller,
        brake: BuyBrake,
        alert: OrderAlertHook | None = None,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._settings = settings
        self._orders = orders
        self._gate = gate
        self._boundary = boundary
        self._book = book
        self._worker = worker
        self._reader = reader
        self._contracts = contracts
        self._directory = directory
        self._calendars = calendars
        self._modes = modes
        self._coordinator = coordinator
        self._currency = currency
        self._pricer = pricer
        self._protective = protective
        self._reconciler = reconciler
        self._shadow = shadow
        self._brake = brake
        self._pairs = tuple(settings.execution.currency.pairs)
        self._base = settings.account.base_currency
        #: The brake's verdict on each mode's book in this cycle, and the buys it halted.
        self._verdicts: dict[ExecutionMode, BrakeVerdict] = {}
        self._halted: set[UUID] = set()
        self._alert = alert
        self._now = now
        self._held = frozenset(settings.execution.approval.sleeves)
        self._grace = timedelta(seconds=settings.execution.reconcile.grace_seconds)
        #: Why each intent last waited: a wait is logged when its reason first appears.
        self._waits: dict[UUID, str] = {}
        self._reconcile_age = timedelta(seconds=settings.execution.reconcile.max_age_seconds)
        self._interval = timedelta(minutes=settings.execution.pricing.reprice_interval_minutes)
        self._since = now()

    # ── after a restart ──

    async def resume(self) -> list[Step]:
        """Look up by its cOID every intent that may be at the broker, and follow what is found."""
        steps: list[Step] = []
        stored = await self._worker.run(repo.intents_in_states, BROKER_STATES)
        for entry in stored:
            intent = entry.intent
            if intent.mode is ExecutionMode.SHADOW:
                continue
            try:
                lookup = await self._orders.find(entry.coid)
            except ObliskError as exc:
                steps.append(Step(intent.intent_id, "unresolved", f"lookup failed: {exc}"))
                self._raise(intent.intent_id, f"the lookup by cOID failed: {exc}")
                continue
            if lookup.found:
                await self._record(lookup)
                state = (await self._book.get(intent.intent_id)).intent.state
                steps.append(Step(intent.intent_id, "found", f"at the broker, {state.value}"))
            elif intent.state is IntentState.SUBMITTED:
                steps.append(
                    Step(intent.intent_id, "not found", "placed again after the grace period")
                )
            else:
                steps.append(Step(intent.intent_id, "unresolved", "not at the broker"))
                self._raise(
                    intent.intent_id,
                    f"the {intent.state.value} intent is not listed at the broker under its cOID",
                )
        return steps

    async def _record(self, lookup: Lookup) -> None:
        """Record what a lookup by cOID found at the broker."""
        await self._worker.run(repo.upsert_fills, list(lookup.fills), at=self._now())
        await self._boundary.record_orders(list(lookup.orders))

    # ── the cycle ──

    async def cycle(self) -> CycleReport:
        report = CycleReport()
        started = self._now()
        self._verdicts, self._halted = {}, set()
        live = await self._sync()
        await self._coordinator.settle()
        await self._expire(report, listed=live is not None and live.complete)
        if live is not None:
            await self._cancel_strays(live, report)
        await self._follow()
        await self._halt_buys(report)
        await self._work(report)
        await self._retry(report)
        await self._place(report)
        report.protective = await self._protective.verify()
        await self._protective.reprice_gaps()
        report.conversions += await self._currency.repatriate()
        report.reconcile = await self._reconciler.run()
        self._since = started
        return report

    async def _sync(self) -> LiveOrders | None:
        """Record the live orders and the trades; what was listed, ``None`` when unread."""
        try:
            live = await self._reader.live_orders()
            trades = await self._reader.trades()
        except ObliskError as exc:
            log.warning("the cycle's sync read failed", extra={"error": str(exc)})
            return None
        await self._worker.run(repo.upsert_fills, list(trades), at=self._now())
        await self._boundary.record_orders(list(live.orders))
        return live

    # ── expiry ──

    async def _expire(self, report: CycleReport, *, listed: bool) -> None:
        """End what is past its time. ``listed``: this cycle read every live order, so an intent
        no order is known of has none; without that read, one whose answer was lost waits."""
        now = self._now()
        before = (IntentState.PROPOSED, IntentState.APPROVED, IntentState.STAGED)
        candidates = await self._worker.run(repo.intents_in_states, (*before, *BROKER_STATES))
        changed = await self._worker.run(share_changes)
        for stored in candidates:
            intent = stored.intent
            change = written_before(intent.created_at, changed.get(intent.conid, ()))
            if intent.state in before and change is not None:
                why = f"it is of the shares before a split ({change.terms})"
                await self._book.advance(intent.intent_id, IntentState.REJECTED, why)
                report.add(intent.intent_id, "rejected", why)
                continue
            if intent.expires_at > now or intent.role is IntentRole.PROTECTIVE:
                continue
            if intent.state in before or intent.mode is ExecutionMode.SHADOW:
                await self._book.advance(intent.intent_id, IntentState.EXPIRED, "expired")
                report.add(intent.intent_id, "expired", "expired before it filled")
                continue
            known = await self._worker.run(repo.broker_orders_for_intent, intent.intent_id)
            if not known and not listed:
                report.add(intent.intent_id, "waiting", "expired; the live orders are unread")
                continue
            await self._cancel_all(stored, report, "expired")
            if (
                await self._book.get(intent.intent_id)
            ).intent.state in BROKER_STATES and not await self._live_orders_of(stored):
                await self._book.advance(
                    intent.intent_id, IntentState.EXPIRED, "expired; nothing working"
                )
                if intent.role is IntentRole.EXIT:
                    await self._coordinator.settle(intent.intent_id)

    async def _cancel_strays(self, live: LiveOrders, report: CycleReport) -> None:
        """Cancel an order still working although its intent ended: one whose answer was lost and
        that the broker listed only later. Nothing else would follow it. A protective stop is
        left: it covers its position (``ProtectiveManager``)."""
        for order in live.orders:
            owner = await self._worker.run(repo.intent_for_order, order.order_id)
            if owner is None or not is_live(order):
                continue
            stored = await self._book.get(owner)
            if (
                stored.intent.state not in ENDED_UNFILLED
                or stored.intent.role is IntentRole.PROTECTIVE
                or await self._moved_within_grace(owner)
            ):
                continue
            why = f"its intent ended as {stored.intent.state.value}"
            failed = await self._cancel_all(stored, report, why)
            if failed and await self._live_orders_of(stored):
                self._cancel_failed(
                    stored, f"an order could not be cancelled although {why}", failed
                )

    async def _moved_within_grace(self, intent_id: UUID) -> bool:
        """Whether anything was recorded of the intent within the grace period."""
        history = await self._book.history(intent_id)
        return bool(history) and self._now() - history[-1].at < self._grace

    async def _live_orders_of(self, stored: StoredIntent) -> list[str]:
        orders = await self._worker.run(repo.broker_orders_for_intent, stored.intent.intent_id)
        return [order.order_id for order in orders if is_live(order)]

    async def _cancel_all(self, stored: StoredIntent, report: CycleReport, why: str) -> list[str]:
        """Cancel the intent's working orders; the ones whose cancel failed."""
        failed: list[str] = []
        for order_id in await self._live_orders_of(stored):
            try:
                answer = await self._boundary.cancel(order_id)
            except ObliskError as exc:
                report.add(stored.intent.intent_id, "cancel failed", f"{why}: {exc}")
                failed.append(f"order {order_id}: {exc}")
                continue
            if answer.error is not None:
                failed.append(f"order {order_id}: {answer.error}")
            detail = answer.message or answer.error or "sent"
            report.add(stored.intent.intent_id, "cancelled", f"{why}: {detail}")
        if stored.intent.role is IntentRole.EXIT:
            await self._coordinator.settle(stored.intent.intent_id)
        return failed

    # ── the loss brake ──

    async def _verdict(self, mode: ExecutionMode) -> BrakeVerdict:
        """The brake's verdict on the book ``mode`` runs, read once a cycle."""
        if mode not in self._verdicts:
            self._verdicts[mode] = await self._brake.verdict(mode)
        return self._verdicts[mode]

    async def _braked(self, intent: OrderIntent) -> str | None:
        """Why the brake holds ``intent``; ``None`` when it does not."""
        verdict = await self._verdict(intent.mode)
        return held_by(verdict, intent, pairs=self._pairs, base=self._base)

    def _of_another_mode(self, intent: OrderIntent, mode: ExecutionMode | None) -> str | None:
        """Why a buy or a conversion at the broker may no longer be written: the mode changed
        since it was sent. ``None`` when it may, or when the mode cannot be read."""
        if mode is None or intent.mode is ExecutionMode.SHADOW:
            return None
        if not crosses_modes(intent.mode, mode, protective=False, adds_risk=adds_risk(intent)):
            return None
        why = f"it was sent in {intent.mode.value} and the mode is now {mode.value}"
        return held_by(BrakeVerdict(buys=why), intent, pairs=self._pairs, base=self._base)

    async def _mode(self) -> ExecutionMode | None:
        """The current mode; ``None`` when it cannot be read."""
        try:
            return await self._modes.current()
        except Exception as exc:
            log.warning("the mode cannot be read", extra={"error": str(exc)})
            return None

    async def _halt_buys(self, report: CycleReport) -> None:
        """Cancel the working buys of a book whose breaker tripped after they were sent, and those
        the current mode would no longer send."""
        mode = await self._mode()
        for stored in await self._worker.run(repo.intents_in_states, BROKER_STATES):
            intent = stored.intent
            held = await self._braked(intent)
            if held is None or not (await self._verdict(intent.mode)).cancels(intent):
                held = self._of_another_mode(intent, mode)
            if held is None:
                continue
            self._halted.add(intent.intent_id)
            if intent.mode is ExecutionMode.SHADOW:
                await self._book.advance(intent.intent_id, IntentState.CANCELLED, f"shadow: {held}")
                report.add(intent.intent_id, "cancelled in shadow", held)
                continue
            failed = await self._cancel_all(stored, report, held)
            if failed and await self._live_orders_of(stored):
                self._cancel_failed(stored, f"a buy could not be cancelled although {held}", failed)

    def _cancel_failed(self, stored: StoredIntent, why: str, failed: list[str]) -> None:
        raise_alert(
            self._alert,
            OrderAlert(
                kind=OrderAlertKind.CANCEL_FAILED,
                intent_id=stored.intent.intent_id,
                detail=f"{why}; it may still fill: " + "; ".join(failed),
                at=self._now(),
            ),
        )

    # ── fills ──

    async def _follow(self) -> None:
        """New holdings assigned to their sleeves; entries with a spec protected."""
        states = (IntentState.WORKING, IntentState.PARTIALLY_FILLED, IntentState.FILLED)
        entries = await self._worker.run(repo.intents_in_states, states)
        conids: set[int] = set()
        for stored in entries:
            intent = stored.intent
            if intent.role is not IntentRole.ENTRY or intent.mode is ExecutionMode.SHADOW:
                continue
            if intent.state is IntentState.FILLED:
                history = await self._book.history(intent.intent_id)
                if not history or history[-1].at < self._since:
                    continue  # filled before the previous cycle: followed then
            if not await self._worker.run(repo.fills_for_intent, intent.intent_id):
                continue
            await self._reconciler.register(intent.conid)
            if intent.protective is not None:
                conids.add(intent.conid)
        for conid in sorted(conids):
            await self._protective.protect(conid)

    # ── repricing ──

    async def _work(self, report: CycleReport) -> None:
        working = await self._worker.run(
            repo.intents_in_states, (IntentState.WORKING, IntentState.PARTIALLY_FILLED)
        )
        for stored in working:
            intent = stored.intent
            if (
                intent.role not in (IntentRole.ENTRY, IntentRole.EXIT)
                or intent.mode is ExecutionMode.SHADOW
                or not isinstance(intent.terms.price, LimitPrice)
                or intent.intent_id in self._halted
            ):
                continue
            await self._work_one(stored, report)
        await self._work_shadow(report)

    async def _work_shadow(self, report: CycleReport) -> None:
        """A simulated order still unfilled is repriced toward the touch on the same clock as a
        real one, then given up and retried at the next window: nothing reaches the broker, so
        each reprice only changes the terms the next simulation fills against."""
        if await self._mode() is not ExecutionMode.SHADOW:  # or unreadable: nothing is worked
            return
        submitted = await self._worker.run(repo.intents_in_states, [IntentState.SUBMITTED])
        for stored in submitted:
            intent = stored.intent
            price = intent.terms.price
            instrument = self._directory.describe(intent.conid)
            if (
                intent.mode is not ExecutionMode.SHADOW
                or intent.role not in (IntentRole.ENTRY, IntentRole.EXIT)
                or not isinstance(price, LimitPrice)
                or instrument is None
            ):
                continue
            now = self._now()
            if self._closing(intent.conid, instrument.listing_exchange, now):
                await self._give_up_shadow(stored, report, "its venue's window is ending")
                continue
            history = await self._book.history(intent.intent_id)
            # The clock runs from the last reprice or state change; the facts each simulation
            # records ("shadow: …") do not reset it.
            moves = [
                e
                for e in history
                if e.detail.startswith(REPRICED)
                or (e.from_state is not None and e.from_state is not e.to_state)
            ]
            done = sum(e.detail.startswith(REPRICED) for e in history)
            if now - (moves[-1].at if moves else intent.created_at) < self._interval:
                continue
            if done >= self._pricer.max_reprices:
                await self._give_up_shadow(stored, report, f"unfilled after {done} reprices")
                continue
            try:
                quote = await self._reader.quote(intent.conid, option=self._is_option(intent))
                rules = await self._contracts.rules(
                    intent.conid, is_buy=intent.side is OrderSide.BUY
                )
            except ObliskError as exc:
                report.add(intent.intent_id, "not repriced", f"cannot read: {exc}")
                continue
            if quote is None:
                report.add(intent.intent_id, "not repriced", "no quote")
                continue
            step = self._pricer.reprice(
                intent.side,
                price.limit,
                quote.evidence,
                sigma=quote.sigma,
                rules=rules,
                done=done,
                cap=intent.price_cap,
            )
            if step.price is None:
                report.add(intent.intent_id, "not repriced", step.detail)
                continue
            terms = intent.terms.model_copy(update={"price": step.price})
            await self._book.fact(intent.intent_id, f"{REPRICED}: {step.detail}", terms=terms)
            report.add(intent.intent_id, "repriced in shadow", step.detail)

    async def _give_up_shadow(self, stored: StoredIntent, report: CycleReport, why: str) -> None:
        intent_id = stored.intent.intent_id
        await self._book.fact(intent_id, f"{RETRY_NEXT_WINDOW}: {why}")
        await self._book.advance(intent_id, IntentState.CANCELLED, f"shadow: {why}")
        report.add(intent_id, "cancelled in shadow", why)

    async def _work_one(self, stored: StoredIntent, report: CycleReport) -> None:
        intent = stored.intent
        instrument = self._directory.describe(intent.conid)
        orders = await self._live_orders_of(stored)
        if instrument is None or not orders:
            return
        now = self._now()
        if self._closing(intent.conid, instrument.listing_exchange, now):
            # Given up before the session ends, so an exit's stop is restored in it.
            await self._give_up(stored, report, "its venue's window is ending")
            return
        history = await self._book.history(intent.intent_id)
        moves = [e for e in history if e.detail.startswith(REPRICED) or e.from_state is not None]
        last = moves[-1].at if moves else intent.created_at
        done = sum(e.detail.startswith(REPRICED) for e in history)
        if now - last < self._interval:
            return
        if done >= self._pricer.max_reprices:
            await self._give_up(stored, report, f"unfilled after {done} reprices")
            return
        await self._reprice(stored, orders[-1], done, report)

    async def _reprice(
        self, stored: StoredIntent, order_id: str, done: int, report: CycleReport
    ) -> None:
        intent = stored.intent
        price = intent.terms.price
        try:
            quote = await self._reader.quote(intent.conid, option=self._is_option(intent))
            rules = await self._contracts.rules(intent.conid, is_buy=intent.side is OrderSide.BUY)
        except ObliskError as exc:
            report.add(intent.intent_id, "not repriced", f"cannot read: {exc}")
            return
        if quote is None:
            report.add(intent.intent_id, "not repriced", "no quote")
            return
        step = self._pricer.reprice(
            intent.side,
            price.limit,
            quote.evidence,
            sigma=quote.sigma,
            rules=rules,
            done=done,
            cap=intent.price_cap,
        )
        if step.price is None:
            report.add(intent.intent_id, "not repriced", step.detail)
            return
        terms = intent.terms.model_copy(update={"price": step.price})
        clearance = await self._gate.clear(
            intent, action=ClearanceAction.MODIFY, order_id=order_id, terms=terms
        )
        if isinstance(clearance, PretradeRefusal):
            report.add(intent.intent_id, "not repriced", clearance.reason)
            return
        try:
            result = await self._boundary.modify(
                intent.intent_id, order_id=order_id, terms=terms, clearance=clearance
            )
        except ObliskError as exc:
            report.add(intent.intent_id, "not repriced", str(exc))
            return
        if result.status is PlacementStatus.PLACED:
            await self._book.fact(intent.intent_id, f"{REPRICED}: {step.detail}")
            report.add(intent.intent_id, "repriced", step.detail)
        else:
            report.add(intent.intent_id, "not repriced", f"{result.status.value}: {result.detail}")

    def _closing(self, conid: int, exchange: str, now: datetime) -> bool:
        """Whether the venue's window has ended, or ends before the next reprice would."""
        try:
            venue = self._calendars.venue_for_ibkr(exchange)
            status = self._calendars.tradability(venue, now, conid=conid)
        except CalendarError:
            return True
        if status.window is None:  # not tradable now
            return True
        return now + self._interval >= status.window.end

    async def _give_up(self, stored: StoredIntent, report: CycleReport, why: str) -> None:
        """Cancel an order that did not fill, to be retried at the next tradable window."""
        await self._book.fact(stored.intent.intent_id, f"{RETRY_NEXT_WINDOW}: {why}")
        await self._cancel_all(stored, report, why)

    def _is_option(self, intent: OrderIntent) -> bool:
        instrument = self._directory.describe(intent.conid)
        return instrument is not None and instrument.asset_class is AssetClass.OPTION

    # ── retries at the next window ──

    async def _retry(self, report: CycleReport) -> None:
        now = self._now()
        cancelled = await self._worker.run(repo.intents_in_states, [IntentState.CANCELLED])
        for stored in cancelled:
            intent = stored.intent
            if intent.expires_at <= now or intent.role not in (IntentRole.ENTRY, IntentRole.EXIT):
                continue
            history = await self._book.history(intent.intent_id)
            if not any(event.detail.startswith(RETRY_NEXT_WINDOW) for event in history):
                continue
            siblings = await self._worker.run(repo.intents_for_conid, intent.conid)
            if any(s.intent.parent_id == intent.intent_id for s in siblings):
                continue
            held = await self._braked(intent)
            if held is not None:
                report.add(intent.intent_id, "frozen", held)
                continue
            changed = (await self._worker.run(share_changes)).get(intent.conid, ())
            if written_before(intent.created_at, changed) is not None:
                continue  # its quantity and prices are of the shares before a split
            await self._successor(stored, report)

    async def _successor(self, stored: StoredIntent, report: CycleReport) -> None:
        intent = stored.intent
        instrument = self._directory.describe(intent.conid)
        quantity = intent.terms.quantity
        if instrument is None or quantity is None:
            return
        now = self._now()
        if self._closing(intent.conid, instrument.listing_exchange, now):
            return  # waits for the next window
        try:
            venue = self._calendars.venue_for_ibkr(instrument.listing_exchange)
            quote = await self._reader.quote(intent.conid, option=self._is_option(intent))
            rules = await self._contracts.rules(intent.conid, is_buy=intent.side is OrderSide.BUY)
            algos = await self._contracts.algos(intent.conid)
        except (CalendarError, ObliskError) as exc:
            report.add(intent.intent_id, "not retried", str(exc))
            return
        traded = await self._worker.run(repo.traded_quantity, intent.intent_id, stored.coid)
        remaining = quantity - traded
        if quote is None or remaining <= 0:
            return
        priced = self._pricer.initial(
            instrument,
            intent.side,
            quote.evidence,
            sigma=quote.sigma,
            rules=rules,
            algos=algos,
            venue=venue,
            cap=intent.price_cap,
        )
        if priced.price is None:
            report.add(intent.intent_id, "not retried", priced.detail)
            return
        successor = new_intent(
            self._settings,
            sleeve=intent.sleeve,
            role=intent.role,
            terms=intent.terms.model_copy(update={"quantity": remaining, "price": priced.price}),
            reason=intent.reason,
            mode=intent.mode,
            approval_required=intent.approval_required,
            created_at=now,
            expires_at=intent.expires_at,
            thesis_id=intent.thesis_id,
            parent_id=intent.intent_id,
            protective=intent.protective,
            price_cap=intent.price_cap,
        )
        await self._book.add(successor)
        decision = await self._worker.run(repo.approval_for, intent.intent_id)
        if decision is not None and decision.approved:
            await self._worker.run(
                repo.record_approval,
                ApprovalDecision(
                    intent_id=successor.intent_id,
                    approved=True,
                    actor=decision.actor,
                    reason=f"carried over from {intent.intent_id}: {decision.reason}",
                    at=now,
                ),
            )
        report.add(successor.intent_id, "retried", f"follows {intent.intent_id}: {priced.detail}")

    # ── placing ──

    async def _place(self, report: CycleReport) -> None:
        frozen = await self._stage(report)
        mode = await self._mode()
        if mode is None:  # unreadable: nothing is placed
            return
        staged = await self._worker.run(repo.intents_in_states, [IntentState.STAGED])
        staged = [s for s in staged if s.intent.role not in _MANAGED_ROLES]
        if mode is ExecutionMode.SHADOW:
            shadow = await self._worker.run(
                repo.intents_in_states, [IntentState.STAGED, IntentState.SUBMITTED]
            )
            for stored in shadow:
                if stored.intent.mode is ExecutionMode.SHADOW:
                    await self._simulate(stored, report)
            await self._retry_unknown(report, send=False)
            return
        live = [s for s in staged if s.intent.mode is not ExecutionMode.SHADOW]
        # A buy staged before a freeze, a brake or a change of level waits here: funding it would
        # send a conversion the gate refuses, or one too large for the buys that may go.
        free: list[StoredIntent] = []
        for stored in live:
            held = await self._held_back(stored.intent, frozen=frozen)
            held = held or self._of_another_mode(stored.intent, mode)
            if held is None:
                free.append(stored)
            else:
                report.add(stored.intent.intent_id, "frozen", held)
        live = free
        funding = await self._currency.fund([s.intent for s in live])
        report.conversions += funding.conversions
        for stored in live:
            intent_id = stored.intent.intent_id
            if intent_id not in funding.ready:
                self._wait(stored, funding.waiting.get(intent_id, "not funded"), report)
                continue
            await self._place_one(stored, report)
        await self._retry_unknown(report)

    async def _held_back(self, intent: OrderIntent, *, frozen: bool) -> str | None:
        """Why an intent is not staged or funded now; ``None`` when it may be."""
        if frozen and adds_risk(intent):
            return FROZEN_DETAIL
        return await self._braked(intent)

    async def _stage(self, report: CycleReport) -> bool:
        """Approve and stage; whether reconciliation freezes new risk in this cycle."""
        latest = await self._worker.run(repo.latest_reconciliation)
        frozen = new_risk_frozen(latest, now=self._now(), max_age=self._reconcile_age) is not None
        proposed = await self._worker.run(repo.intents_in_states, [IntentState.PROPOSED])
        for stored in proposed:
            intent = stored.intent
            if intent.role in _MANAGED_ROLES:
                continue
            if intent.approval_required or intent.sleeve in self._held:
                continue  # the approval queue moves it
            await self._book.advance(intent.intent_id, IntentState.APPROVED, "needs no approval")
        approved = await self._worker.run(repo.intents_in_states, [IntentState.APPROVED])
        for stored in approved:
            intent = stored.intent
            if intent.role in _MANAGED_ROLES:
                continue
            held = await self._held_back(intent, frozen=frozen)
            if held is not None:
                report.add(intent.intent_id, "frozen", held)
                continue
            await self._book.advance(intent.intent_id, IntentState.STAGED, "staged")
        return frozen

    async def _place_one(self, stored: StoredIntent, report: CycleReport) -> bool:
        """Clear and send one intent; whether anything was sent or found at the broker."""
        intent = stored.intent
        if intent.role is IntentRole.EXIT:
            result = await self._coordinator.place_exit(intent.intent_id)
            if result.refusal is not None:
                await self._refused(stored, result.refusal, report)
            else:
                report.add(
                    intent.intent_id, "placed" if result.placed else "not placed", result.detail
                )
            return result.placement is not None
        clearance = await self._gate.clear(intent)
        if isinstance(clearance, PretradeRefusal):
            await self._refused(stored, clearance, report)
            return False
        try:
            placement = await self._boundary.place(intent.intent_id, clearance)
        except ObliskError as exc:
            report.add(intent.intent_id, "not placed", str(exc))
            return False
        report.add(intent.intent_id, placement.status.value, placement.detail or "sent")
        return True

    async def _refused(
        self, stored: StoredIntent, refusal: PretradeRefusal, report: CycleReport
    ) -> None:
        intent = stored.intent
        permanent = any(Reason(code) in PERMANENT_REFUSALS for code in refusal.codes)
        current = (await self._book.get(intent.intent_id)).intent.state
        if permanent and current is IntentState.STAGED:
            await self._book.advance(intent.intent_id, IntentState.REJECTED, refusal.reason)
            report.add(intent.intent_id, "rejected", refusal.reason)
        else:
            self._wait(stored, refusal.reason, report)

    def _wait(self, stored: StoredIntent, reason: str, report: CycleReport) -> None:
        """An intent left staged: the digest stays quiet about it, the log names it and why once
        per reason, so an entry that never goes out is never silent."""
        intent = stored.intent
        report.add(intent.intent_id, "waiting", reason)
        if self._waits.get(intent.intent_id) == reason:
            return
        self._waits[intent.intent_id] = reason
        log.info(
            "an intent waits",
            extra={
                "intent_id": str(intent.intent_id),
                "conid": intent.conid,
                "side": intent.side.value,
                "reason": reason,
            },
        )

    async def _retry_unknown(self, report: CycleReport, *, send: bool = True) -> None:
        """A submitted intent the broker does not list, past the grace period: placed again with a
        fresh clearance, its cOID looked up first (the order client does it). An exit that cannot
        be sent now (``send`` false: shadow mode sends none) is recalled."""
        submitted = await self._worker.run(repo.intents_in_states, [IntentState.SUBMITTED])
        for stored in submitted:
            intent = stored.intent
            if intent.mode is ExecutionMode.SHADOW or intent.role in _MANAGED_ROLES:
                continue
            if await self._moved_within_grace(intent.intent_id):
                continue
            if send and await self._place_one(stored, report):
                continue
            if intent.role is IntentRole.EXIT:
                await self._recall(stored, report)

    async def _recall(self, stored: StoredIntent, report: CycleReport) -> None:
        """End an exit the broker never received and that cannot be sent now. While it counts as
        selling, the stop cut for it stays cut and nobody protects the position: its end restores
        the stop, and a successor follows at the next tradable window (DECISIONS D252)."""
        intent_id = stored.intent.intent_id
        try:
            lookup = await self._orders.find(stored.coid)
        except ObliskError as exc:
            report.add(intent_id, "waiting", f"not sent again, and its lookup failed: {exc}")
            return
        if lookup.found:
            await self._record(lookup)
            return
        why = "it never reached the broker and cannot be sent now"
        await self._book.fact(intent_id, f"{RETRY_NEXT_WINDOW}: {why}")
        await self._book.advance(intent_id, IntentState.CANCELLED, why)
        report.add(intent_id, "recalled", why)
        await self._coordinator.settle(intent_id)

    # ── shadow ──

    async def _simulate(self, stored: StoredIntent, report: CycleReport) -> None:
        intent = stored.intent
        refusal = await self._gate.check(intent, assume={}, simulated=True)
        if refusal is not None:
            await self._refused(stored, refusal, report)
            return
        instrument = self._directory.describe(intent.conid)
        try:
            quote = await self._reader.quote(intent.conid, option=self._is_option(intent))
            venue = None if instrument is None else cost_venue(instrument, self._calendars)
        except (CalendarError, ObliskError) as exc:
            report.add(intent.intent_id, "not simulated", str(exc))
            return
        if instrument is None or quote is None or venue is None:
            report.add(intent.intent_id, "not simulated", "no instrument or quote")
            return
        outcome = self._shadow.simulate(
            intent.terms,
            quote.evidence,
            coid=stored.coid,
            asset_class=instrument.asset_class,
            venue=venue,
            currency=instrument.currency,
            at=self._now(),
            multiplier=instrument.multiplier,
            issuer_country=instrument.issuer_country,
        )
        if intent.state is IntentState.STAGED:
            await self._book.advance(intent.intent_id, IntentState.SUBMITTED, "simulated in shadow")
        if outcome.fill is None:
            await self._book.fact(intent.intent_id, f"shadow: {outcome.reason}")
            report.add(intent.intent_id, "shadow, unfilled", outcome.reason)
            return
        await self._worker.run(repo.upsert_fills, [outcome.fill])
        await self._book.advance(intent.intent_id, IntentState.FILLED, outcome.reason)
        report.add(
            intent.intent_id, "shadow fill", f"{outcome.fill.quantity} at {outcome.fill.price}"
        )

    # ── alerts ──

    def _raise(self, intent_id: UUID | None, detail: str) -> None:
        raise_alert(
            self._alert,
            OrderAlert(
                kind=OrderAlertKind.RESUME_UNRESOLVED,
                intent_id=intent_id,
                detail=detail,
                at=self._now(),
            ),
        )
