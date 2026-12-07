"""``obliskiq preflight --round-trip CONID [--option call|put]``: one product bought at the touch
on the paper account and sold straight back, so each kind the bot trades is shown to go through
the whole order path (the pre-trade gate, the write boundary, IBKR's replies, the fill, the exit
coordinator).

The products are an allowlist in config (``ibkr.preflight.round_trip``): described tradable
candidates, and option underlyings whose long call or put the test resolves from IBKR's contract
search (the first expiry inside the configured window, at the strike nearest spot). The test
needs a real-time quote before it buys, because its sale does (a delayed bid would leave the sale
resting away from the market), and it sells only what it bought: a position the account already
held is left as it was. It places no protective stop (part B of the execution test proved that
path) and its intents give the reason ``round-trip test``, so the ledgers tell them from the
bot's own. A sale that does not fill in time is cancelled and reported; the unit stays held.

Every write goes through the pre-trade gate and the write boundary, in mode ``paper`` only.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import asyncio
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal

from ..data.market.chains import OPTION_SEC_TYPE, maturity
from ..data.market.strikes import nearest_strike
from ..domain.enums import AssetClass, OptionRight
from ..domain.instrument import TradedInstrument
from ..domain.orders import (
    ExecutionMode,
    IntentRole,
    IntentState,
    LimitPrice,
    OrderSide,
    OrderTerms,
)
from ..errors import ObliskError
from ..ibkr.identity import resolve_identity
from ..ibkr.models import ContractInfo
from ..ibkr.orders import SMART_ROUTER, is_live
from ..util.timeutil import utc_now
from .intents import new_intent
from .live_test import FINISH_REASON, ExecutionTest, Sleep, _described
from .paper_test import TEST_SLEEVE, PaperOrderReport, reconciled
from .runtime import OrderPath

#: The reason every intent of the test carries: how the ledgers tell it from the bot's own.
REASON = "round-trip test"


class RoundTrip(ExecutionTest):
    """One product's buy and sale on paper."""

    def __init__(
        self,
        path: OrderPath,
        conid: int,
        *,
        right: OptionRight | None = None,
        now: Callable[[], datetime] = utc_now,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        super().__init__(path, now=now, sleep=sleep)
        config = self._path.settings.ibkr.preflight.round_trip
        self._config = config
        self._conid = conid
        self._right = right
        self._quantity = config.quantity
        self._conversion = config.conversion_base
        self._lag_required = False
        self._paper_policy = True

    async def run(self) -> PaperOrderReport:
        report = PaperOrderReport()
        allowed = (
            self._config.option_underlyings if self._right is not None else self._config.conids
        )
        if not report.add(
            "allowlist",
            self._conid in allowed,
            f"conid {self._conid} "
            + ("is" if self._conid in allowed else "is not")
            + " in ibkr.preflight.round_trip."
            + ("option_underlyings" if self._right is not None else "conids"),
        ):
            return report
        instrument = await self._ready(report)
        if instrument is None or not await reconciled(self._path, report):
            return report
        try:
            await self._trip(instrument, report)
        except ObliskError as exc:
            report.add("stopped", False, str(exc))
        return report

    async def _trip(self, instrument: TradedInstrument, report: PaperOrderReport) -> None:
        path = self._path
        identity = await resolve_identity(
            path.client.secdef,
            instrument.symbol,
            listing_exchange=instrument.listing_exchange,
            currency=instrument.currency,
        )
        if not report.add(
            f"{instrument.symbol} identity",
            identity.conid == instrument.conid,
            f"IBKR resolves conid {identity.conid}; the allowlist says {instrument.conid}",
        ):
            return
        if self._right is not None:
            option = await self._option(instrument, report)
            if option is None:
                return
            path.directory.add(option)
            instrument = option
            self._conid = option.conid
        if not await self._realtime(instrument, report):
            return
        plan = await self._buy_plan(instrument)
        if isinstance(plan, str):
            report.add("buy", False, plan)
            return
        terms, _spec = plan
        staged = await self._stage(terms, None, REASON)
        if instrument.currency != self._base and not await self._funded(instrument, staged, report):
            await path.book.advance(
                staged.intent.intent_id, IntentState.REJECTED, "its conversion failed"
            )
            return
        placed = await self._place(staged, None, report)
        if placed is None:
            return
        stored, order_id = placed
        if not await self._await_fill(stored.coid, order_id, report, "buy"):
            await self._cancel(order_id, "buy", report)
            return
        await path.reconciler.register(instrument.conid)
        await self._sell(instrument, terms.quantity or self._quantity, report)

    async def _realtime(self, instrument: TradedInstrument, report: PaperOrderReport) -> bool:
        """A quote the paper quote policy accepts, read again once after a poll interval (a
        new session's first snapshot of a contract often comes back empty)."""
        detail = "no quote"
        for attempt in range(2):
            if attempt:
                await self._sleep(self._poll)
            found = await self._quote(instrument)
            if isinstance(found, str):
                detail = found
                continue
            read = found[0]
            detail = _described(read)
            accepted = await self._accepts(instrument, read)
            if accepted.ok:
                return report.add("quote", True, f"{accepted.reason}: {detail}")
            detail = f"{accepted.reason}: {detail}"
        return report.add("quote", False, f"the paper quote policy refuses it: {detail}")

    async def _sell(
        self, instrument: TradedInstrument, quantity: Decimal, report: PaperOrderReport
    ) -> None:
        path = self._path
        limit = await self._sale_limit(instrument)
        if isinstance(limit, str):
            report.add("sale", False, f"no limit: {limit}; the bought unit stays held")
            return
        now = self._now()
        intent = new_intent(
            path.settings,
            sleeve=TEST_SLEEVE,
            role=IntentRole.EXIT,
            terms=OrderTerms(
                conid=instrument.conid,
                side=OrderSide.SELL,
                quantity=quantity,
                price=LimitPrice(limit=limit),
                tif=path.settings.execution.flatten.tif,
                venue=SMART_ROUTER,
            ),
            reason=FINISH_REASON,
            mode=ExecutionMode.PAPER,
            approval_required=False,
            created_at=now,
            expires_at=now + self._ttl,
        )
        stored = await path.book.add(intent)
        for state in (IntentState.APPROVED, IntentState.STAGED):
            await path.book.advance(intent.intent_id, state, REASON)
        result = await path.coordinator.place_exit(intent.intent_id)
        order_id = None if result.placement is None else result.placement.order_id
        if (
            not report.add(
                "sale",
                result.placed and order_id is not None,
                f"{quantity} at {limit}: {result.detail}"
                + (f"; {result.refusal.reason}" if result.refusal else ""),
            )
            or order_id is None
        ):
            return
        if not await self._await_fill(stored.coid, order_id, report, "sale"):
            await self._cancel(order_id, "sale", report)

    async def _cancel(self, order_id: str, step: str, report: PaperOrderReport) -> None:
        """An order that did not fill in time: cancelled, and said so."""
        path = self._path
        await path.boundary.cancel(order_id)
        order = await path.boundary.sync_order(order_id)
        report.add(
            f"{step} cancelled",
            not is_live(order),
            f"order {order_id} {order.status}"
            + ("; the bought unit stays held" if step == "sale" else ""),
        )

    # ── the option ──

    async def _option(
        self, underlying: TradedInstrument, report: PaperOrderReport
    ) -> TradedInstrument | None:
        """The long call or put to trade: the first expiry inside the window, at the strike
        nearest spot; ``None`` (reported) when IBKR lists none."""
        assert self._right is not None
        secdef = self._path.client.secdef
        matches = await secdef.search(underlying.symbol)
        match = next((m for m in matches if m.conid == underlying.conid), None)
        section = None if match is None else match.section(OPTION_SEC_TYPE)
        if section is None or not section.months:
            report.add("option", False, f"{underlying.symbol} lists no option months")
            return None
        exchange = self._option_exchange(underlying, section.exchanges)
        if exchange is None:
            report.add(
                "option",
                False,
                f"no option venue of {underlying.symbol} is mapped in ibkr_exchanges "
                f"({', '.join(section.exchanges) or 'none listed'})",
            )
            return None
        read = await self._path.reader.quote(underlying.conid, option=False)
        spot = None if read is None else read.evidence.reference()
        if spot is None:
            report.add("option", False, f"no quote on {underlying.symbol} to place the strike")
            return None
        today = self._now().date()
        for month in section.months:
            ladder = await secdef.strikes(underlying.conid, month=month, exchange=exchange)
            side = ladder.call if self._right is OptionRight.CALL else ladder.put
            strike = nearest_strike(side, float(spot))
            if strike is None:
                continue
            infos = await secdef.option_contracts(
                underlying.conid,
                month=month,
                exchange=exchange,
                strike=strike,
                right=self._right.value,
            )
            chosen = self._expiry(infos, today)
            if chosen is None:
                continue
            info, expiry = chosen
            if info.multiplier is None or info.multiplier <= 0:
                report.add("option", False, f"IBKR states no multiplier for conid {info.conid}")
                return None
            label = f"{underlying.symbol} {expiry.isoformat()} {strike:g} {self._right.name}"
            report.add("option", True, f"{label}, conid {info.conid}, on {exchange}")
            return TradedInstrument(
                conid=info.conid,
                symbol=info.local_symbol or label,
                listing_exchange=exchange,
                currency=underlying.currency,
                asset_class=AssetClass.OPTION,
                description=f"{label} on {underlying.description}",
                multiplier=Decimal(repr(info.multiplier)),
                underlying_conid=underlying.conid,
                expiry=expiry,
            )
        report.add(
            "option",
            False,
            f"no {self._right.name} of {underlying.symbol} expires in "
            f"{self._config.option_min_days} to {self._config.option_max_days} days",
        )
        return None

    def _option_exchange(self, underlying: TradedInstrument, listed: tuple[str, ...]) -> str | None:
        """The universe's declared option venue; else the first venue the search lists that the
        calendar map knows (SMART is a routing alias, never a venue)."""
        declared = self._path.settings.universe.pinned(underlying.conid)
        if declared is not None and declared.option_exchange:
            return declared.option_exchange
        known = self._path.settings.ibkr_exchanges
        return next((code for code in listed if code in known), None)

    def _expiry(self, infos: list[ContractInfo], today: date) -> tuple[ContractInfo, date] | None:
        dated = sorted(
            ((info, expiry) for info in infos if (expiry := maturity(info.maturity_date))),
            key=lambda pair: pair[1],
        )
        low, high = self._config.option_min_days, self._config.option_max_days
        return next(((i, d) for i, d in dated if low <= (d - today).days <= high), None)
