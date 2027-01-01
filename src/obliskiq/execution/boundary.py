"""The broker-write boundary: the one place an intent becomes a broker write.

Before a placement or a modify, and again immediately before it is sent (the order client's last
check, after the cOID lookup):

1. **Mode.** The current mode, read from the store, must be the intent's (``modes.crosses_modes``
   says what else may cross) and permit writes under this profile (``shadow`` never does;
   ``paper`` needs profile ``paper``; the live levels, reached only through the promotion gate
   and an owner command, profile ``live``), and the account guard must run under the same
   profile. A mode that cannot be read refuses. An expired intent is never sent or confirmed,
   and a modify must name an order placed for it.
2. **Paper guard.** Under profile ``paper`` the account must carry a paper prefix.
3. **Kill switch**, for an order that adds risk (I3, I4): ON refuses it. Every order adds risk
   except a sell the gate cleared as reducing it (the clearance model refuses that effect on a
   buy or a conversion), so with the switch ON a reducing sell still passes.
4. **Loss brake** (``brake.py``), for the same orders, by the gate's own rule: a brake that
   trips between the clearance and the send refuses the buy (DECISIONS D243).
5. **Clearance (I1).** Spent by the order client in the store, bound to this intent, action,
   broker order and terms, before anything is sent.

``cancel`` needs no clearance and is allowed in every mode, with the kill switch on or off: only
the paper guard applies. Every outcome is written to the intent's history; a declined warning, an
unknown outcome and a refused cOID alert the owner. Refusals carry a reason code
(``WriteRefusedError.code``).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from functools import partial
from uuid import UUID

from ..config.schema import ObliskConfig
from ..domain.orders import (
    BrokerOrder,
    IntentRole,
    IntentState,
    OrderIntent,
    OrderSide,
    OrderTerms,
    PretradeClearance,
    RiskEffect,
)
from ..errors import WriteRefusedError
from ..ibkr.errors import AccountGuardError, IbkrError
from ..ibkr.guard import AccountGuard
from ..ibkr.order_decode import CancelAnswer
from ..ibkr.orders import (
    CANCELLED_STATUS,
    FILLED_STATUS,
    INACTIVE_STATUS,
    OrderClient,
    PlacementResult,
    PlacementStatus,
)
from ..logging_setup import get_logger
from ..store import orders as repo
from ..store.orders import StoredIntent
from ..store.worker import StoreWorker
from ..util.timeutil import utc_now
from .brake import BuyBrake, held_by
from .killswitch import KillSwitch
from .modes import Modes, crosses_modes, write_refusal
from .replies import ReplyPolicy
from .state import BROKER_STATES, IntentBook, can_transition

log = get_logger("execution.boundary")

#: The status recorded for an order the broker took without saying its status.
UNREPORTED_STATUS = "unreported"


class OrderAlertKind(StrEnum):
    WARNING_DECLINED = "warning_declined"
    OUTCOME_UNKNOWN = "outcome_unknown"
    DUPLICATE_COID = "duplicate_coid"
    #: An option close the gate refused for want of a real-time quote (it may be exercised).
    OPTION_CLOSE_BLOCKED = "option_close_blocked"
    #: A protective stop cut for an exit could not be restored (I5).
    RESTORE_FAILED = "restore_failed"
    #: A position's protective stop was missing or short at a heartbeat (re-placed, or not).
    STOP_MISSING = "stop_missing"
    #: A triggered stop that a gap left unfilled cannot be repriced further.
    STOP_GAPPED = "stop_gapped"
    #: A currency conversion that funds a trade failed; the trade was not placed.
    CONVERSION_FAILED = "conversion_failed"
    #: Reconciliation found drift or could not read the broker: new risk is frozen.
    RECONCILIATION_DRIFT = "reconciliation_drift"
    #: A buy the loss brake cancels could not be cancelled: it may still fill.
    CANCEL_FAILED = "cancel_failed"
    #: The managed book's own cash is negative: it bought with cash that is not its own.
    BOOK_CASH_NEGATIVE = "book_cash_negative"
    #: An intent that may be at the broker could not be resolved after a restart.
    RESUME_UNRESOLVED = "resume_unresolved"


@dataclass(frozen=True, slots=True)
class OrderAlert:
    """Something the owner must hear about an order (``intent_id`` ``None``: about the account).
    ``case`` (the situation within the kind) and ``conid`` (the security, where the alert is about
    one) serve the owner's wording alone."""

    kind: OrderAlertKind
    intent_id: UUID | None
    detail: str
    at: datetime
    case: str = ""
    conid: int | None = None


type OrderAlertHook = Callable[[OrderAlert], None]


def raise_alert(hook: OrderAlertHook | None, alert: OrderAlert) -> None:
    """Log ``alert`` and hand it to ``hook``; a failing hook is logged, never raised."""
    log.warning(
        "order alert",
        extra={"kind": alert.kind.value, "intent": str(alert.intent_id), "detail": alert.detail},
    )
    if hook is None:
        return
    try:
        hook(alert)
    except Exception:
        log.exception("the order alert hook failed")


def state_for(order: BrokerOrder) -> IntentState:
    """The intent state a broker report stands for. Anything not final is still working; an
    inactive order is ended as cancelled, its fills kept (DECISIONS D203)."""
    status = order.status.strip().lower()
    if status == FILLED_STATUS:
        return IntentState.FILLED
    if status in (CANCELLED_STATUS, INACTIVE_STATUS):
        return IntentState.CANCELLED
    if (order.filled_quantity or Decimal(0)) > 0:
        return IntentState.PARTIALLY_FILLED
    return IntentState.WORKING


def adds_risk(clearance: PretradeClearance) -> bool:
    """Whether the cleared order adds risk: all but a sell the gate cleared as reducing it."""
    return clearance.effect is not RiskEffect.REDUCES


def keeps_a_stop(intent: OrderIntent, adds_risk: bool) -> bool:
    """A protective stop that sells and adds no risk: the one write shadow mode still sends."""
    return intent.role is IntentRole.PROTECTIVE and intent.side is OrderSide.SELL and not adds_risk


class WriteBoundary:
    """Places, modifies and cancels orders for stored intents, and records what happened."""

    def __init__(
        self,
        settings: ObliskConfig,
        *,
        client: OrderClient,
        book: IntentBook,
        worker: StoreWorker,
        modes: Modes,
        kill_switch: KillSwitch,
        brake: BuyBrake,
        guard: AccountGuard,
        replies: ReplyPolicy,
        alert: OrderAlertHook | None = None,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._pairs = settings.execution.currency.pairs
        self._base = settings.account.base_currency
        self._client = client
        self._book = book
        self._worker = worker
        self._modes = modes
        self._kill = kill_switch
        self._brake = brake
        self._guard = guard
        self._replies = replies
        self._alert = alert
        self._now = now

    # ── the checks ──

    def _paper_guard(self) -> None:
        """Profile paper ⇒ a paper-prefix account: the one check a cancel needs."""
        try:
            self._guard.check_prefix()
        except AccountGuardError as exc:
            raise WriteRefusedError("paper_guard", str(exc)) from None

    async def check_write(
        self, intent: OrderIntent, *, adds_risk: bool, owner_test: bool = False
    ) -> None:
        """Expiry, mode (the intent's, permitted under this profile), paper guard and, for an
        order that adds risk, the kill switch and the loss brake (``execution/brake.py``), read
        again here because either may have been set since the gate cleared the order.
        ``owner_test``: the owner's connectivity test on paper, which the brake does not hold."""
        protective = keeps_a_stop(intent, adds_risk)
        if self._now() >= intent.expires_at:
            raise WriteRefusedError("intent_expired", "the intent has expired")
        try:
            mode = await self._modes.current()
        except Exception as exc:
            raise WriteRefusedError(
                "mode_unreadable", f"the current mode cannot be read ({type(exc).__name__})"
            ) from None
        refusal = write_refusal(mode, self._modes.profile, protective=protective)
        if refusal is not None:
            raise WriteRefusedError("mode_forbids_write", refusal)
        if crosses_modes(intent.mode, mode, protective=protective, adds_risk=adds_risk):
            raise WriteRefusedError(
                "intent_mode",
                f"the intent was made for {intent.mode.value}; the mode is {mode.value}",
            )
        if self._modes.profile != self._guard.profile:
            raise WriteRefusedError(
                "profile_mismatch",
                f"the modes run under profile {self._modes.profile}, the account guard under "
                f"{self._guard.profile}",
            )
        self._paper_guard()
        if not adds_risk:
            return
        if await self._kill.is_on():
            raise WriteRefusedError("kill_switch_on", "the kill switch blocks orders that add risk")
        if owner_test:
            return
        verdict = await self._brake.verdict(intent.mode)
        held = held_by(verdict, intent, pairs=self._pairs, base=self._base)
        if held is not None:
            raise WriteRefusedError("loss_brake", held)

    # ── writes ──

    async def place(self, intent_id: UUID, clearance: PretradeClearance) -> PlacementResult:
        """Place a staged intent (or retry a submitted one, after its cOID is looked up)."""
        stored = await self._book.get(intent_id)
        intent = stored.intent
        if clearance.intent_id != intent_id:
            raise WriteRefusedError("clearance_mismatch", "the clearance is for another intent")
        if intent.state not in (IntentState.STAGED, IntentState.SUBMITTED):
            raise WriteRefusedError(
                "intent_state", f"an intent in state {intent.state.value} is not placed"
            )
        first_attempt = intent.state is IntentState.STAGED
        if self._now() >= intent.expires_at:
            if first_attempt:
                await self._book.advance(intent_id, IntentState.EXPIRED, "expired before sending")
            raise WriteRefusedError("intent_expired", "the intent expired before it was sent")
        check = partial(
            self.check_write,
            intent,
            adds_risk=adds_risk(clearance),
            owner_test=clearance.owner_test,
        )
        await check()
        if first_attempt:
            await self._book.advance(intent_id, IntentState.SUBMITTED, "sending to the broker")
        try:
            result = await self._client.place_idempotent(
                coid=stored.coid,
                terms=intent.terms,
                clearance=clearance,
                decide=self._replies.decider(clearance, self._now),
                last_check=check,
            )
        except WriteRefusedError as exc:
            if first_attempt:
                state = (
                    IntentState.EXPIRED if exc.code == "intent_expired" else IntentState.REJECTED
                )
                await self._book.advance(intent_id, state, f"refused: {exc}")
            else:
                await self._book.fact(intent_id, f"retry refused before sending: {exc}")
            raise
        except IbkrError as exc:
            await self._book.fact(
                intent_id, f"not sent: the broker could not be read ({type(exc).__name__})"
            )
            raise
        await self._settle_placement(stored, result)
        return result

    async def modify(
        self,
        intent_id: UUID,
        *,
        order_id: str,
        terms: OrderTerms,
        clearance: PretradeClearance,
    ) -> PlacementResult:
        """Change a working order to ``terms``: same instrument, side and kind of sizing."""
        stored = await self._book.get(intent_id)
        intent = stored.intent
        if clearance.intent_id != intent_id:
            raise WriteRefusedError("clearance_mismatch", "the clearance is for another intent")
        if intent.state not in BROKER_STATES:
            raise WriteRefusedError(
                "intent_state", f"an intent in state {intent.state.value} has no order to modify"
            )
        if (terms.conid, terms.side, terms.conversion, terms.quantity is None) != (
            intent.conid,
            intent.side,
            intent.terms.conversion,
            intent.terms.quantity is None,
        ):
            raise WriteRefusedError(
                "modify_changes_order", "a modify keeps the instrument, the side and the kind"
            )
        if await self._worker.run(repo.intent_for_order, order_id) != intent_id:
            raise WriteRefusedError(
                "order_not_intents", f"order {order_id} was not placed for this intent"
            )
        check = partial(
            self.check_write,
            intent,
            adds_risk=adds_risk(clearance),
            owner_test=clearance.owner_test,
        )
        await check()
        try:
            result = await self._client.modify(
                order_id=order_id,
                coid=stored.coid,
                terms=terms,
                clearance=clearance,
                decide=self._replies.decider(clearance, self._now),
                last_check=check,
            )
        except WriteRefusedError as exc:
            await self._book.fact(intent_id, f"modify refused: {exc}")
            raise
        await self._record_replies(intent_id, result)
        if result.status is PlacementStatus.PLACED:
            await self._book.fact(intent_id, f"modified order {order_id}", terms=terms)
        else:
            await self._book.fact(
                intent_id, f"modify not applied ({result.status.value}): {result.detail}"
            )
            self._alert_for(intent_id, result)
        return result

    async def cancel(self, order_id: str) -> CancelAnswer:
        """Cancel one order: no clearance, any mode, the kill switch on or off; the paper guard
        alone applies. The order is then read back, so a cancel that lost a race to a fill
        records the fill."""
        self._paper_guard()
        answer = await self._client.cancel(order_id)
        try:
            await self.sync_order(order_id)
        except Exception as exc:  # the cancel was sent; a failed read-back must not hide it
            log.warning(
                "the order could not be read back after a cancel",
                extra={"order_id": order_id, "error": type(exc).__name__},
            )
        return answer

    async def sync_order(self, order_id: str) -> BrokerOrder:
        """Read one order's status from the broker and bring its intent up to date."""
        order = await self._client.status(order_id)
        await self.record_orders([order])
        return order

    async def record_orders(self, orders: Sequence[BrokerOrder]) -> None:
        """Record what the broker reports of these orders and bring their intents up to date."""
        await self._worker.run(repo.upsert_broker_orders, list(orders))
        for order in orders:
            intent_id = await self._worker.run(repo.intent_for_order, order.order_id)
            if intent_id is not None:
                await self._move(intent_id, state_for(order), f"broker status {order.status}")

    # ── recording ──

    async def _move(self, intent_id: UUID, target: IntentState, detail: str) -> None:
        """Advance the intent to ``target`` when that is a legal move; a stale or repeated
        report changes nothing."""
        current = (await self._book.get(intent_id)).intent.state
        if current is target:
            return
        if not can_transition(current, target):
            # A declined or refused order IBKR still lists as cancelled or inactive agrees with
            # the intent's end: only a disagreement is worth a warning.
            ended = current in (IntentState.REJECTED, IntentState.EXPIRED)
            level = logging.DEBUG if ended and target is IntentState.CANCELLED else logging.WARNING
            log.log(
                level,
                "a broker report the intent cannot follow",
                extra={"intent": str(intent_id), "from": current.value, "to": target.value},
            )
            return
        await self._book.advance(intent_id, target, detail)

    async def _record_replies(self, intent_id: UUID, result: PlacementResult) -> None:
        for reply in result.replies:
            verdict = "confirmed" if reply.confirmed else "declined"
            ids = ", ".join(reply.message_ids) or "no message id"
            said = f"; IBKR: {reply.text!r}" if reply.text else ""
            await self._book.fact(intent_id, f"warning ({ids}) {verdict}: {reply.reason}{said}")

    def _alert_for(self, intent_id: UUID, result: PlacementResult) -> None:
        kinds = {
            PlacementStatus.DECLINED: OrderAlertKind.WARNING_DECLINED,
            PlacementStatus.UNKNOWN: OrderAlertKind.OUTCOME_UNKNOWN,
            PlacementStatus.DUPLICATE: OrderAlertKind.DUPLICATE_COID,
        }
        kind = kinds.get(result.status)
        if kind is None:
            return
        case = ""
        if result.status is PlacementStatus.DECLINED:
            if not result.cleanup_verified:
                case = "unverified"
            elif self._replies.wants_market_data(result.replies[-1].message_ids):
                case = "late_quote"
        alert = OrderAlert(
            kind=kind, intent_id=intent_id, detail=result.detail, at=self._now(), case=case
        )
        raise_alert(self._alert, alert)

    async def _settle_placement(self, stored: StoredIntent, result: PlacementResult) -> None:
        intent = stored.intent
        intent_id = intent.intent_id
        await self._record_replies(intent_id, result)
        status = result.status
        if status is PlacementStatus.PLACED and result.order_id is not None:
            order = BrokerOrder(
                order_id=result.order_id,
                coid=stored.coid,
                conid=intent.conid,
                side=intent.side,
                sec_type=None,
                order_type=None,
                status=result.order_status or UNREPORTED_STATUS,
                total_quantity=intent.terms.quantity,
                filled_quantity=None,
                remaining_quantity=None,
                average_price=None,
                tif=intent.terms.tif.value,
                observed_at=self._now(),
            )
            await self._worker.run(repo.upsert_broker_orders, [order])
            await self._move(intent_id, state_for(order), f"placed as order {order.order_id}")
            return
        if status is PlacementStatus.ALREADY_PLACED and result.lookup is not None:
            lookup = result.lookup
            await self._worker.run(repo.upsert_broker_orders, list(lookup.orders))
            await self._worker.run(repo.upsert_fills, list(lookup.fills), at=self._now())
            target = self._state_from_lookup(intent.terms, result)
            await self._move(intent_id, target, "found at the broker under its cOID")
            return
        if status is PlacementStatus.REJECTED or (
            status is PlacementStatus.DECLINED and result.cleanup_verified
        ):
            await self._book.advance(
                intent_id, IntentState.REJECTED, f"{status.value}: {result.detail}"
            )
        else:
            # Duplicate, not sent, unknown, or declined with an order perhaps still listed: the
            # intent stays submitted, its cOID to be looked up.
            await self._book.fact(intent_id, f"{status.value}: {result.detail}")
        self._alert_for(intent_id, result)

    @staticmethod
    def _state_from_lookup(terms: OrderTerms, result: PlacementResult) -> IntentState:
        lookup = result.lookup
        if lookup is not None and lookup.orders:
            return state_for(lookup.orders[0])
        filled = sum((fill.quantity for fill in lookup.fills), Decimal(0)) if lookup else Decimal(0)
        if terms.quantity is not None and filled >= terms.quantity:
            return IntentState.FILLED
        return IntentState.PARTIALLY_FILLED
