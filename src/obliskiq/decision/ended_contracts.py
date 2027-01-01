"""Contracts that no longer exist, let go of by the simulated book (MASTER_PLAN §5.15).

IBKR retires a contract when a company is replaced by another (Sysco became Sysco Holdings on 16
December 2026), taken over or delisted, and every option after its last session. At the broker the
account says what came of the holding, and the reconciliation shows it. The simulated book has no
broker to say so: it would hold for ever something nobody quotes, which soon has no price either
(``capital/managed.py``), and its idea would never end. So before a cycle decides, each of its
holdings without a quote is looked at:

* **A share** is sold at its last close once its contract is gone: IBKR answers that it has no such
  contract, and ``share_changes.ended_sessions`` sessions of its venue closed without one of its
  closes. A share that is only halted keeps its contract, and is kept.
* **An option** past its expiry is settled at what it was worth at the end of it: how far its
  underlying's last close was beyond the strike, or nothing. Until that close is collected it waits,
  ``scoreboard.max_mark_age_days`` at most; then the last one before it counts.

The sale is written as the simulated fills are: an intent with its history, and its fill, with the
reason ``ended`` and no cost. The idea then closes and is graded by it like any other. Nothing is
sent, and the broker's book is never touched.

VERIFY-LIVE(the quote and the contract details of a share the simulated book holds, on the day its
contract is replaced).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Final

from ..calendars.service import Calendars
from ..capital.managed import CapitalReader
from ..config.schema import ObliskConfig
from ..domain.market import Bar
from ..domain.options import ThesisOption
from ..domain.orders import (
    TERMINAL_STATES,
    ExecutionMode,
    Fill,
    IntentRole,
    IntentState,
    LimitPrice,
    OrderSide,
    OrderTerms,
    Sleeve,
    TimeInForce,
)
from ..engines.thesis.exits import ENDED
from ..errors import ObliskError
from ..execution.account import CashRead
from ..execution.instruments import InstrumentDirectory
from ..execution.intents import new_intent
from ..ibkr.client import Secdef
from ..ibkr.errors import NoDataPermanentError
from ..ibkr.orders import SMART_ROUTER, coid_for
from ..logging_setup import get_logger
from ..store import orders as orders_repo
from ..store import repos
from ..store import thesis_options as link_repo
from ..store.db import Store
from ..store.share_changes import changes_of, open_doubts
from ..store.worker import StoreWorker
from ..util.timeutil import utc_now

log = get_logger("decision.ended_contracts")

ZERO: Final = Decimal(0)
#: The least an order's terms can ask: a cent, on the sale of a contract that is worth nothing.
LEAST: Final = Decimal("0.01")
#: The states a simulated sale goes through on its way to filled.
_PATH: Final = (IntentState.APPROVED, IntentState.STAGED, IntentState.SUBMITTED, IntentState.FILLED)


@dataclass(frozen=True, slots=True)
class Ended:
    """A holding whose contract no longer exists: the ``price`` it is let go at, and why."""

    conid: int
    symbol: str
    units: Decimal
    price: Decimal
    why: str


class EndedContracts:
    """Sells the simulated book's holdings whose contract has ended."""

    def __init__(
        self,
        settings: ObliskConfig,
        *,
        capital: CapitalReader,
        secdef: Secdef,
        calendars: Calendars,
        directory: InstrumentDirectory,
        worker: StoreWorker,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._settings = settings
        self._capital = capital
        self._secdef = secdef
        self._calendars = calendars
        self._directory = directory
        self._worker = worker
        self._now = now
        self._sessions = settings.share_changes.ended_sessions
        self._patience = timedelta(days=settings.scoreboard.max_mark_age_days)

    async def settle(self, mode: ExecutionMode) -> list[Ended]:
        """Let go of every holding of the simulated book whose contract has ended, when that is
        the book ``mode`` trades. A holding that cannot be judged stays as it is."""
        if mode is not ExecutionMode.SHADOW:
            return []
        held = await self._capital.holdings(mode)
        if not held:
            return []
        cash = await self._capital.cash()
        doubts = await self._worker.run(open_doubts)
        done: list[Ended] = []
        for conid, (sleeve, units) in sorted(held.items()):
            if units <= ZERO or conid in doubts:
                continue
            try:
                found = await self._judge(conid, units, cash)
            except ObliskError as exc:  # one holding never keeps the others from being looked at
                log.warning(
                    "a holding could not be judged", extra={"conid": conid, "error": str(exc)}
                )
                continue
            if found is not None:
                await self._worker.run(self._write, found, sleeve)
                done.append(found)
        return done

    async def _judge(self, conid: int, units: Decimal, cash: CashRead) -> Ended | None:
        option = await self._worker.run(link_repo.by_contract, conid)
        if option is not None:
            return await self._worker.run(self._expired, option, units)
        if (await self._capital.valuer.unit(conid, cash)).unit is not None:
            return None
        return await self._gone(conid, units)

    def _expired(self, store: Store, option: ThesisOption, units: Decimal) -> Ended | None:
        """An option past its expiry at what it was worth then; ``None`` before it, and while the
        close it is settled on may still come."""
        today = self._now().date()
        if today <= option.expiry:
            return None
        conid = option.underlying_conid
        newest = _last_close(store, conid, until=today)
        if newest is None or conid in open_doubts(store):
            return None
        if newest.session_date < option.expiry and today - option.expiry <= self._patience:
            return None
        last = _last_close(store, conid, until=option.expiry)
        if last is None:
            return None
        # The strike is of the underlying's shares when the option was bought.
        close = Decimal(str(last.close))
        bought = min(
            entry.fill.executed_at
            for entry in orders_repo.intent_fills(store)
            if entry.fill.conid == option.option_conid and entry.fill.simulated
        )
        for change in changes_of(store, conid):
            if bought < change.effective_at:
                close = close * change.new_shares / change.old_shares
        strike = Decimal(repr(option.strike))
        worth = max(ZERO, close - strike if option.is_call else strike - close)
        return Ended(
            option.option_conid,
            option.symbol,
            units,
            worth,
            f"it expired on {option.expiry.isoformat()}, its underlying at {close.normalize():f} "
            f"at the close of {last.session_date.isoformat()} and its strike {option.strike:g}",
        )

    async def _gone(self, conid: int, units: Decimal) -> Ended | None:
        """A share without a quote, when IBKR has no such contract and its closes stopped."""
        described = self._directory.describe(conid)
        if described is None:
            return None
        venue = self._calendars.venue_for_ibkr(described.listing_exchange)
        session = self._calendars.last_completed_session(venue, self._now())
        for _ in range(self._sessions - 1):
            session = None if session is None else self._calendars.previous_session(venue, session)
        last = await self._worker.run(_last_close, conid, until=self._now().date())
        if session is None or last is None or last.session_date >= session:
            return None
        try:
            await self._secdef.info(conid)
        except NoDataPermanentError as exc:
            return Ended(
                conid,
                described.symbol,
                units,
                Decimal(str(last.close)),
                f"IBKR has no such contract any more ({exc}); its last close is of "
                f"{last.session_date.isoformat()}",
            )
        return None

    def _write(self, store: Store, ended: Ended, sleeve: Sleeve) -> None:
        """The sale at the price it ended at, in one transaction with the end of any simulated
        order that still worked on it."""
        at = self._now()
        intent = new_intent(
            self._settings,
            sleeve=sleeve,
            role=IntentRole.EXIT,
            terms=OrderTerms(
                conid=ended.conid,
                side=OrderSide.SELL,
                quantity=ended.units,
                price=LimitPrice(limit=max(ended.price, LEAST)),
                tif=TimeInForce.DAY,
                venue=SMART_ROUTER,
            ),
            reason=ENDED,
            mode=ExecutionMode.SHADOW,
            approval_required=False,
            created_at=at,
            expires_at=at + timedelta(minutes=self._settings.trading.intent_ttl_minutes),
        )
        coid = coid_for(intent.intent_id, self._settings.execution.orders.coid_max_length)
        with store.transaction():
            for stored in orders_repo.intents_in_states(
                store, [state for state in IntentState if state not in TERMINAL_STATES]
            ):
                other = stored.intent
                if other.conid == ended.conid and _simulated(other.mode, other.role):
                    orders_repo.transition_intent(
                        store,
                        other.intent_id,
                        from_state=other.state,
                        # A cancelled one is tried again while it lasts (``execution/executor.py``).
                        to_state=IntentState.EXPIRED,
                        at=at,
                        detail=f"its contract ended: {ended.why}",
                    )
            orders_repo.insert_intent(store, intent, coid=coid, at=at)
            orders_repo.upsert_fills(
                store,
                [
                    Fill(
                        execution_id=f"ended-{coid}",
                        coid=coid,
                        conid=ended.conid,
                        side=OrderSide.SELL,
                        quantity=ended.units,
                        price=ended.price,
                        commission=ZERO,
                        executed_at=at,
                        simulated=True,
                    )
                ],
            )
            state = intent.state
            for following in _PATH:
                orders_repo.transition_intent(
                    store,
                    intent.intent_id,
                    from_state=state,
                    to_state=following,
                    at=at,
                    detail=ended.why,
                )
                state = following


def _last_close(store: Store, conid: int, *, until: date) -> Bar | None:
    bars = repos.bar_series(store, conid, as_of=until, limit=1)
    return bars[-1] if bars else None


def _simulated(mode: ExecutionMode, role: IntentRole) -> bool:
    """Whether an intent is the simulated book's: a stop made in shadow rests at the broker, over
    what the broker holds (DECISIONS D204)."""
    return mode is ExecutionMode.SHADOW and role in (IntentRole.ENTRY, IntentRole.EXIT)
