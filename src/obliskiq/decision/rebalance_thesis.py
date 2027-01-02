"""The thesis book's rebalancer: entries and each thesis's own exits, as intents (MASTER_PLAN
§5.5, §5.11; DECISIONS D156, D159).

The book works on its share of investable capital (``capital/budgets.py``: ``thesis.capital_share``
in shadow and paper, the capital allocation rule's on the live account), in the satellite sleeve.
With no idea it holds nothing and a cycle places nothing. At each decision cycle, for the theses
still open, in order of arrival:

1. a **share outside the universe file** not pinned yet (a stock candidate, or a stock on the
   SEC's listings) is resolved through IBKR's contract search (``ibkr/identity.py``), pinned for
   its thesis and described to the order path's directory; one that does not resolve is refused;
2. a **candidate** is judged by the gate (``engines/thesis/gate.py``) on what was read this cycle:
   the mandate's prohibited products, the jurisdiction's eligibility, a conid another book holds,
   a fresh quote, the stored liquidity, the caps, the gain-to-loss ratio (also after what its
   currency is expected to lose against the base, ``engines/fx/outlook.py``) and a free slot. A
   permanent finding refuses it; any other withholds it, with the reason, until its entry window
   ends. One that passes is **approved** (its size fixed) and its entry is made;
3. an **approved** thesis without a fill is entered again while its entry rule still holds, and
   expires when its window ends or its own levels are passed before it filled;
4. an **active** thesis is exited when its target, its invalidation or its horizon is reached
   (``engines/thesis/exits.py``); one whose position is gone (the protective stop filled, its
   exit filled, the reservation planner sold it) is **closed** and graded.

A thesis whose security may have split (``decision/share_guard.py``) is left as it stands, its
exits too, until it is known: its levels and the price may be of different shares (D233).

A thesis may be held as a long option instead of its instrument (``thesis_options.py``): one
that says ``option``, or whose levels describe a fall, is a long call or put when the options
sleeve's gates pass and nothing otherwise; one that says ``auto`` is the option when they pass
and its instrument when they do not.

**Funding.** The book's capital is its hunting share of investable capital
(``thesis.capital_share``, D185); what it has not committed waits in the reserve. A thesis the
gate passes with too little free cash is approved and the reserve sells for it (``fund``,
``capital/planner.py``), and for what its conversion needs besides: pro rata, one thesis a cycle,
nothing when the sales cannot raise it all (the two-month rule, the minimum trade), and it is
entered once the proceeds are in.

**The ISIN.** On paper and live a share outside the universe file reaches no broker without its
ISIN (``no_isin``). The survey looks for the ISIN of a candidate that has none
(``share_isin.py``, D248); one found is stored when the plan is applied, and the idea enters in the
same cycle. ``obliskiq idea isin`` gives it by hand (D195).

**Real money for the analyst's ideas.** On the live account an idea of the analyst enters, or
enters again, only while its model has a recorded pass, its weeks of paper and a round trip its
size can pay (``capital/entry.py``, D232); until then it waits, with what is missing, and its exits
go on. The owner's ideas ask for none of it.

Entries and exits are intents priced by ``IntentMaker`` and carried by the executor through the
pre-trade gate, a funding conversion first for a foreign currency, as the core's are. An entry
carries its protective stop: a stop-limit at the invalidation (``execution/protective.py``), which
rests at the broker from the first fill wherever orders reach one. Entries wait while the kill
switch is on or reconciliation freezes new risk; exits do not.

:meth:`ThesisRebalancer.survey` only reads, so a dry run shows the plan and writes nothing. Applying
a plan records the book's capital that day (the first reading kept): H13's record divides each
month by the book's capital before it (``scoreboard/h13.py``).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import json
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal

from ..calendars.service import Calendars
from ..capital.allocation import (
    LIVE_MODES,
    allocation_now,
    first_live_shares,
    live_allocation,
    recorded_shares,
    thesis_holdings,
)
from ..capital.entry import ExamSource, analyst_entry, missing
from ..capital.managed import CapitalReader
from ..capital.marks import store_marks
from ..capital.planner import ReservationPlanner
from ..capital.viability import IdeaSize, Viability
from ..config.schema import ObliskConfig
from ..data.candidates import resolve_candidate
from ..data.stocks.receipts import Receipt, receipt
from ..domain.filings import event_tags
from ..domain.instrument import TradedInstrument
from ..domain.orders import (
    ExecutionMode,
    Fill,
    IntentRole,
    OrderIntent,
    OrderSide,
    ProtectiveSpec,
    Sleeve,
)
from ..domain.thesis import (
    OPEN_STATES,
    SLOT_STATES,
    Conviction,
    Expression,
    LogKind,
    Thesis,
    ThesisGrade,
    ThesisInstrument,
    ThesisSource,
    ThesisState,
)
from ..engines.fx.outlook import CurrencyOutlook, CurrencyOutlooks, Kept
from ..engines.fx.premium import Premiums
from ..engines.thesis.book import Slot, rank_score
from ..engines.thesis.exits import OVERRIDE, exit_due
from ..engines.thesis.friction import Listing, RoundTrip, RoundTripPricer
from ..engines.thesis.gate import (
    Finding,
    GateFacts,
    Reason,
    ThesisGate,
    Trip,
    describe,
    highest_entry,
)
from ..engines.thesis.grading import grade, payoff_words
from ..errors import CalendarError, ObliskError
from ..execution.account import CashRead, QuoteRead
from ..execution.capped_book import book_fills
from ..execution.freeze import new_risk_frozen
from ..execution.instruments import (
    UniverseDirectory,
    describe_pinned,
    prohibited_reasons,
)
from ..execution.intent_maker import IntentMaker
from ..execution.killswitch import KillSwitch
from ..execution.protective import protective_spec
from ..ibkr.client import Secdef
from ..jurisdiction.eligibility import EligibilityPolicy
from ..logging_setup import get_logger
from ..store import analyst as analyst_repo
from ..store import h13 as h13_repo
from ..store import ledger as ledger_repo
from ..store import orders as repo
from ..store import theses as thesis_repo
from ..store import thesis_options as link_repo
from ..store import universe as universe_repo
from ..store.db import Store
from ..store.h13 import BookCapital, record_book_capital
from ..store.ledger import IdeaCall
from ..store.live_checks import LiveCheck, record_live_check
from ..store.share_changes import open_doubts
from ..store.worker import StoreWorker
from ..util.timeutil import utc_now
from .book_cash import BookCash, EntryRoom
from .breakers import Breakers
from .rebalance_core import minimum_trade
from .share_isin import FoundIsin, IsinFinder
from .spreads import SpreadReader
from .thesis_intake import stock_candidate
from .thesis_options import ThesisOptions
from .thesis_plan import (
    ACTOR,
    CLOSE,
    ENTER,
    ENTRY_REASON,
    EXIT,
    EXPIRE,
    FUND,
    HOLD,
    REFUSE,
    RESOLVE,
    WAIT,
    ZERO,
    BookRead,
    ThesisDecision,
    ThesisPlan,
    live_words,
)
from .vehicle_inputs import market_inputs

__all__ = ["ThesisDecision", "ThesisPlan", "ThesisRebalancer"]

log = get_logger("decision.thesis")


class ThesisRebalancer:
    """Plans the thesis book's entries and exits and makes them intents."""

    def __init__(
        self,
        settings: ObliskConfig,
        *,
        capital: CapitalReader,
        directory: UniverseDirectory,
        calendars: Calendars,
        worker: StoreWorker,
        maker: IntentMaker,
        kill: KillSwitch,
        eligibility: EligibilityPolicy,
        secdef: Secdef,
        breakers: Breakers,
        exams: ExamSource,
        funding: ReservationPlanner | None = None,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._settings = settings
        self._base = settings.account.base_currency
        self._event_kinds = tuple(settings.sources.filings.kinds())
        self._in_new_york = frozenset(settings.sources.stocks.listings.ibkr_exchanges.values())
        self._funding = funding
        self._capital = capital
        self._directory = directory
        self._calendars = calendars
        self._worker = worker
        self._maker = maker
        self._kill = kill
        self._eligibility = eligibility
        self._secdef = secdef
        self._isins = IsinFinder(settings, worker=worker, secdef=secdef)
        self._breakers = breakers
        self._exams = exams
        self._now = now
        self._reconcile_age = timedelta(seconds=settings.execution.reconcile.max_age_seconds)
        self._gate = ThesisGate(settings.thesis)
        self._pricer = RoundTripPricer(settings)
        self._spreads = SpreadReader(settings, calendars)
        self._buffer = settings.execution.currency.buffer_base
        self._allowance = settings.execution.currency.limit_fraction
        self._liquidity_sessions = settings.thesis.liquidity.sessions
        self._sleeve = Sleeve.SATELLITE
        self._cash = BookCash(
            settings, capital=capital, directory=directory, worker=worker, now=now
        )
        self._sessions = Decimal(settings.execution.collar.sessions_per_year)
        # The absolute minimum trade alone: the share of managed capital beside it is the core's
        # inertia, and a normal idea is a smaller share of the book than that by construction.
        self._minimum = settings.trading.min_trade.absolute_base or ZERO
        self._options = ThesisOptions(
            settings,
            capital=capital,
            directory=directory,
            calendars=calendars,
            worker=worker,
            eligibility=eligibility,
            gate=self._gate,
            now=now,
        )

    # ── the survey ──

    async def survey(self, mode: ExecutionMode, *, rehearsal: bool = False) -> ThesisPlan:
        """The plan for the book now: reads only, writes nothing to the store. ``rehearsal``: a
        dry run, planned as the cycle that reconciles first would plan."""
        at = self._now()
        today = at.date()
        plan = ThesisPlan(mode=mode, at=at)
        await describe_pinned(self._directory, self._worker)
        await self._options.describe()
        theses = await self._worker.run(thesis_repo.theses, as_of=today, states=OPEN_STATES)
        twins = await self._worker.run(link_repo.open_twins)
        if not theses and not twins:
            plan.capital = await self._idle_capital(mode)
            return plan
        try:
            cash = await self._capital.cash()
        except ObliskError as exc:
            plan.blocked = f"the account cannot be read: {exc}"
            return plan
        view = await self._capital.read(mode, cash=cash)
        if isinstance(view, str):
            plan.blocked = view
            return plan
        plan.aged = view.aged
        room = await self._cash.room(mode, view, cash)
        if isinstance(room, str):
            plan.blocked = room
            return plan
        if await self._kill.is_on():
            plan.entries_blocked = "the kill switch is on"
        latest = await self._worker.run(repo.latest_reconciliation)
        frozen_risk = new_risk_frozen(
            latest, now=at, max_age=self._reconcile_age, rehearsal=rehearsal
        )
        if frozen_risk is not None:
            plan.entries_blocked = frozen_risk
        breakers = await self._breakers.read(mode, view, cash)
        frozen = breakers.buys_refused or breakers.entries_stopped
        if frozen is not None:
            plan.entries_blocked = frozen
        elif breakers.brake is not None and breakers.brake.braking:
            plan.entries_reduced = breakers.brake.reason
        doubts = {
            conid: doubt.detail for conid, doubt in (await self._worker.run(open_doubts)).items()
        }
        plan.held = doubts if breakers.alarm is None else breakers.alarm.securities | doubts
        allocation = await allocation_now(self._worker, self._settings, view.investable, mode)
        # H13's record: a book seen halfway through an order has no value to record (D219); the
        # breakers then block the entries, and the exits go on.
        plan.capital = allocation.thesis_book if view.apart is None else None
        if self._funding is not None:
            plan.funding_credit = await self._funding.funding_pending(mode, view)
        busy, buys = await self._cash.pending(mode)
        live = mode in LIVE_MODES
        free = await self._cash.free_currency(mode, buys, cash)
        conids = [t.instrument.conid for t in theses if t.instrument.conid is not None]
        read = BookRead(
            real_money=live,
            view=view,
            cash=cash,
            capital=allocation.thesis_book,
            room=EntryRoom(
                cash=room.spendable - allocation.cash_floor,
                base=self._settings.account.base_currency,
                buffer=self._buffer,
                allowance=self._allowance,
                foreign=await self._in_base(free, cash),
            ),
            minimum=self._minimum,
            fills=book_fills(await self._worker.run(repo.intent_fills), mode),
            busy=[i for i in busy if i.role in (IntentRole.ENTRY, IntentRole.EXIT)],
            market=await self._worker.run(
                market_inputs, conids, as_of=today, sessions=self._liquidity_sessions
            ),
            owners={
                a.conid: str(a.owner) for a in await self._worker.run(repo.holding_assignments)
            },
            today=today,
            at=at,
            holdbacks=await self._worker.run(h13_repo.holdbacks) if live else None,
            segments=await self._worker.run(analyst_repo.thesis_segments),
            segment_names=await self._worker.run(analyst_repo.thesis_segment_names),
            # A stopped brake blocks the entry above; the gate then sizes as it would unbraked.
            entry_size=breakers.entry_size if breakers.entry_size > ZERO else Decimal(1),
            rates=await self._rates(theses, cash),
            free=free if live else {},
            live_capital=None if live else await self._live_capital(view.investable),
            doubts=doubts,
            unproven=await self._unproven(theses, view.investable, at) if live else {},
        )
        plan.outlooks = await self._worker.run(self._outlooks, theses, today)
        plan.premiums = await self._worker.run(self._premiums, theses, today)
        plan.home_shares = self._home_shares(theses)
        plan.isins = await self._find_isins(theses, read, mode)
        slots = {
            t.thesis_id: _slot(t)
            for t in theses
            if t.state in SLOT_STATES and mode.shares_book(t.mode)
        }
        held = thesis_holdings(view)
        plan.holds = sum(held.values(), ZERO)
        plan.claims, plan.option_premiums = await self._options.claims(
            [t for t in theses if t.state is ThesisState.APPROVED and mode.shares_book(t.mode)],
            held,
            {intent.conid for intent in read.busy},
        )
        spent = ZERO
        for thesis in await self._offer_order(theses, read, plan):
            others = tuple(slot for owner, slot in slots.items() if owner != thesis.thesis_id)
            decision = _proven(await self._decide(thesis, read, others, spent, plan), read)
            plan.decisions.append(decision)
            if decision.action in (ENTER, FUND) and decision.size_base is not None:
                spent += read.room.takes(self._currency(thesis), decision.size_base)
                plan.enters(decision)
                slots[thesis.thesis_id] = _slot(thesis, decision.size_base)
                self._spend(plan, thesis.instrument.currency, decision.size_base, read)
        plan.twins = await self._options.twins(read, plan)
        return plan

    def _currency(self, thesis: Thesis) -> str | None:
        """The currency a thesis's instrument trades in, as the order path describes it."""
        conid = thesis.instrument.conid
        described = None if conid is None else self._directory.describe(conid)
        return thesis.instrument.currency if described is None else described.currency

    async def _in_base(self, amounts: Mapping[str, Decimal], cash: CashRead) -> dict[str, Decimal]:
        """Each foreign currency's amount in the base; the cash read already valued every one."""
        found: dict[str, Decimal] = {}
        for currency, amount in amounts.items():
            rate = await self._capital.valuer.rate(currency, cash)
            if currency != self._settings.account.base_currency and rate is not None:
                found[currency] = amount * rate
        return found

    def _outlooks(
        self, store: Store, theses: Sequence[Thesis], today: date
    ) -> dict[str, CurrencyOutlook]:
        """What each currency the theses' instruments quote in is expected to lose."""
        found = CurrencyOutlooks(store, self._settings, as_of=today)
        traded = {t.instrument.currency for t in theses if t.instrument.currency is not None}
        return {currency: found.outlook(currency) for currency in sorted(traded)}

    def _premiums(self, store: Store, theses: Sequence[Thesis], today: date) -> dict[int, Kept]:
        """What each thesis on a line away from its home market keeps of its price."""
        found = Premiums(store, self._settings, as_of=today)
        lines = ((t.thesis_id, self._line(t.instrument)) for t in theses)
        return {thesis_id: found.kept(line.ticker) for thesis_id, line in lines if line is not None}

    def _line(self, instrument: ThesisInstrument) -> Receipt | None:
        """The line of ``stocks.receipts`` the instrument is. Another exchange may use the same
        ticker: ``LI`` is Li Auto in New York and Klépierre in Paris."""
        if instrument.abroad_symbol is not None:
            return receipt(self._settings, instrument.abroad_symbol)
        if instrument.listing_exchange in self._in_new_york:
            return receipt(self._settings, instrument.symbol)
        return None

    def _home_shares(self, theses: Sequence[Thesis]) -> dict[int, str]:
        """The home share each pinned conid is, or is a line elsewhere of, by Yahoo's symbol."""
        found = {}
        for instrument in (t.instrument for t in theses):
            line = self._line(instrument)
            home = instrument.abroad_symbol if line is None else line.home
            if instrument.conid is not None and home is not None:
                found[instrument.conid] = home
        return found

    async def _find_isins(
        self, theses: Sequence[Thesis], read: BookRead, mode: ExecutionMode
    ) -> dict[int, FoundIsin | str]:
        """The ISIN of each candidate that cannot reach the broker without one, or why it is not
        known. A segment that runs in shadow reaches none."""
        found: dict[int, FoundIsin | str] = {}
        for thesis in theses:
            instrument = thesis.instrument
            if (
                not _lacks_isin(thesis, mode)
                or thesis.state is not ThesisState.CANDIDATE
                or instrument.conid is None
                or instrument.currency is None
                or self._shadow_segment(thesis, read) is not None
            ):
                continue
            found[thesis.thesis_id] = await self._isins.find(
                conid=instrument.conid,
                symbol=instrument.symbol,
                currency=instrument.currency,
                mode=mode,
                today=read.today,
            )
        return found

    async def _rates(self, theses: Sequence[Thesis], cash: CashRead) -> dict[str, Decimal]:
        """What one unit of each currency a round trip is priced with is worth in the base; one
        that cannot be read is left out."""
        found: dict[str, Decimal] = {}
        traded = {t.instrument.currency for t in theses if t.instrument.currency is not None}
        for currency in sorted(traded | self._pricer.rates_needed):
            rate = await self._capital.valuer.rate(currency, cash)
            if rate is not None:
                found[currency] = rate
        return found

    async def _unproven(
        self, theses: Sequence[Thesis], investable: Decimal, at: datetime
    ) -> dict[int, str]:
        """The analyst's ideas still to enter that miss a condition of the live account."""
        waiting = [
            t.thesis_id
            for t in theses
            if t.source is ThesisSource.ANALYST and t.state is not ThesisState.ACTIVE
        ]
        if not waiting:
            return {}
        models = await self._worker.run(analyst_repo.thesis_models)
        conditions = await self._worker.run(
            analyst_entry,
            self._settings,
            {models[thesis_id] for thesis_id in waiting if thesis_id in models},
            exams=self._exams,
            capital=investable,
            now=at,
        )
        found: dict[int, str] = {}
        for thesis_id in waiting:
            model = models.get(thesis_id)
            why = (
                "no recorded call of a model wrote it"
                if model is None
                else missing(conditions[model])
            )
            if why is not None:
                found[thesis_id] = why
        return found

    async def _live_capital(self, investable: Decimal) -> Decimal:
        """What the book would hold of ``investable`` were this the live account."""
        recorded = await self._worker.run(recorded_shares)
        shares = first_live_shares(self._settings, recorded)
        return live_allocation(self._settings, investable, shares).thesis_book

    @staticmethod
    def _spend(plan: ThesisPlan, currency: str | None, size: Decimal, read: BookRead) -> None:
        """Count an entry's size against its currency's free cash for the ideas after it."""
        rate = None if currency is None else read.rates.get(currency)
        if currency is not None and rate is not None:
            plan.spent[currency] = plan.spent.get(currency, ZERO) + size / rate

    async def _offer_order(
        self, theses: Sequence[Thesis], read: BookRead, plan: ThesisPlan
    ) -> list[Thesis]:
        """The order the book's free slots are offered in: arrival (D161), except that a
        candidate of a segment whose calibration passed H14's, with a probability stated and a
        positive expected gain at this cycle's price, is offered one first, highest first. The
        positions and approved ideas keep their slots and come before both (D187)."""
        states = await self._worker.run(ledger_repo.segment_states, as_of=read.today)
        if not any(state.passed for state in states.values()):
            return list(theses)
        scores: dict[int, float] = {}
        for thesis in theses:
            conid = thesis.instrument.conid
            state = states.get(read.segments.get(thesis.thesis_id, thesis.source.value))
            if thesis.state is not ThesisState.CANDIDATE or conid is None or state is None:
                continue
            stated = await self._worker.run(ledger_repo.probability, thesis.thesis_id)
            p_eff = None if stated is None else state.p_eff(stated)
            described = self._directory.describe(conid)
            value = await self._capital.valuer.unit(conid, read.cash)
            kept = plan.kept_share(thesis)
            if p_eff is None or described is None or value.unit is None or value.rate is None:
                continue
            if kept is None:  # the gate withholds it, whatever its rank
                continue
            score = rank_score(
                p_eff,
                rises=not thesis.falls,
                target=thesis.target,
                invalidation=thesis.invalidation,
                price=value.unit / (described.multiplier * value.rate),
                kept=kept,
            )
            if score is not None and score > 0:
                scores[thesis.thesis_id] = score
        if not scores:
            return list(theses)
        held = [t for t in theses if t.state is not ThesisState.CANDIDATE]
        ranked = sorted(
            (t for t in theses if t.thesis_id in scores), key=lambda t: -scores[t.thesis_id]
        )
        waiting = [
            t for t in theses if t.state is ThesisState.CANDIDATE and t.thesis_id not in scores
        ]
        return [*held, *ranked, *waiting]

    async def _idle_capital(self, mode: ExecutionMode) -> Decimal | None:
        """The book's capital when it has nothing to decide: read for H13's record (its capital
        before each month), never a reason to block the cycle."""
        try:
            cash = await self._capital.cash()
            view = await self._capital.read(mode, cash=cash)
        except ObliskError:
            return None
        if isinstance(view, str) or view.apart is not None:
            return None
        allocation = await allocation_now(self._worker, self._settings, view.investable, mode)
        return allocation.thesis_book

    def _position(self, thesis: Thesis, read: BookRead) -> tuple[Decimal, tuple[Fill, ...], str]:
        """The units ``thesis`` holds, the fills that made them and the last sale's reason."""
        since = thesis.approved_at
        conid = thesis.instrument.conid
        mine = [
            entry
            for entry in read.fills
            if since is not None and entry.fill.conid == conid and entry.fill.executed_at >= since
        ]
        held = sum(
            (e.fill.quantity if e.fill.side is OrderSide.BUY else -e.fill.quantity for e in mine),
            ZERO,
        )
        sales = [entry.reason for entry in mine if entry.fill.side is OrderSide.SELL]
        return held, tuple(entry.fill for entry in mine), sales[-1] if sales else OVERRIDE

    async def _decide(
        self,
        thesis: Thesis,
        read: BookRead,
        slots: tuple[Slot, ...],
        spent: Decimal,
        plan: ThesisPlan,
    ) -> ThesisDecision:
        instrument = thesis.instrument
        conid = instrument.conid
        if thesis.mode is not None and not plan.mode.shares_book(thesis.mode):
            return ThesisDecision(
                thesis, HOLD, f"it belongs to the {thesis.mode.value} record, not this mode's"
            )
        if conid is None:
            if read.today > thesis.enter_by:
                return ThesisDecision(thesis, EXPIRE, "its entry window ended before it resolved")
            return ThesisDecision(thesis, RESOLVE, "its stock candidate is not pinned yet")
        if conid in read.doubts:
            held, _, _ = self._position(thesis, read)
            findings = (Finding(Reason.ENTRIES_BLOCKED, read.doubts[conid]),)
            if thesis.state is ThesisState.ACTIVE or held > ZERO:
                return ThesisDecision(thesis, HOLD, read.doubts[conid], held=held)
            return ThesisDecision(thesis, WAIT, describe(findings), findings)
        described = self._directory.describe(conid)
        value = await self._capital.valuer.unit(conid, read.cash)
        reference = (
            None
            if described is None or value.unit is None or value.rate is None
            else value.unit / (described.multiplier * value.rate)
        )
        held_back = _held_back(thesis, read)
        if held_back is not None and thesis.state is ThesisState.CANDIDATE:
            finding = Finding(Reason.HELD_BACK, held_back, permanent=True)
            return ThesisDecision(thesis, REFUSE, describe((finding,)), (finding,))
        if thesis.as_option:
            return await self._options.held(thesis, reference, read, plan)
        held, fills, last_sale = self._position(thesis, read)
        working = [i for i in read.busy if i.conid == conid]
        bought = any(fill.side is OrderSide.BUY for fill in fills)
        if bought and held <= ZERO:
            if working:
                return ThesisDecision(thesis, HOLD, "an order still works on it", fills=fills)
            return ThesisDecision(
                thesis, CLOSE, last_sale, fills=fills, opened=True, rate=value.rate
            )
        if bought:
            return self._manage(thesis, held, fills, working, reference, read)
        if read.today > thesis.enter_by and not working:
            return ThesisDecision(thesis, EXPIRE, "its entry window ended without a fill")
        if working:
            waits = (Finding(Reason.WORKING, "its entry order is working"),)
            return ThesisDecision(thesis, WAIT, describe(waits), waits)
        if described is None:
            waits = (
                Finding(
                    Reason.NOT_DESCRIBED,
                    f"conid {conid} is not described to the order path (a universe instrument "
                    "needs its pin and description)",
                ),
            )
            return ThesisDecision(thesis, WAIT, describe(waits), waits)
        listing = self._listing(thesis, described, reference, value.quote, read)
        shadow = self._shadow_segment(thesis, read)
        # A shadow segment's idea takes no slot, so another thesis's slot on its instrument does
        # not keep it from the idea ledger, where calls are one per instrument and segment.
        own = self._facts(
            thesis,
            described,
            reference,
            value.rate,
            listing,
            read,
            () if shadow is not None else slots,
            plan,
        )
        own = replace(own, ineligible=self._never_eligible(thesis, described))
        decision = (
            ThesisDecision(thesis, WAIT, shadow)
            if shadow is not None
            else await self._candidate(
                thesis, described, reference, value.rate, listing, read, slots, spent, plan
            )
        )
        if thesis.state is ThesisState.CANDIDATE and not self._gate.market(thesis, own):
            return replace(decision, ledger=True)
        return decision

    async def _candidate(
        self,
        thesis: Thesis,
        described: TradedInstrument,
        reference: Decimal | None,
        rate: Decimal | None,
        listing: Listing | None,
        read: BookRead,
        slots: tuple[Slot, ...],
        spent: Decimal,
        plan: ThesisPlan,
    ) -> ThesisDecision:
        """A thesis without a position or a working order: held as an option, or entered as its
        instrument, through the gate and what stands between it and an order."""
        conid = described.conid
        note = None
        if thesis.held_as is None and thesis.expression is not Expression.SHARES:
            option = await self._options.enter(
                thesis, described, reference, rate, read, slots, spent, plan
            )
            if isinstance(option, ThesisDecision):
                return option
            declared = self._settings.universe.pinned(conid)
            if thesis.option_only:
                return self._not_an_option(thesis, option)
            if declared is not None and not declared.tradable:
                why = declared.data_only_reason or "it is not a tradable candidate"
                option.append(
                    Finding(
                        Reason.NOT_TRADABLE, f"{declared.symbol} itself cannot be ordered: {why}"
                    )
                )
                return self._not_an_option(thesis, option)
            note = f"not held as an option: {describe(option)}"
        decision = self._enter(
            thesis, described, reference, rate, listing, read, slots, spent, plan
        )
        decision = await self._funded(decision, read, spent, plan)
        if note is None:
            return decision
        if decision.action == WAIT:
            # One log entry while it waits, not two that take turns.
            return replace(decision, reason=f"{decision.reason}; {note}")
        return replace(decision, note=note)

    @staticmethod
    def _not_an_option(thesis: Thesis, found: list[Finding]) -> ThesisDecision:
        """A thesis that is an option or nothing, and is not one now: refused when it never can
        be, otherwise withheld with why."""
        permanent = tuple(finding for finding in found if finding.permanent)
        if permanent:
            action = REFUSE if thesis.state is ThesisState.CANDIDATE else EXPIRE
            return ThesisDecision(thesis, action, describe(permanent), permanent)
        return ThesisDecision(thesis, WAIT, describe(found), tuple(found))

    def _manage(
        self,
        thesis: Thesis,
        held: Decimal,
        fills: tuple[Fill, ...],
        working: Sequence[OrderIntent],
        reference: Decimal | None,
        read: BookRead,
    ) -> ThesisDecision:
        """A thesis with a position: hold it, or leave by one of its own exits."""
        opened = thesis.state is ThesisState.APPROVED

        def decided(action: str, reason: str, quantity: Decimal = ZERO) -> ThesisDecision:
            return ThesisDecision(
                thesis, action, reason, quantity=quantity, held=held, fills=fills, opened=opened
            )

        if working:
            return decided(HOLD, "an order still works on it")
        due = exit_due(thesis, reference, read.today)
        if due is not None:
            return decided(EXIT, due, held)
        if reference is None:
            return decided(HOLD, "it has no quote now, so its levels cannot be judged")
        return decided(HOLD, f"at {reference} inside its levels")

    def _enter(
        self,
        thesis: Thesis,
        described: TradedInstrument,
        reference: Decimal | None,
        rate: Decimal | None,
        listing: Listing | None,
        read: BookRead,
        slots: tuple[Slot, ...],
        spent: Decimal,
        plan: ThesisPlan,
    ) -> ThesisDecision:
        """A thesis without a position: the gate, then what stands between it and an order."""
        conid = described.conid
        judged = self._gate.evaluate(
            thesis, self._facts(thesis, described, reference, rate, listing, read, slots, plan)
        )
        if judged.permanent:
            action = REFUSE if thesis.state is ThesisState.CANDIDATE else EXPIRE
            return ThesisDecision(thesis, action, describe(judged.permanent), judged.permanent)
        waits = list(judged.findings)
        blocked = plan.blocked_for(conid)
        if blocked is not None:
            waits.append(Finding(Reason.ENTRIES_BLOCKED, blocked))
        found = plan.isins.get(thesis.thesis_id)
        if _lacks_isin(thesis, plan.mode) and not isinstance(found, FoundIsin):
            waits.append(Finding(Reason.NO_ISIN, _no_isin(thesis, found)))
        try:
            venue = self._calendars.venue_for_ibkr(described.listing_exchange)
            status = self._calendars.tradability(venue, read.at, conid=conid)
            if not status.ok:
                waits.append(
                    Finding(
                        Reason.VENUE_NOT_TRADABLE,
                        f"{venue} is not tradable now ({status.reason})",
                    )
                )
        except CalendarError as exc:
            waits.append(Finding(Reason.VENUE_NOT_TRADABLE, f"its venue cannot be judged: {exc}"))
        size = judged.size_base
        live = None if size is None else self._with_real_money(thesis, listing, read)
        if size is not None and read.room.short(described.currency, size, spent) > ZERO:
            waits.append(
                Finding(
                    Reason.NO_CASH,
                    f"its size {size:.2f} is above the "
                    f"{read.room.largest(described.currency, spent):.2f} the book may spend on it "
                    "now",
                )
            )
        if waits or size is None or judged.quantity is None:
            return ThesisDecision(
                thesis,
                WAIT,
                describe(waits),
                tuple(waits),
                quantity=judged.quantity or ZERO,
                size_base=size,
                live=live,
            )
        return ThesisDecision(
            thesis,
            ENTER,
            f"the gate passed: {judged.quantity} at about {reference}",
            quantity=judged.quantity,
            size_base=size,
            live=live,
        )

    def _listing(
        self,
        thesis: Thesis,
        described: TradedInstrument,
        reference: Decimal | None,
        quote: QuoteRead | None,
        read: BookRead,
    ) -> Listing | None:
        """The thesis's instrument as the cost model asks for it, with the spread of the
        ``quote`` it was priced on; ``None`` without a price or when no calendar names its
        venue."""
        if reference is None:
            return None
        try:
            venue = self._calendars.venue_for_ibkr(described.listing_exchange)
        except CalendarError:
            return None
        found = read.market.get(described.conid)
        declared = self._settings.universe.pinned(described.conid)
        return Listing(
            venue=venue,
            asset_class=described.asset_class,
            currency=described.currency,
            price=reference,
            country=thesis.instrument.country,
            # A fund's size is its capitalisation to the cost model; nothing states a company's.
            market_cap_usd=None if declared is None else declared.attributes.fund_size_usd,
            daily_value=None if found is None else found.average_daily_value,
            spread=self._spreads.read(described, quote, now=self._now()),
            lot=self._lot(described, venue) or Decimal(1),
        )

    def _lot(self, described: TradedInstrument, venue: str) -> Decimal | None:
        """The lot its units trade in: its own, else its venue's; ``None`` where each share of its
        exchange has one of its own and this one's is not held."""
        lot = described.lot or self._settings.venues[venue].board_lot
        if lot is None and described.listing_exchange in self._settings.sources.stocks.lots:
            return None
        return Decimal(lot or 1)

    def _trip(self, listing: Listing | None, read: BookRead, plan: ThesisPlan) -> Trip | None:
        """Prices a round trip in the thesis's instrument. It pays no conversion only when the
        book holds enough of the currency beyond its open orders, this cycle's entries and
        the working buffer: what the currency manager would otherwise convert."""
        if listing is None:
            return None
        currency = listing.currency
        rate = read.rates.get(currency)
        free = read.free.get(currency, ZERO) - plan.spent.get(currency, ZERO)

        def price(quantity: Decimal) -> RoundTrip:
            left = None if rate is None else (free - quantity * listing.price) * rate
            return self._pricer.price(
                listing,
                quantity,
                on=read.today,
                rate_to_base=read.rates.get,
                converts=left is None or left < self._buffer,
            )

        return price

    def _with_real_money(
        self, thesis: Thesis, listing: Listing | None, read: BookRead
    ) -> IdeaSize | None:
        """What the live account would do with a candidate shadow or paper is about to approve
        (D216): sized on the live book's capital and judged by the same gate."""
        if thesis.state is not ThesisState.CANDIDATE or read.live_capital is None:
            return None
        if listing is None:
            return None
        return Viability(self._settings, rate_to_base=read.rates.get, on=read.today).idea(
            read.live_capital,
            thesis.conviction,
            listing,
            real_money=True,
            name=thesis.instrument.symbol,
            entry_size=read.entry_size,
        )

    def _facts(
        self,
        thesis: Thesis,
        described: TradedInstrument,
        reference: Decimal | None,
        rate: Decimal | None,
        listing: Listing | None,
        read: BookRead,
        slots: tuple[Slot, ...],
        plan: ThesisPlan,
    ) -> GateFacts:
        """What the gate judges ``thesis`` on, held as its instrument, this cycle."""
        verdict = self._eligibility.assess(described, underlying=None)
        found = read.market.get(described.conid)
        return GateFacts(
            real_money=read.real_money,
            capital=read.capital,
            base_currency=self._settings.account.base_currency,
            prohibited=tuple(prohibited_reasons(described, None, self._settings)),
            ineligible=None if verdict.eligible else verdict.reason,
            held_elsewhere=self._held_elsewhere(thesis, read, slots, plan.home_shares),
            reference=reference,
            rate=rate,
            kept=plan.kept(thesis.instrument.currency, thesis.horizon),
            premium=plan.premium(thesis),
            daily_value=None if found is None else found.average_daily_value,
            sessions=0 if found is None else found.sessions,
            slots=slots,
            minimum=read.minimum,
            committed=plan.committed_beside(thesis),
            sized_as=_sized_as(thesis, read),
            entry_size=read.entry_size,
            trip=self._trip(listing, read, plan),
            lot=Decimal(1) if listing is None else self._lot(described, listing.venue),
        )

    def _never_eligible(self, thesis: Thesis, described: TradedInstrument) -> str | None:
        """Why the account may hold ``thesis`` in no form its idea allows; ``None`` when it may in
        one. The idea ledger asks this: an idea on a fund the account may not buy, held as an
        option on it, is a call like any other, graded on the fund's own price (H14)."""
        verdicts = []
        if not thesis.option_only:
            verdicts.append(self._eligibility.assess(described, underlying=None))
        if thesis.expression is not Expression.SHARES:
            verdicts.append(self._eligibility.assess_option_on(described))
        if any(verdict.eligible for verdict in verdicts):
            return None
        return "; ".join(verdict.reason for verdict in verdicts)

    async def _funded(
        self, decision: ThesisDecision, read: BookRead, spent: Decimal, plan: ThesisPlan
    ) -> ThesisDecision:
        """A thesis that waits for cash alone: counted against the reserve's funding sales still
        working, or funded by a new one (``fund``), or left waiting with why it cannot be."""
        size = decision.size_base
        codes = [finding.code for finding in decision.findings]
        if decision.action != WAIT or codes != [Reason.NO_CASH] or size is None:
            return decision
        unproven = _not_proven(decision.thesis, read)
        if unproven is not None:  # the reserve sells nothing for it, nor counts a sale toward it
            found = (*decision.findings, unproven)
            return replace(decision, reason=describe(found), findings=found)
        if self._funding is None:
            return decision

        def waits(code: Reason, reason: str) -> ThesisDecision:
            found = (Finding(code, reason),)
            return replace(decision, reason=describe(found), findings=found)

        short = read.room.short(self._currency(decision.thesis), size, spent)
        if plan.funding_credit >= short:
            plan.funding_credit -= short
            return waits(
                Reason.FUNDING,
                f"the reserve's funding sale still works: {short:.2f} of its proceeds are for it",
            )
        if plan.funded:
            return waits(
                Reason.NO_CASH,
                f"{decision.findings[0].reason}; the reserve funds one thesis a cycle, an earlier "
                "one now",
            )
        need = short - plan.funding_credit
        minimum = minimum_trade(self._settings.trading, read.view.managed)
        funding = await self._funding.plan_funding(plan.mode, read.view, need, minimum=minimum)
        if funding.refused is not None:
            return waits(
                Reason.NO_CASH,
                f"{decision.findings[0].reason}; the reserve cannot fund it: {funding.refused}",
            )
        plan.funded = True
        plan.funding_credit = ZERO
        sales = ", ".join(f"{sale.units} {sale.symbol}" for sale in funding.sales)
        return ThesisDecision(
            decision.thesis,
            FUND,
            f"the gate passed; the reserve sells {sales} to raise {funding.raised:.2f} for it"
            + (
                f" (the two-month rule would defer the loss on {', '.join(funding.deferred)}: "
                "real money would wait)"
                if funding.deferred
                else ""
            ),
            quantity=decision.quantity,
            size_base=size,
            funding=funding,
            live=decision.live,
        )

    def _shadow_segment(self, thesis: Thesis, read: BookRead) -> str | None:
        """Why an analyst candidate takes no slot: its segment is not the trading segment (D188).
        It is still written into the idea ledger when its own checks pass."""
        if thesis.state is not ThesisState.CANDIDATE:
            return None
        name = read.segment_names.get(thesis.thesis_id)
        trading = self._settings.llm.analyst.trading_segment
        if name is None or name == trading:
            return None
        return (
            f"its analyst segment {name} runs in shadow: graded in the idea ledger, never given a "
            f"slot (the trading segment is {trading})"
        )

    def _held_elsewhere(
        self, thesis: Thesis, read: BookRead, slots: tuple[Slot, ...], homes: Mapping[int, str]
    ) -> str | None:
        """Who else holds or claims the thesis's conid: another book, the owner, another thesis,
        also on the other line of the same company."""
        conid = thesis.instrument.conid
        symbol = thesis.instrument.symbol
        if any(slot.conid == conid for slot in slots):
            return f"another thesis already holds a slot on {symbol}"
        home = None if conid is None else homes.get(conid)
        if home is not None and any(homes.get(slot.conid) == home for slot in slots):
            return f"another thesis already holds a slot on {symbol}'s other line ({home} at home)"
        holding = next((h for h in read.view.holdings if h.conid == conid), None)
        if holding is not None and holding.sleeve is not self._sleeve:
            return f"the {holding.sleeve.value} book holds {symbol}"
        owner = None if conid is None else read.owners.get(conid)
        if owner is not None and owner != self._sleeve.value:
            return f"{symbol} is assigned to {owner}, not to the thesis book's sleeve"
        return None

    # ── applying the plan ──

    async def apply(self, plan: ThesisPlan) -> list[OrderIntent]:
        """Carry out ``plan``: pins, changes of state, grades, and an intent for every trade,
        priced now. A trade that cannot be priced is logged and left for the next cycle."""
        made: list[OrderIntent] = []
        if plan.capital is not None:
            reading = BookCapital(plan.mode, plan.at.date(), plan.capital, plan.at)
            await self._worker.run(record_book_capital, reading)
        await self._options.close_twins(plan)
        for decision in plan.decisions:
            thesis = decision.thesis
            found = plan.isins.get(thesis.thesis_id)
            if isinstance(found, FoundIsin):
                thesis = await self._worker.run(
                    thesis_repo.give_isin,
                    thesis.thesis_id,
                    found.isin,
                    source=found.source,
                    at=self._now(),
                    actor=ACTOR,
                    seen=thesis.instrument,
                )
            if decision.ledger:
                await self._worker.run(write_call, thesis, at=plan.at, kinds=self._event_kinds)
            await self._options.apply(decision)
            if decision.note is not None:
                await self._note(thesis, LogKind.WITHHELD, decision.note)
            if decision.opened and thesis.state is ThesisState.APPROVED:
                thesis = await self._move(thesis, ThesisState.ACTIVE, "its entry filled")
            if decision.action == RESOLVE:
                await self._resolve(thesis)
            elif decision.action == REFUSE:
                await self._move(thesis, ThesisState.REFUSED, decision.reason)
            elif decision.action == EXPIRE:
                await self._move(thesis, ThesisState.EXPIRED, decision.reason)
            elif decision.action == WAIT:
                await self._note(thesis, LogKind.WITHHELD, decision.reason)
            elif decision.action == CLOSE and decision.option is not None:
                await self._options.close(thesis, decision)
            elif decision.action == CLOSE:
                await self._close(thesis, decision)
            elif decision.action == FUND:
                made += await self._fund(thesis, decision, plan)
            elif decision.action in (ENTER, EXIT):
                intent = await self._trade(thesis, decision, plan)
                if intent is not None:
                    made.append(intent)
        return made

    async def _move(self, thesis: Thesis, to: ThesisState, detail: str) -> Thesis:
        return await self._worker.run(
            thesis_repo.move, thesis.thesis_id, to, at=self._now(), actor=ACTOR, detail=detail
        )

    async def _note(self, thesis: Thesis, kind: LogKind, detail: str) -> None:
        """Log ``detail`` once: an unchanged reason is not written again every cycle."""

        def write(store: Store) -> None:
            latest = thesis_repo.latest_log(store, thesis.thesis_id)
            if latest is None or latest.kind is not kind or latest.detail != detail:
                thesis_repo.append_log(
                    store, thesis.thesis_id, at=self._now(), actor=ACTOR, kind=kind, detail=detail
                )

        await self._worker.run(write)

    async def _resolve(self, thesis: Thesis) -> None:
        """Pin a share outside the universe file through IBKR's contract search, or refuse its
        thesis: a stock candidate on its holdings listings, a listed US stock on its SEC ticker."""
        today = self._now().date()
        found = await self._worker.run(
            lambda store: stock_candidate(self._settings, store, thesis.instrument, as_of=today)
        )
        if isinstance(found, str):
            await self._move(thesis, ThesisState.REFUSED, f"{Reason.UNRESOLVED.value}: {found}")
            return
        # A broker that cannot be read blocks the survey before this; a search that answers
        # and finds no one contract is final.
        resolution = await resolve_candidate(
            self._secdef, found, at=self._now(), pinned_for=thesis.ref
        )
        await self._worker.run(universe_repo.record_resolution, resolution)
        conid, symbol = resolution.conid, resolution.symbol
        exchange, currency = resolution.listing_exchange, resolution.currency
        if conid is None or symbol is None or exchange is None or currency is None:
            await self._move(
                thesis,
                ThesisState.REFUSED,
                f"{Reason.UNRESOLVED.value}: {resolution.failure}",
            )
            return
        await self._worker.run(
            thesis_repo.pin_instrument,
            thesis.thesis_id,
            conid=conid,
            symbol=symbol,
            listing_exchange=exchange,
            currency=currency,
            at=self._now(),
            actor=ACTOR,
        )
        await describe_pinned(self._directory, self._worker)

    async def _approve(self, thesis: Thesis, decision: ThesisDecision, plan: ThesisPlan) -> Thesis:
        """Fix a candidate's size and mode, and with them what real money would have done."""
        size, live, at = decision.size_base, decision.live, self._now()
        assert size is not None  # an approval carries the gate's size

        def write(store: Store) -> Thesis:
            with store.transaction():
                approved = thesis_repo.approve(
                    store,
                    thesis.thesis_id,
                    mode=plan.mode,
                    size_base=size,
                    at=at,
                    actor=ACTOR,
                    detail=f"approved at {size:.2f}: {decision.reason}",
                )
                if live is not None:
                    record_live_check(store, _live_check(thesis, live, plan.mode, at))
            return approved

        return await self._worker.run(write)

    async def _fund(
        self, thesis: Thesis, decision: ThesisDecision, plan: ThesisPlan
    ) -> list[OrderIntent]:
        """Approve a thesis the reserve funds, then make the reserve's sales; its entry follows
        once their proceeds are in."""
        funding = decision.funding
        assert funding is not None  # a fund decision carries its sales
        assert self._funding is not None  # and is made only with the planner at hand
        if thesis.state is ThesisState.CANDIDATE:
            await self._approve(thesis, decision, plan)
        made, waiting = await self._funding.sell(funding, plan.mode, plan.at)
        if made:
            await self._note(
                thesis,
                LogKind.ORDER,
                "the reserve's funding sale: "
                + ", ".join(f"intent {intent.intent_id}" for intent in made),
            )
        if waiting:
            await self._note(thesis, LogKind.WITHHELD, "funding sales wait: " + "; ".join(waiting))
        return made

    def _stop(self, thesis: Thesis) -> Callable[[float | None], ProtectiveSpec]:
        """The protective stop an entry's fills get: a stop-limit at the invalidation, its limit
        offset from the quote's volatility (``execution/protective.py``)."""

        def spec(sigma: float | None) -> ProtectiveSpec:
            daily = None if sigma is None else Decimal(repr(sigma)) / self._sessions.sqrt()
            return protective_spec(
                self._settings, thesis.invalidation, daily_sigma=daily, gap_quantile=None
            )

        return spec

    def _most(self, thesis: Thesis, plan: ThesisPlan) -> Decimal:
        """The most an entry may pay: where the gate would stop passing the idea, plus what the
        collar lets an order pay through its reference."""
        through = Decimal(repr(self._settings.execution.collar.base_fraction))
        kept = plan.kept_share(thesis)
        assert kept is not None  # the gate withholds an idea whose loss nothing forecasts
        return highest_entry(thesis, self._settings.thesis.min_gain_to_loss, through, kept)

    async def _trade(
        self, thesis: Thesis, decision: ThesisDecision, plan: ThesisPlan
    ) -> OrderIntent | None:
        conid = decision.conid
        assert conid is not None  # only a pinned thesis trades
        entering = decision.action == ENTER
        as_option = decision.option is not None
        if entering and _lacks_isin(thesis, plan.mode):  # the plan waits for it: fails closed
            missing = _no_isin(thesis, None)
            await self._note(thesis, LogKind.WITHHELD, f"{Reason.NO_ISIN.value}: {missing}")
            return None
        if entering and thesis.state is ThesisState.CANDIDATE and as_option:
            thesis = await self._options.approve(decision, plan)
        elif entering and thesis.state is ThesisState.CANDIDATE:
            thesis = await self._approve(thesis, decision, plan)
        intent = await self._maker.make(
            conid=conid,
            side=OrderSide.BUY if entering else OrderSide.SELL,
            quantity=decision.quantity,
            sleeve=self._sleeve,
            reason=ENTRY_REASON if entering else decision.reason,
            mode=plan.mode,
            thesis_id=thesis.ref,
            # An option carries no stop: its loss is its premium.
            protective=self._stop(thesis) if entering and not as_option else None,
            # The idea's prices are its instrument's: they cap no option's premium.
            price_cap=self._most(thesis, plan) if entering and not as_option else None,
        )
        what = "entry" if entering else f"exit ({decision.reason})"
        if isinstance(intent, str):
            log.warning("a thesis trade is not made", extra={"thesis": thesis.ref, "why": intent})
            await self._note(
                thesis, LogKind.WITHHELD, f"{Reason.NOT_PRICED.value}: {what} not made: {intent}"
            )
            return None
        await self._note(
            thesis, LogKind.ORDER, f"{what} of {decision.quantity}: intent {intent.intent_id}"
        )
        return intent

    async def _close(self, thesis: Thesis, decision: ThesisDecision) -> None:
        """A thesis whose position is gone: closed for the reason of its last sale, and graded."""
        at = self._now()
        currency = self._currency(thesis)

        def write(store: Store) -> ThesisGrade:
            marks = store_marks(store, self._settings, as_of=at.date())
            graded = grade(
                thesis,
                decision.fills,
                exit_reason=decision.reason,
                at=at,
                rate=lambda on: None if currency is None else marks.rate(currency, on),
            )
            with store.transaction():
                thesis_repo.move(
                    store,
                    thesis.thesis_id,
                    ThesisState.CLOSED,
                    at=at,
                    actor=ACTOR,
                    detail=(
                        f"closed by {decision.reason}: payoff {payoff_words(graded, self._base)} "
                        f"against the {graded.stated_payoff:.2%} stated, {graded.days_held} of "
                        f"{graded.horizon_days} days"
                    ),
                    exit_reason=decision.reason,
                )
                thesis_repo.record_grade(store, graded)
            return graded

        graded = await self._worker.run(write)
        if decision.rate is not None:
            gain = (graded.exit_price - graded.entry_price) * graded.quantity * decision.rate
            await self._options.repay(decision, gain)


def _live_check(thesis: Thesis, live: IdeaSize, mode: ExecutionMode, at: datetime) -> LiveCheck:
    trip = live.trip
    return LiveCheck(
        thesis_id=thesis.thesis_id,
        mode=mode,
        size_base=live.size,
        quantity=live.quantity,
        code=None if live.refusal is None else live.refusal.code.value,
        code_held=None if live.refusal_held is None else live.refusal_held.code.value,
        reason=live_words(live),
        cost=None if trip is None else trip.share_when(converts=True),
        cost_held=None if trip is None else trip.share_when(converts=False),
        known_at=at,
        spread=None if trip is None else trip.spread.width,
        spread_basis=None if trip is None else trip.spread.basis,
    )


def _lacks_isin(thesis: Thesis, mode: ExecutionMode) -> bool:
    """Whether a share outside the universe file may not reach the broker yet: the tax lots are
    kept by ISIN (D161), so on paper and live it waits for one (D195), with real money for one the
    broker or the owner vouches for (D248); in shadow it trades simulated."""
    instrument = thesis.instrument
    if mode is ExecutionMode.SHADOW or instrument.candidate_key is None:
        return False
    return instrument.isin is None or (mode.real_money and not instrument.isin_checked)


def _no_isin(thesis: Thesis, why: FoundIsin | str | None) -> str:
    """Why an idea waits for its ISIN, and how the owner gives it."""
    reason = f" ({why})" if isinstance(why, str) else ""
    return (
        f"{thesis.instrument.symbol} reaches no broker without its ISIN, which keeps its tax "
        f"lots{reason}: obliskiq idea isin {thesis.ref} <ISIN>"
    )


def _held_back(thesis: Thesis, read: BookRead) -> str | None:
    """Why H13 holds the thesis's source (or analyst segment) back on the live account."""
    held = read.holdbacks
    if held is None:
        return None
    source = held.sources.get(thesis.source.value)
    if source is not None:
        return f"its source {thesis.source.value} is no longer traded on the account: {source}"
    segment = read.segments.get(thesis.thesis_id)
    found = None if segment is None else held.segments.get(segment)
    if found is not None:
        return f"its analyst segment is no longer traded on the account: {found}"
    return None


def _not_proven(thesis: Thesis, read: BookRead) -> Finding | None:
    """What an idea of the analyst's still lacks before real money may buy it."""
    why = read.unproven.get(thesis.thesis_id)
    return None if why is None else Finding(Reason.NOT_PROVEN, f"real money waits for {why}")


def _proven(decision: ThesisDecision, read: BookRead) -> ThesisDecision:
    """``decision``, with an entry of the analyst's that real money may not make yet turned into a
    wait: the one place every entry passes, as shares or as an option, funded by a sale or not."""
    unproven = _not_proven(decision.thesis, read)
    if unproven is None or decision.action not in (ENTER, FUND):
        return decision
    waits = (unproven,)
    return ThesisDecision(
        decision.thesis, WAIT, describe(waits), waits, ledger=decision.ledger, rate=decision.rate
    )


def _sized_as(thesis: Thesis, read: BookRead) -> Conviction | None:
    """``normal`` when H13 holds the thesis's conviction level back on the live account."""
    held = read.holdbacks
    if held is None or thesis.conviction.value not in held.convictions:
        return None
    return Conviction.NORMAL


def write_call(
    store: Store, thesis: Thesis, *, at: datetime, kinds: Collection[str] = ()
) -> IdeaCall | None:
    """Write ``thesis`` into the idea ledger as a call at ``at``, unless it is there already
    (H14: an idea is written at the first cycle its own checks pass). An analyst's call carries
    the ``kinds`` of the event lines its draft cites (D189)."""
    conid = thesis.instrument.conid
    if conid is None or thesis.thesis_id in ledger_repo.called_theses(store):
        return None
    drafted = analyst_repo.draft_for_thesis(store, thesis.thesis_id)
    tags = () if drafted is None else event_tags(json.loads(drafted[0].facts), kinds)
    # The analyst's segment is its model and prompt hash (D128); the owner's ideas are his own.
    segment = analyst_repo.thesis_segments(store).get(thesis.thesis_id, thesis.source.value)
    return ledger_repo.record_call(
        store,
        IdeaCall(
            thesis_id=thesis.thesis_id,
            conid=conid,
            symbol=thesis.instrument.symbol,
            source=thesis.source,
            segment=segment,
            event_tags=tags,
            rises=not thesis.falls,
            target=thesis.target,
            invalidation=thesis.invalidation,
            horizon=thesis.horizon,
            probability=ledger_repo.probability(store, thesis.thesis_id),
            known_at=at,
        ),
    )


def _slot(thesis: Thesis, size: Decimal | None = None) -> Slot:
    instrument = thesis.instrument
    committed = size if size is not None else thesis.size_base
    assert instrument.conid is not None  # a slot is a pinned thesis
    assert committed is not None  # and carries its size
    return Slot(
        conid=instrument.conid,
        size_base=committed,
        sector=instrument.sector,
        country=instrument.country,
        currency=instrument.currency,
    )
