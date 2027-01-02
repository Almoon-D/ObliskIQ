"""Reconciliation: the broker's orders, trades, positions and cash per currency against the store
(MASTER_PLAN §5.12).

A run reads the broker whole — the live orders (a complete snapshot), the trades IBKR serves, every
position and the ledger — records what it read (the orders and their intents' states, the fills,
a positions and a cash snapshot) and compares:

* **Orders.** Every intent the store holds at the broker (submitted, working, partly filled) is
  listed under its cOID or has fills, unless it moved within the grace period
  (``execution.reconcile.grace_seconds``, IBKR's reporting lag); past it, its order's status is
  read, and one still unaccounted for is drift. A working order the bot did not place (no cOID,
  or one the store does not know) is drift: the cash and the position it moves are unknown. So is
  one still working past the grace period although its intent ended, a protective stop aside: the
  executor cancels it, and nothing else counts what it may still buy.
* **Fills.** A working order that reports more filled than the store holds under its cOID, and an
  execution the bot did not make, are drift.
* **Positions.** Each instrument against the **anchor** — the reads of the latest run that was
  green and settled — plus the fills since it. A difference waits while the instrument had a fill
  or an order move within the grace period (the run is then green but no anchor), and is drift
  after it, until the broker agrees again or the owner accepts the broker's state
  (:meth:`Reconciler.accept`). A holding no sleeve owns is registered: to the sleeve whose entry
  filled it, else ``unmanaged``.
* **Cash.** Each currency against the anchor plus the cash the bot's fills moved (a conversion's
  in both currencies) and the owner's recorded flows the broker has shown since. A difference
  beyond ``cash_tolerance_base`` either way is matched to a recorded flow of that amount (a
  deposit that arrived, a withdrawal that left), which is stamped and explains it; anything else
  is an unexplained cash event (``cash_events``) that freezes new buys until the owner classifies
  it (a dividend, interest, a fee, an unannounced deposit; ``obliskiq cash classify``). A negative
  balance is a loan and always drift, but for one in a currency no pair converts into, which the
  bot neither made nor can mend: the owner's acceptance holds until it grows beyond the tolerance.

* **The capped book's cash** (``capital.mode: cap``). The account can hold plenty while the
  managed book has spent more than its own: a negative ``execution/capped_book.py`` value beyond
  the tolerance is noted (``book_cash_negative``) and alerts the owner. It is no drift, since the
  broker and the store agree, and freezing on it would stop the rebalancers planning the sales
  that mend it; the pre-trade gate refuses the book's buys by itself (DECISIONS D211).

A fill in the same second as the anchor's read may or may not be in it: both readings are
accepted. One made before the anchor and listed after it counts as a fill since
(``execution/book_holdings.py``). Any drift freezes new risk: the pre-trade gate refuses orders
that add risk until a run is green. A read that fails or is partial makes the run incomplete, never
green. A run that is not green alerts the owner.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID

from ..config.schema import ObliskConfig
from ..domain.capital import CashFlow, Deposit, Withdrawal
from ..domain.orders import (
    ACCEPTED,
    NOT_THE_BOTS,
    TERMINAL_STATES,
    UNMANAGED,
    CashBalance,
    ExecutionMode,
    Fill,
    HoldingAssignment,
    HoldingOwner,
    IntentRole,
    ReconcileFinding,
    ReconcileRun,
    ReconcileStatus,
)
from ..errors import ObliskError
from ..ibkr.errors import IbkrError
from ..ibkr.order_decode import LiveOrders
from ..ibkr.orders import is_live
from ..logging_setup import get_logger
from ..store import capital as capital_repo
from ..store import orders as repo
from ..store.orders import Anchor, StoredIntent
from ..store.share_changes import changes as share_changes
from ..store.worker import StoreWorker
from ..util.timeutil import utc_now
from .account import AccountReader, CashRead, PositionsRead
from .book_holdings import came_after, expected_units
from .boundary import OrderAlert, OrderAlertHook, OrderAlertKind, WriteBoundary, raise_alert
from .capped_book import CappedBook
from .fill_cash import fill_cash
from .instruments import InstrumentDirectory
from .killswitch import CONVERSION_SEC_TYPE
from .modes import Modes
from .state import BROKER_STATES

log = get_logger("execution.reconcile")

ZERO = Decimal(0)

#: Who registers a holding reconciliation finds.
RECONCILE_ACTOR = "reconciliation"

#: A holding whose fill the broker does not list yet: it has no owner until it does.
HOLDING_WAITS = "holding_waits"
#: Findings that keep a green run from becoming the anchor: the broker may not show it all yet.
SETTLING = frozenset({"position_settling", "cash_settling", HOLDING_WAITS})
#: An execution and a working order in the account that the bot did not make.
FOREIGN_FILL = "foreign_fill"
FOREIGN_ORDER = "foreign_order"
#: The broker holds other units of an instrument than the store expects.
POSITION_MISMATCH = "position_mismatch"
#: A currency below zero: a loan.
NEGATIVE_CASH = "negative_cash"
#: A cash change nothing explains, waiting for the owner's classification (``cash_events``).
CASH_UNEXPLAINED = "cash_unexplained"
#: A fill since the anchor whose cash cannot be computed (an instrument nobody describes).
CASH_UNPRICED = "cash_unpriced"
#: The managed book owes cash of its own, or its cash cannot be read (``capital.mode: cap``).
BOOK_CASH_NEGATIVE = "book_cash_negative"
BOOK_CASH_UNREADABLE = "book_cash_unreadable"

type Reads = tuple[LiveOrders, tuple[Fill, ...], PositionsRead, CashRead]


def _freeze(kind: str, detail: str, *, conid: int | None = None) -> ReconcileFinding:
    return ReconcileFinding(kind=kind, detail=detail, freezes=True, conid=conid)


def _note(kind: str, detail: str) -> ReconcileFinding:
    return ReconcileFinding(kind=kind, detail=detail, freezes=False)


def _recorded(
    ledger: Sequence[CashFlow], since: datetime, *, same_second: bool
) -> dict[str, Decimal]:
    """The owner's flows the broker's cash showed after a read at ``since``, by currency: a
    deposit, a withdrawal, a classified adjustment. ``same_second``: one stamped in the read's
    own second counts as after it."""
    moved: dict[str, Decimal] = {}
    for flow in ledger:
        stamp = flow.matched_at
        if not flow.live or stamp is None:
            continue
        if stamp > since or (same_second and stamp == since):
            moved[flow.currency] = moved.get(flow.currency, ZERO) + flow.signed
    return moved


class Reconciler:
    """Compares the broker with the store, records the run and freezes new risk on drift."""

    def __init__(
        self,
        settings: ObliskConfig,
        *,
        boundary: WriteBoundary,
        worker: StoreWorker,
        reader: AccountReader,
        directory: InstrumentDirectory,
        modes: Modes,
        alert: OrderAlertHook | None = None,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._boundary = boundary
        self._worker = worker
        self._reader = reader
        self._directory = directory
        self._alert = alert
        self._now = now
        config = settings.execution.reconcile
        self._grace = timedelta(seconds=config.grace_seconds)
        self._tolerance = config.cash_tolerance_base
        self._pairs = tuple(settings.execution.currency.pairs)
        self._modes = modes
        self._base = settings.account.base_currency
        self._capped = CappedBook(settings, directory=directory)

    # ── reading ──

    async def _read(self) -> Reads | str:
        try:
            live = await self._reader.live_orders()
            trades = await self._reader.trades()
            positions = await self._reader.positions()
            cash = await self._reader.cash()
        except (IbkrError, ObliskError) as exc:
            return f"the broker could not be read: {exc}"
        if not live.complete:
            return "the live orders are not a complete snapshot"
        return live, trades, positions, cash

    async def _snapshot(self, positions: PositionsRead, cash: CashRead) -> tuple[int, int]:
        positions_read = await self._worker.run(
            repo.record_positions, positions.positions, observed_at=positions.observed_at
        )
        balances = [
            CashBalance(
                currency=line.currency,
                cash=line.cash,
                settled_cash=None,
                observed_at=cash.observed_at,
            )
            for line in cash.lines
        ]
        cash_read = await self._worker.run(repo.record_cash, balances, observed_at=cash.observed_at)
        return positions_read, cash_read

    # ── a run ──

    async def run(self) -> ReconcileRun:
        """One reconciliation, recorded; it alerts unless green."""
        reads = await self._read()
        if isinstance(reads, str):
            return await self._record(
                ReconcileStatus.INCOMPLETE, [_freeze("broker_unreadable", reads)]
            )
        live, trades, positions, cash = reads
        now = self._now()
        anchor = await self._worker.run(repo.reconciliation_anchor)
        await self._worker.run(repo.upsert_fills, list(trades), at=now)
        await self._boundary.record_orders(list(live.orders))
        findings = await self._orders(live, now)
        findings += await self._fills(live)
        for position in positions.positions:
            if position.quantity != 0:
                findings += await self.register(position.conid)
        findings += self._negative(cash, () if anchor is None else anchor.cash.rows)
        if anchor is not None:
            fills = await self._worker.run(
                repo.fills_between,
                since=anchor.positions.observed_at,
                as_of=now,
                learned_after=anchor.compared_at,
            )
            findings += await self._foreign(fills, anchor)
            findings += await self._positions(positions, anchor, fills, now)
            findings += await self._cash(cash, anchor, fills, now)
        findings += await self._book_cash(cash, now)
        drift = any(finding.freezes for finding in findings)
        settled = not any(finding.kind in SETTLING for finding in findings)
        reads_taken = await self._snapshot(positions, cash)
        return await self._record(
            ReconcileStatus.DRIFT if drift else ReconcileStatus.GREEN,
            findings,
            reads=reads_taken,
            anchor=not drift and settled,
        )

    async def accept(self, *, actor: str, reason: str, not_the_bots: bool = False) -> ReconcileRun:
        """The owner accepts the broker's state as it is now: a green run whose reads are the new
        anchor. An incomplete run when the broker cannot be read whole. ``not_the_bots``: their
        word that the bot did not cause what differed; without it, and with no trade of theirs to
        show it, the promotion gate takes the difference for the bot's (DECISIONS D257)."""
        reads = await self._read()
        if isinstance(reads, str):
            return await self._record(
                ReconcileStatus.INCOMPLETE, [_freeze("broker_unreadable", reads)]
            )
        live, trades, positions, cash = reads
        await self._worker.run(repo.upsert_fills, list(trades), at=self._now())
        await self._boundary.record_orders(list(live.orders))
        reads_taken = await self._snapshot(positions, cash)
        findings = [_note(ACCEPTED, f"the broker's state accepted by {actor}: {reason}")]
        if not_the_bots:
            findings.append(_note(NOT_THE_BOTS, f"{actor} says the bot did not cause it"))
        return await self._record(
            ReconcileStatus.GREEN,
            findings,
            reads=reads_taken,
            anchor=True,
        )

    async def _record(
        self,
        status: ReconcileStatus,
        findings: Sequence[ReconcileFinding],
        *,
        reads: tuple[int, int] | None = None,
        anchor: bool = False,
    ) -> ReconcileRun:
        run = ReconcileRun(at=self._now(), status=status, findings=tuple(findings))
        await self._worker.run(
            repo.record_reconciliation,
            run,
            positions_read=None if reads is None else reads[0],
            cash_read=None if reads is None else reads[1],
            anchor=anchor,
        )
        if status is not ReconcileStatus.GREEN:
            freezing = [f for f in findings if f.freezes]
            detail = "; ".join(f"{f.kind}: {f.detail}" for f in freezing)
            case = ""
            if status is ReconcileStatus.INCOMPLETE:
                case = "incomplete"
            elif all(f.kind == CASH_UNEXPLAINED for f in freezing):
                case = "cash"
            raise_alert(
                self._alert,
                OrderAlert(
                    kind=OrderAlertKind.RECONCILIATION_DRIFT,
                    intent_id=None,
                    detail=f"reconciliation {status.value}, new risk frozen: {detail}",
                    at=run.at,
                    case=case,
                ),
            )
        return run

    async def _recent(self, intent_id: UUID, now: datetime) -> bool:
        """Whether the intent moved within the grace period."""
        history = await self._worker.run(repo.intent_history, intent_id)
        return bool(history) and now - history[-1].at <= self._grace

    # ── orders and fills ──

    async def _orders(self, live: LiveOrders, now: datetime) -> list[ReconcileFinding]:
        findings: list[ReconcileFinding] = []
        listed = {order.coid for order in live.orders if order.coid is not None}
        stored = await self._worker.run(repo.intents_in_states, BROKER_STATES)
        filled = await self._worker.run(repo.fills_by_coid, [s.coid for s in stored])
        for entry in stored:
            intent = entry.intent
            if intent.mode is ExecutionMode.SHADOW or entry.coid in listed:
                continue
            if entry.coid in filled or await self._recent(intent.intent_id, now):
                continue
            if await self._settled_by_status(intent.intent_id):
                continue
            findings.append(
                _freeze(
                    "order_missing",
                    f"intent {intent.intent_id} ({intent.state.value}) is not listed at the "
                    "broker, has no fills and no final status",
                )
            )
        for order in live.orders:
            if not is_live(order):
                continue
            known = (
                None
                if order.coid is None
                else await self._worker.run(repo.intent_by_coid, order.coid)
            )
            if known is None:
                findings.append(
                    _freeze(FOREIGN_ORDER, f"order {order.order_id} was not placed by the bot")
                )
                continue
            intent = known.intent
            if (
                intent.state in TERMINAL_STATES
                and intent.role is not IntentRole.PROTECTIVE
                and not await self._recent(intent.intent_id, now)
            ):
                findings.append(
                    _freeze(
                        "order_outlives_intent",
                        f"order {order.order_id} is still working although its intent ended as "
                        f"{intent.state.value}",
                    )
                )
        return findings

    async def _settled_by_status(self, intent_id: UUID) -> bool:
        """An unlisted intent's order, read by its id: a final status settles the intent."""
        orders = await self._worker.run(repo.broker_orders_for_intent, intent_id)
        if not orders:
            return False
        try:
            order = await self._boundary.sync_order(orders[-1].order_id)
        except ObliskError as exc:
            log.warning("an order's status cannot be read", extra={"error": str(exc)})
            return False
        return not is_live(order)

    async def _fills(self, live: LiveOrders) -> list[ReconcileFinding]:
        coids = [order.coid for order in live.orders if order.coid is not None]
        recorded = await self._worker.run(repo.fills_by_coid, coids)
        findings = []
        for order in live.orders:
            if order.coid is None or (order.sec_type or "").upper() == CONVERSION_SEC_TYPE:
                continue  # a conversion's fills are checked by the cash they moved
            have = sum((fill.quantity for fill in recorded.get(order.coid, [])), ZERO)
            if (order.filled_quantity or ZERO) > have:
                findings.append(
                    _freeze(
                        "fills_unreconciled",
                        f"order {order.order_id} reports {order.filled_quantity} filled, the "
                        f"store {have}",
                    )
                )
        return findings

    async def _foreign(self, fills: Sequence[Fill], anchor: Anchor) -> list[ReconcileFinding]:
        findings = []
        since = anchor.positions.observed_at
        for fill in fills:
            if not came_after(fill, since, same_second=True, compared_at=anchor.compared_at):
                continue
            known = (
                None
                if fill.coid is None
                else await self._worker.run(repo.intent_by_coid, fill.coid)
            )
            if known is None:
                findings.append(
                    _freeze(
                        FOREIGN_FILL,
                        f"execution {fill.execution_id} on conid {fill.conid} was not the bot's",
                        conid=fill.conid,
                    )
                )
        return findings

    # ── positions ──

    async def _positions(
        self,
        positions: PositionsRead,
        anchor: Anchor,
        fills: Sequence[Fill],
        now: datetime,
    ) -> list[ReconcileFinding]:
        findings: list[ReconcileFinding] = []
        rows, since = anchor.positions.rows, anchor.positions.observed_at
        conids = {p.conid for p in positions.positions} | {row.conid for row in rows}
        # A fill whose position the broker does not show yet: neither read lists its conid.
        conids |= {fill.conid for fill in fills} - {pair.conid for pair in self._pairs}
        changed = await self._worker.run(share_changes)
        for conid in sorted(conids):
            own = [fill for fill in fills if fill.conid == conid]
            expected = expected_units(
                rows, own, conid, since=since, changed=changed, compared_at=anchor.compared_at
            )
            held = positions.quantity(conid)
            if held in expected:
                continue
            shown = " or ".join(str(value) for value in sorted(expected))
            if await self._settling(conid, own, since, now):
                findings.append(
                    _note("position_settling", f"conid {conid}: {held} held, {shown} expected")
                )
                continue
            findings.append(
                _freeze(
                    POSITION_MISMATCH,
                    f"conid {conid}: the broker holds {held}, the store expects {shown}",
                    conid=conid,
                )
            )
        return findings

    def _fresh(self, fills: Sequence[Fill], since: datetime, now: datetime) -> bool:
        """Whether one of the fills since the read at ``since`` came within the grace period: by
        when it was made or, one IBKR listed late, by when the store learned of it."""
        for fill in fills:
            at = fill.executed_at
            if at < since and fill.recorded_at is not None:
                at = fill.recorded_at
            if now - at <= self._grace:
                return True
        return False

    async def _settling(
        self, conid: int, fills: Sequence[Fill], since: datetime, now: datetime
    ) -> bool:
        """Whether a difference may still be IBKR's reporting lag: a fill or an order of the
        instrument moved within the grace period."""
        if self._fresh(fills, since, now):
            return True
        intents = await self._worker.run(repo.intents_for_conid, conid)
        for stored in intents:
            if await self._recent(stored.intent.intent_id, now):
                return True
        return False

    async def register(self, conid: int) -> list[ReconcileFinding]:
        """A held conid no sleeve owns: assigned to the sleeve whose entry filled it (a new
        holding, on its first fill), else ``unmanaged`` (the bot did not open it). It waits while
        an entry of the bot's may have opened it and its fill is not listed yet: an assignment is
        for good, and ``unmanaged`` would leave the bot's own shares without a stop."""
        if await self._worker.run(repo.holding_assignment, conid) is not None:
            return []
        intents = await self._worker.run(repo.intents_for_conid, conid)
        owner: HoldingOwner = UNMANAGED
        waiting = False
        for stored in reversed(intents):
            intent = stored.intent
            if intent.mode is ExecutionMode.SHADOW or intent.role is not IntentRole.ENTRY:
                continue  # neither opened what the broker holds (D204)
            if await self._worker.run(repo.fills_for_intent, intent.intent_id):
                owner = intent.sleeve
                break
            waiting = waiting or await self._may_have_filled(stored)
        if owner == UNMANAGED and waiting:
            return [_note(HOLDING_WAITS, f"conid {conid} is held and its fill is not listed yet")]
        await self._worker.run(
            repo.assign_holding,
            HoldingAssignment(
                conid=conid,
                owner=owner,
                assigned_by=RECONCILE_ACTOR,
                assigned_at=self._now(),
                reason="found held with no owner",
            ),
        )
        return [_note("holding_registered", f"conid {conid} assigned to {owner}")]

    async def _may_have_filled(self, stored: StoredIntent) -> bool:
        """Whether an entry with no recorded fill may have filled all the same: its order can
        still be at the broker, or it moved within the grace period."""
        intent = stored.intent
        return intent.state in BROKER_STATES or await self._recent(intent.intent_id, self._now())

    # ── cash ──

    def _negative(self, cash: CashRead, accepted: Sequence[CashBalance]) -> list[ReconcileFinding]:
        """The currencies below zero: drift. One the bot has no pair to convert into is not its
        own and it cannot mend it: accepted by the owner (a green run holds one only so), it is
        noted while it does not grow."""
        convertible = {self._base} | {c for pair in self._pairs for c in (pair.base, pair.quote)}
        before = {
            row.currency: row.cash
            for row in accepted
            if row.cash < 0 and row.currency not in convertible
        }
        findings: list[ReconcileFinding] = []
        for line in cash.lines:
            if line.cash >= 0:
                continue
            detail = f"{line.currency} is {line.cash}: a negative balance is a loan"
            known = before.get(line.currency)
            if known is not None and line.cash >= known - self._margin(line.rate_to_base):
                findings.append(_note("negative_cash_accepted", f"{detail} the owner accepted"))
            else:
                findings.append(_freeze(NEGATIVE_CASH, detail))
        return findings

    def _margin(self, rate_to_base: Decimal | None) -> Decimal:
        """``cash_tolerance_base`` in a currency; none where its rate is unknown."""
        if rate_to_base is None or rate_to_base <= 0:
            return ZERO
        return self._tolerance / rate_to_base

    async def _book_cash(self, cash: CashRead, now: datetime) -> list[ReconcileFinding]:
        """The capped book's own cash, of the book the mode runs."""
        if not self._capped.applies:
            return []
        try:
            mode = await self._modes.current()
        except Exception as exc:  # the mode unreadable: the gate refuses every buy meanwhile
            return [_note(BOOK_CASH_UNREADABLE, f"the mode cannot be read ({type(exc).__name__})")]
        value = await self._capped.value(self._worker, self._reader, mode, cash, as_of=now.date())
        if isinstance(value, str):
            return [_note(BOOK_CASH_UNREADABLE, value)]
        if value >= -self._tolerance:
            return []
        detail = (
            f"the managed book's own cash is {value:.2f} {self._base}: it spent money that is "
            "not its own. New buys wait until a sale or a deposit brings it back; sales and "
            "stops go on. Look at the cash flows counted in the book (`obliskiq cash list`)"
        )
        raise_alert(
            self._alert,
            OrderAlert(
                kind=OrderAlertKind.BOOK_CASH_NEGATIVE, intent_id=None, detail=detail, at=now
            ),
        )
        return [_note(BOOK_CASH_NEGATIVE, detail)]

    async def _cash(
        self,
        cash: CashRead,
        anchor: Anchor,
        fills: Sequence[Fill],
        now: datetime,
    ) -> list[ReconcileFinding]:
        since = anchor.cash.observed_at
        flows = [self._flows(fills, anchor, same_second=same) for same in (False, True)]
        known = [flow for flow in flows if flow is not None]
        if len(known) != len(flows):
            return [_freeze(CASH_UNPRICED, "a fill since the anchor cannot be priced in cash")]
        ledger = await self._worker.run(capital_repo.cash_flows)
        # A flow stamped in the anchor's own second may or may not be in it: both are accepted.
        recorded = [_recorded(ledger, since, same_second=same) for same in (False, True)]
        before = {row.currency: row.cash for row in anchor.cash.rows}
        currencies = set(before) | {line.currency for line in cash.lines}
        currencies |= {currency for flow in known for currency in flow}
        currencies |= {currency for moved in recorded for currency in moved}
        recent = self._fresh(fills, since, now)
        findings: list[ReconcileFinding] = []
        for currency in sorted(currencies):
            line = cash.line(currency)
            held = ZERO if line is None else line.cash
            expected = [
                before.get(currency, ZERO) + moved.get(currency, ZERO) + flow.get(currency, ZERO)
                for moved in recorded
                for flow in known
            ]
            tolerance = self._margin(None if line is None else line.rate_to_base)
            if any(abs(held - value) <= tolerance for value in expected):
                continue
            detail = (
                f"{currency}: {held} held, {min(expected):.2f} to {max(expected):.2f} expected "
                "from the anchor, the bot's fills and the recorded flows"
            )
            if recent:
                findings.append(_note("cash_settling", detail))
                continue
            gap = held - (max(expected) if held > max(expected) else min(expected))
            matched = await self._match(ledger, currency, gap, tolerance, cash.observed_at)
            if matched is not None:
                findings.append(_note("cash_flow_arrived", f"{detail}: {matched}"))
                continue
            event = await self._worker.run(
                capital_repo.note_unexplained, currency, gap, at=cash.observed_at
            )
            findings.append(
                _freeze(
                    CASH_UNEXPLAINED,
                    f"{detail}: E{event.event_id}, {gap:+.2f} {currency} nothing explains; new "
                    f"buys wait until it is classified (`obliskiq cash classify "
                    f"E{event.event_id} <kind> --in-book|--outside-book --confirm`)",
                )
            )
        return findings

    async def _match(
        self,
        ledger: Sequence[CashFlow],
        currency: str,
        gap: Decimal,
        tolerance: Decimal,
        at: datetime,
    ) -> str | None:
        """Match an unexplained difference to the owner's recorded flow of that amount (a
        deposit that arrived, a withdrawal that left), stamping it; what was matched."""
        kind = Deposit if gap > ZERO else Withdrawal
        for flow in ledger:
            if (
                isinstance(flow, kind)
                and flow.live
                and flow.matched_at is None
                and flow.currency == currency
                and flow.flow_id is not None
                and abs(flow.signed - gap) <= tolerance
            ):
                await self._worker.run(capital_repo.match_flow, flow.flow_id, at=at)
                return f"{flow.kind.value} F{flow.flow_id} of {flow.amount} {currency} matched"
        return None

    def _flows(
        self, fills: Sequence[Fill], anchor: Anchor, *, same_second: bool
    ) -> dict[str, Decimal] | None:
        """The cash the fills since ``anchor`` moved, per currency; ``None`` when a fill cannot be
        priced (an instrument nobody describes)."""
        flows: dict[str, Decimal] = {}
        since = anchor.cash.observed_at
        for fill in fills:
            if not came_after(fill, since, same_second=same_second, compared_at=anchor.compared_at):
                continue
            moved = fill_cash(fill, directory=self._directory, pairs=self._pairs, base=self._base)
            if moved is None:
                return None
            for currency, amount in moved.items():
                flows[currency] = flows.get(currency, ZERO) + amount
        return flows
