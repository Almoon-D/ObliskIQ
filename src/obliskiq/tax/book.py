"""The live tax book: the account's fills become lots, under the active jurisdiction's policy
(MASTER_PLAN §5.16, DECISIONS D74, D110, D222).

Session 4b's :class:`~obliskiq.tax.lots.LotEngine` is the engine; this module feeds it the fills
the broker reported, in the order they were made, and saves its whole state after each one
(``store/lots.py``): the open lots, the loss windows a purchase may still take, the ledger and the
lot numbering, together with the fill and the realisations it made. A restart reloads that state;
a fill is taken once.

**Whose trades count** depends on the account. On a real one, every trade in it: the law takes the
units a taxpayer sells for the first ones that taxpayer bought (LIRPF art. 37.2), whoever sent the
order, so a trade the owner makes by hand moves the lots of the same security the bot holds. What
the owner holds at other brokers counts there too, and this book does not see it. A paper account
owes no tax: its record rehearses that of the managed book, so it takes the trades the book's cash
counts, the bot's own but the owner's connectivity conversions (``execution/capped_book.py``), and
the rest are recorded ``outside`` and move nothing.

* **A security's fill** opens lots (a buy) or consumes them first in, first out (a sale). Its cost
  or proceeds include the commission (LIRPF art. 35) and are valued in the base currency at the
  rate of the trade date: a conversion's own price, else the rate the ledger gave that day
  (``fx_rates``).
* **A foreign currency** is kept as lots when the policy says so (``currency_lots``): it is
  acquired when it comes in (a conversion into it, a sale's proceeds) at its base value that day,
  and disposed of when it goes out (a conversion back, a payment for a purchase) at its base value
  that day; the difference is a gain or a loss. Currency paid out of a balance the book holds no
  lots for (cash the account had before the bot, until it is entered) is noted, never invented.
* **What the account held before the first trade** and **its dividends and interest**
  (``tax/entries.py``) stand in their place among the fills. The owner enters or classifies them
  after the fact, so each one learned, or cancelled, works the record out again.
* **A split** (``store/share_changes.py``) puts the lots on the new shares, in its place among the
  fills: it is no sale, so no lot's cost or date moves. The fraction of a share a reverse split
  leaves stays in the lots: what the broker pays for it is not in its fills. When one is learned
  after a trade of the new shares was taken as one of the old, the record is worked out again from
  its fills, and the store says so.
* **What the book cannot account for** — an instrument without tax facts, a day without a rate, a
  sale of units it holds no lots for (an unmanaged holding) — is recorded ``incomplete`` with why,
  and the security's lots are then incomplete: the hooks report it rather than answer from them.

**The simulated book** (shadow) has lots too, so that its sales answer to the same rules as the
broker's: worked out from its own fills each time they are asked for, and saved nowhere.

:meth:`TaxBook.rebuild` works a paper account's whole record out again from its fills, for the
owner. A real account's is worked out again for nothing but a split, an opening lot or income
learned late, and never when that would lose a fill it counted. A year already settled is opened and
settled again with it; on a real account the pass says so, for a return may rest on it.

The decision hooks (``tax_cost``, ``wash_sale_conflict``, ``harvestable_losses`` and the trial of
several sales) are served from these lots through :class:`TaxHooks`. Years settle once the year is
over and no loss window opened in it can still move a loss out of it.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Final

from ..capital.marks import StoreMarks
from ..config.schema import ObliskConfig
from ..config.schema_universe import UniverseConfig
from ..domain.enums import AssetClass
from ..domain.orders import ExecutionMode, Fill, OrderSide
from ..domain.share_change import ShareChange, fill_since, whole
from ..domain.tax import (
    OpeningLot,
    ProposedTrade,
    Realisation,
    SecurityIdentity,
    SecurityKind,
    TaxLot,
    TaxYearSummary,
    currency_identity,
)
from ..errors import TaxError
from ..execution.account import CashRead
from ..execution.capped_book import is_test_conversion
from ..execution.fill_cash import conversion_fee, pair_of
from ..execution.instruments import InstrumentDirectory
from ..execution.modes import Profile
from ..jurisdiction.tax import TaxPolicy
from ..logging_setup import get_logger
from ..store import fx as fx_repo
from ..store import lots as lots_repo
from ..store import orders as orders_repo
from ..store import share_changes as change_repo
from ..store import tax_entries as entry_repo
from ..store import theses as thesis_repo
from ..store.db import Store
from ..store.fx import FxRate
from ..store.lots import FillOutcome, TakenFill, TaxState
from ..store.tax_entries import EntryKind, IncomeFlow, TakenEntry
from ..store.worker import StoreWorker
from ..util.timeutil import utc_now
from .entries import arrived, counted, ledger_event, left_out, start_of, units_bought
from .lots import HarvestableLoss, LotEngine, TaxCostEstimate, WashSaleConflict

log = get_logger("tax.book")

ZERO = Decimal(0)

#: The tax kind of each traded asset class; anything else has no tax rule here.
_KINDS = {
    AssetClass.STOCK: SecurityKind.SHARE,
    AssetClass.ETF: SecurityKind.ETF,
    # An ETC is a debt security (secured notes), not a share of a fund: Session 4c's
    # pre-registration taxed it as one (research/preregistrations/core-allocation.md, GOLD).
    AssetClass.ETC: SecurityKind.BOND,
    AssetClass.FUND: SecurityKind.FUND,
    AssetClass.BOND: SecurityKind.BOND,
    AssetClass.OPTION: SecurityKind.OPTION,
}

#: The earliest stamp: every fill is after it.
_EPOCH = datetime.min.replace(tzinfo=UTC)
#: Who works the record out again after a split, an opening lot or income learned late.
TAX_BOOK_ACTOR: Final = "the tax book"

#: What the record is worked out from, in order.
type _Event = Fill | ShareChange | OpeningLot | IncomeFlow
#: The letter before each entry's number: an opening lot's, a cash flow's (``capital/flows.py``).
_ENTRY_LETTER: Final[Mapping[EntryKind, str]] = {"opening": "L", "flow": "F"}


@dataclass(frozen=True, slots=True)
class TaxFacts:
    """What the tax rules need to know of one listed instrument: its ISIN and, for a fund, its
    issuer and the index it tracks (homogeneity and swap partners)."""

    conid: int
    isin: str
    issuer: str | None
    tracked_index: str | None


def universe_tax_facts(universe: UniverseConfig) -> dict[int, TaxFacts]:
    """The tax facts of every pinned universe instrument that declares its ISIN, by conid."""
    return {
        declared.conid: TaxFacts(
            conid=declared.conid,
            isin=declared.attributes.isin,
            issuer=declared.attributes.issuer,
            tracked_index=declared.attributes.tracked_index,
        )
        for declared in universe.instruments
        if declared.conid is not None and declared.attributes.isin is not None
    }


def tax_kind(asset_class: AssetClass) -> SecurityKind | None:
    """What the tax rules take an asset class for; ``None``: no tax rule here."""
    return _KINDS.get(asset_class)


def security_key(conid: int) -> str:
    """How the live book names a contract as a security."""
    return str(conid)


def identity_of(
    conid: int, directory: InstrumentDirectory, facts: Mapping[int, TaxFacts]
) -> SecurityIdentity | None:
    """What the tax rules need to know of ``conid``; ``None`` when it is not known."""
    instrument = directory.describe(conid)
    known = facts.get(conid)
    kind = None if instrument is None else _KINDS.get(instrument.asset_class)
    if instrument is None or known is None or kind is None:
        return None
    try:
        return SecurityIdentity(
            key=security_key(conid),
            kind=kind,
            isin=known.isin,
            issuer=known.issuer,
            tracked_index=known.tracked_index,
            listed=True,
        )
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class YearChange:
    """A settled year worked out again: the tax it owed and the tax it owes."""

    tax_year: int
    before: Decimal
    after: Decimal


@dataclass
class CatchUp:
    """What one pass over the new fills did."""

    applied: list[str] = field(default_factory=list)
    incomplete: list[str] = field(default_factory=list)
    outside: list[str] = field(default_factory=list)
    waiting: str | None = None
    settled: list[int] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    #: The settled years of a real account whose tax is no longer what it was.
    changed_years: list[YearChange] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _Taken:
    """What taking one fill made: ``engine`` is the engine after it, ``None`` when the fill left
    it as it was."""

    fill: TakenFill
    engine: LotEngine | None = None
    realisations: tuple[Realisation, ...] = ()
    notes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Rebuild:
    """A record worked out again beside the one it replaces: the saved states, how many fills each
    record applied, could not account for and left outside, and the income the new one could not
    value that the saved one did not know of."""

    before: TaxState
    after: TaxState
    outcomes_before: Mapping[str, int]
    outcomes_after: Mapping[str, int]
    waiting: str | None
    uncounted: tuple[str, ...]


class TaxHooks:
    """The decision hooks over a copy of a book's lots: nothing asked here changes them."""

    def __init__(self, engine: LotEngine, incomplete: frozenset[str]) -> None:
        self._engine = engine
        self._incomplete = incomplete

    def complete(self, conid: int, units: Decimal) -> bool:
        """Whether the lots account for ``units`` of ``conid`` (and none of its fills was
        incomplete), the fraction of a share a split left aside: only then do the hooks answer for
        it."""
        key = security_key(conid)
        if key in self._incomplete:
            return False
        try:
            self._engine.identity(key)
        except TaxError:
            return False
        held = self._engine.quantity(key)
        return units in (held, whole(held))

    def lots(self, conid: int) -> tuple[TaxLot, ...]:
        return self._engine.lots(security_key(conid))

    def basis(self, conid: int) -> Decimal:
        """What selling every unit of ``conid`` counts against: its lots' cost and the losses
        they carry (the core sells first from the vehicle with the smaller gain for its value)."""
        return self._engine.basis(security_key(conid))

    def tax_cost(self, conid: int, *, units: Decimal, price: Decimal, on: date) -> TaxCostEstimate:
        """The tax selling ``units`` at ``price`` (base currency, before costs) adds to the year."""
        trade = ProposedTrade(
            security=security_key(conid), side="sell", quantity=units, price=price, on=on
        )
        return self._engine.tax_cost(trade)

    def trial_tax(self, sales: Sequence[tuple[int, Decimal, Decimal]], *, on: date) -> Decimal:
        """The tax ``sales`` (conid, units, price) add to the year made together, in order."""
        return self._engine.trial_tax(
            [
                ProposedTrade(
                    security=security_key(conid), side="sell", quantity=units, price=price, on=on
                )
                for conid, units, price in sales
            ]
        )

    def purchase_defers_loss(self, conid: int, on: date) -> bool:
        """Whether buying ``conid`` on ``on`` would take a loss the wash-sale rule still holds
        open (the two-month rule)."""
        key = security_key(conid)
        try:
            return self._engine.purchase_defers_loss(key, on)
        except TaxError:
            return False

    def wash_sale_conflict(
        self, conid: int, *, side: OrderSide, units: Decimal, price: Decimal, on: date
    ) -> WashSaleConflict | None:
        trade = ProposedTrade(
            security=security_key(conid),
            side="buy" if side is OrderSide.BUY else "sell",
            quantity=units,
            price=price,
            on=on,
        )
        return self._engine.wash_sale_conflict(trade)

    def harvestable_losses(
        self, prices: Mapping[int, Decimal], *, on: date
    ) -> tuple[HarvestableLoss, ...]:
        return self._engine.harvestable_losses(
            {security_key(conid): price for conid, price in prices.items()}, on=on
        )

    def provisional(self, tax_year: int) -> TaxYearSummary:
        return self._engine.ledger.provisional(tax_year)


class TaxBook:
    """The account's lots on the live path, kept in step with its fills."""

    def __init__(
        self,
        settings: ObliskConfig,
        policy: TaxPolicy,
        *,
        worker: StoreWorker,
        directory: InstrumentDirectory,
        broker_profile: Profile | None,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        """``broker_profile``: whose account the fills are of, a paper or a live one."""
        self._policy = policy
        self._paper = broker_profile == "paper"
        self._real = broker_profile == "live"
        self._worker = worker
        self._directory = directory
        self._now = now
        self._base = settings.account.base_currency
        self._pairs = tuple(settings.execution.currency.pairs)
        self._facts = universe_tax_facts(settings.universe)
        self._rate_age = settings.scoreboard.max_mark_age_days

    @property
    def policy(self) -> TaxPolicy:
        return self._policy

    # ── the engine ──

    def _identity(self, key: str) -> SecurityIdentity | None:
        if key.startswith("CCY:"):
            return currency_identity(key.removeprefix("CCY:"))
        if not key.isdigit():
            return None
        return identity_of(int(key), self._directory, self._facts)

    def _engine_from(self, state: TaxState) -> LotEngine:
        keys = {lot.security for lot in state.lots} | {w.security for w in state.windows}
        identities = []
        for key in sorted(keys):
            identity = self._identity(key)
            if identity is None:
                raise TaxError(f"the saved lots hold {key}, which no tax facts describe any more")
            identities.append(identity)
        engine = LotEngine(self._policy, identities)
        engine.ledger.restore(state.ledger)
        engine.restore(state.lots, windows=state.windows, sequence=state.sequence)
        return engine

    async def _read_pinned_shares(self) -> None:
        """The tax facts of the shares a thesis pinned outside the universe file: their theses
        carry the ISIN the lots are kept by."""
        for share in await self._worker.run(thesis_repo.pinned_shares):
            if share.isin is not None:  # a listed stock without one trades in shadow alone
                self._facts[share.conid] = TaxFacts(share.conid, share.isin, None, None)

    async def engine(self) -> LotEngine:
        """The engine as saved."""
        await self._read_pinned_shares()
        return self._engine_from(await self._worker.run(lots_repo.load_tax_state))

    async def hooks(self, mode: ExecutionMode) -> TaxHooks:
        """The decision hooks over the lots of ``mode``'s book: the saved ones, or in shadow those
        its simulated fills make."""
        if mode is ExecutionMode.SHADOW:
            return await self._simulated_hooks()
        engine = await self.engine()
        taken = await self._worker.run(lots_repo.taken_fills)
        fills = {f.execution_id: f for f in await self._worker.run(_all_fills)}
        incomplete = frozenset(
            security_key(fills[e].conid)
            for e, t in taken.items()
            if t.outcome == "incomplete" and e in fills
        )
        return TaxHooks(engine, incomplete)

    async def _simulated_hooks(self) -> TaxHooks:
        await self._read_pinned_shares()
        engine = LotEngine(self._policy, ())
        incomplete: set[str] = set()
        fills = [fill for fill in await self._worker.run(_all_fills) if fill.simulated]
        for event in _in_order(fills, await self._worker.run(_all_changes)):
            if isinstance(event, ShareChange):
                engine = self._split(engine, event)
                continue
            assert isinstance(event, Fill)  # a simulated book has no entries
            made = await self._take(engine, event, None)
            if isinstance(made, str) or made.engine is None:  # one that waits is asked again
                incomplete.add(security_key(event.conid))
            else:
                engine = made.engine
        self._settle(engine)
        return TaxHooks(engine, frozenset(incomplete))

    def _state(self, engine: LotEngine) -> TaxState:
        return TaxState(
            lots=engine.lots(),
            windows=engine.loss_windows(),
            ledger=engine.ledger.snapshot(),
            sequence=engine.sequence,
        )

    # ── fills ──

    async def note_rates(self, cash: CashRead) -> int:
        """Record the day's rates to the base currency from a ledger read: the rates a fill of
        that day is valued at."""
        rates = [
            FxRate(
                currency=line.currency,
                on=cash.observed_at.date(),
                rate_to_base=line.rate_to_base,
                source="ibkr ledger",
                observed_at=cash.observed_at,
            )
            for line in cash.lines
            if line.currency != self._base
            and line.rate_to_base is not None
            and line.rate_to_base > ZERO
        ]
        return await self._worker.run(fx_repo.record_rates, rates) if rates else 0

    async def catch_up(self) -> CatchUp:
        """Take every fill and every split not taken yet, oldest first; settle the years that are
        over. An opening lot, income or a split learned late works the whole record out again."""
        outcome = CatchUp()
        before: TaxState | None = None
        why = await self._learned_late()
        if why is not None:
            made_again = await self._again(actor=TAX_BOOK_ACTOR, reason=why, save=True)
            before = made_again.before
            outcome.notes.append(f"the record was worked out again: {why}")
            outcome.incomplete += made_again.uncounted
        engine = await self.engine()
        taken = await self._worker.run(lots_repo.taken_fills)
        split = set(await self._worker.run(lots_repo.taken_changes))
        fills = [
            fill
            for fill in await self._worker.run(_all_fills)
            if not fill.simulated and fill.execution_id not in taken
        ]
        changes = await self._worker.run(_all_changes)
        own = await self._own_fills()
        for event in _in_order(fills, [c for c in changes if c.change_id not in split]):
            if isinstance(event, ShareChange):
                assert event.change_id is not None  # read from the store
                engine = self._split(engine, event)
                await self._worker.run(
                    lots_repo.record_taken_change,
                    event.change_id,
                    state=self._state(engine),
                    at=self._now(),
                )
                split.add(event.change_id)
                outcome.notes.append(f"conid {event.conid}'s lots are on its new shares")
                continue
            assert isinstance(event, Fill)  # the entries come in with the whole record
            # One the broker listed after the lots went on the new shares goes in on those.
            mine = [c for c in changes if c.change_id in split and c.conid == event.conid]
            fill = fill_since(event, mine)
            made = await self._take(engine, fill, own)
            if isinstance(made, str):
                outcome.waiting = made
                break
            await self._worker.run(
                lots_repo.record_taken_fill,
                made.fill,
                state=None if made.engine is None else self._state(made.engine),
                realisations=made.realisations,
            )
            engine = made.engine or engine
            if made.fill.outcome == "applied":
                outcome.applied.append(fill.execution_id)
                outcome.notes += made.notes
            elif made.fill.outcome == "outside":
                outcome.outside.append(fill.execution_id)
            else:
                outcome.incomplete.append(f"{fill.execution_id}: {made.fill.detail}")
        outcome.settled = await self._settle_due(engine)
        if before is not None and not self._paper:
            outcome.changed_years = _changed_years(before, engine)
        return outcome

    async def _learned_late(self) -> str | None:
        """Why the record must be worked out again; ``None`` while it stands."""
        reasons: list[str] = []
        late = await self._worker.run(_split_late)
        if late:
            reasons.append(
                f"{', '.join(late)} split before a trade the lots took as one of its old shares"
            )
        held, flows = await self._worker.run(_entries)
        known = {one.key for one in await self._worker.run(entry_repo.taken_entries)}
        now = {*map(_key, held), *map(_key, flows)}
        for keys, what in ((now - known, "entered"), (known - now, "cancelled")):
            if keys:
                named = (f"{_ENTRY_LETTER[kind]}{number}" for kind, number in sorted(keys))
                reasons.append(f"{', '.join(named)} {what}")
        return "; ".join(reasons) or None

    async def rebuild(self, *, actor: str, reason: str, save: bool) -> Rebuild:
        """A paper account's record worked out again from every recorded fill, as if none had been
        taken; ``save`` puts it in the place of the saved one, whole. Refused on a real account,
        whose record a return may already rest on."""
        if not self._paper:
            raise TaxError("only a paper account's tax record can be worked out again")
        return await self._again(actor=actor, reason=reason, save=save)

    # ── what the account held before ──

    async def with_openings(self, openings: Sequence[OpeningLot]) -> Rebuild:
        """The record as it would be with ``openings`` for its opening lots; nothing is saved.
        Refused but on the real account: a paper one's record is the managed book's alone."""
        if not self._real:
            raise TaxError(
                "opening lots are the real account's: a paper account's tax record holds the "
                "bot's own trades only"
            )
        return await self._again(
            actor=TAX_BOOK_ACTOR, reason="a trial", save=False, openings=openings
        )

    def _open(
        self, engine: LotEngine, opening: OpeningLot, changes: Sequence[ShareChange]
    ) -> TakenEntry:
        """Put ``opening`` into ``engine`` as the purchase it was."""
        if self._paper:
            why = "held by the account, not by the managed book: left out on paper"
            return TakenEntry(*_key(opening), "outside", why, self._now())
        identity = self._identity(opening.security)
        if identity is None:
            raise TaxError(
                f"opening lot L{opening.opening_id} holds {opening.security}, which no tax facts "
                "describe"
            )
        if identity.kind is SecurityKind.CURRENCY and not self._policy.currency_lots:
            raise TaxError(f"the tax profile keeps no lots of a currency: {opening.security}")
        mine = [c for c in changes if security_key(c.conid) == opening.security]
        engine.register(identity)
        engine.acquire(
            identity.key,
            on=opening.acquired_on,
            quantity=units_bought(opening, mine),
            cost=opening.cost,
        )
        return TakenEntry(*_key(opening), "applied", "applied", self._now())

    async def _receive(self, engine: LotEngine, item: IncomeFlow) -> TakenEntry:
        """Put ``item`` into ``engine``'s ledger, and into its currency's lots."""
        why = left_out(item, paper=self._paper)
        if why is not None:
            return TakenEntry(*_key(item), "outside", why, self._now())
        currency, day = item.flow.currency, item.received_on
        rate = await self._worker.run(
            lambda store: StoreMarks(
                store, base=self._base, max_age_days=self._rate_age, as_of=day
            ).rate(currency, day)
        )
        if rate is None:
            why = (
                f"no {currency} rate was recorded in the {self._rate_age} days to "
                f"{day.isoformat()}, when it was paid"
            )
            return TakenEntry(*_key(item), "incomplete", why, self._now())
        income, detail = counted(item, rate, self._policy)
        engine.ledger.record_income(ledger_event(item, income))
        if currency != self._base and (left := arrived(item)) > ZERO:
            self._take_in(engine, currency, left, left * rate, day)
        return TakenEntry(*_key(item), "applied", detail, self._now(), income)

    async def _again(
        self,
        *,
        actor: str,
        reason: str,
        save: bool,
        openings: Sequence[OpeningLot] | None = None,
    ) -> Rebuild:
        """The record worked out again from everything recorded, with ``openings`` in the place of
        the opening lots entered when they are given. Refused on a real account when a fill it
        counted would no longer count: what described it is gone, and a return may rest on it."""
        before = await self._worker.run(lots_repo.load_tax_state)
        taken = await self._worker.run(lots_repo.taken_fills)
        await self._read_pinned_shares()
        own = await self._own_fills()
        engine = LotEngine(self._policy, ())
        waiting: str | None = None
        made: list[_Taken] = []
        split: list[int] = []
        entries: list[TakenEntry] = []
        fills = [fill for fill in await self._worker.run(_all_fills) if not fill.simulated]
        changes = await self._worker.run(_all_changes)
        entered, flows = await self._worker.run(_entries)
        held = entered if openings is None else openings
        for event in _in_order(fills, changes, held, flows):
            if isinstance(event, ShareChange):
                assert event.change_id is not None  # read from the store
                engine = self._split(engine, event)
                split.append(event.change_id)
                continue
            if isinstance(event, OpeningLot):
                entries.append(self._open(engine, event, changes))
                continue
            if isinstance(event, IncomeFlow):
                entries.append(await self._receive(engine, event))
                continue
            one = await self._take(engine, event, own)
            if isinstance(one, str):
                waiting = one  # the next heartbeat takes it and what came after it
                break
            made.append(one)
            engine = one.engine or engine
        after = self._state(engine)
        lost = [
            one.fill.execution_id
            for one in made
            if one.fill.outcome != "applied"
            and (was := taken.get(one.fill.execution_id)) is not None
            and was.outcome == "applied"
        ]
        if lost and not self._paper:
            raise TaxError(
                f"the tax record was not worked out again ({reason}): it would no longer count "
                f"{len(lost)} trade(s) it counted, {lost[0]} first"
            )
        known = {one.key: one.outcome for one in await self._worker.run(entry_repo.taken_entries)}
        if save:
            await self._worker.run(
                lots_repo.record_tax_rebuild,
                [(one.fill, one.realisations) for one in made],
                changes=split,
                entries=entries,
                state=after,
                at=self._now(),
                actor=actor,
                reason=reason,
            )
        return Rebuild(
            before=before,
            after=after,
            outcomes_before=Counter(fill.outcome for fill in taken.values()),
            outcomes_after=Counter(one.fill.outcome for one in made),
            waiting=waiting,
            uncounted=tuple(
                f"{_ENTRY_LETTER[one.entry]}{one.entry_id}: {one.detail}"
                for one in entries
                if one.outcome == "incomplete" and known.get(one.key) != "incomplete"
            ),
        )

    @staticmethod
    def _split(engine: LotEngine, change: ShareChange) -> LotEngine:
        """``engine`` with the lots of the security on its new shares."""
        after = engine.copy()
        after.change_shares(
            security_key(change.conid), new=change.new_shares, old=change.old_shares
        )
        return after

    async def _own_fills(self) -> frozenset[str] | None:
        """The executions that count on a paper account; ``None`` on a real one, where all do."""
        return await self._worker.run(_book_executions) if self._paper else None

    async def _take(
        self, engine: LotEngine, fill: Fill, own: frozenset[str] | None
    ) -> _Taken | str:
        """What ``fill`` makes of ``engine``, which is left as it was; why, when it must wait."""

        def taken(outcome: FillOutcome, detail: str) -> TakenFill:
            return TakenFill(fill.execution_id, outcome, detail, self._now())

        if own is not None and fill.execution_id not in own:
            return _Taken(taken("outside", "not a trade of the managed book: left out on paper"))
        rate_or_why = await self._rate(fill)
        if isinstance(rate_or_why, str) and not rate_or_why.startswith("incomplete:"):
            return f"fill {fill.execution_id}: {rate_or_why}"
        trial = engine.copy()  # a fill that fails leaves the engine as it was
        try:
            if isinstance(rate_or_why, str):
                raise TaxError(rate_or_why.removeprefix("incomplete: "))
            realisations, notes = self._apply(trial, fill, rate_or_why)
        except TaxError as exc:
            return _Taken(taken("incomplete", str(exc)))
        return _Taken(
            taken("applied", "; ".join(notes) or "applied"),
            trial,
            tuple(realisations),
            tuple(notes),
        )

    async def _rate(self, fill: Fill) -> Decimal | str:
        """The rate of the fill's currency to the base on its trade date; why when it has none
        (``incomplete:`` when it never will)."""
        if pair_of(fill.conid, self._pairs) is not None:
            return Decimal(1)  # a conversion's own price values it
        instrument = self._directory.describe(fill.conid)
        if instrument is None:
            return f"incomplete: conid {fill.conid} is described by no instrument"
        if instrument.currency == self._base:
            return Decimal(1)
        day = fill.executed_at.date()
        found = await self._worker.run(fx_repo.rate_on, instrument.currency, day)
        if found is not None:
            return found.rate_to_base
        if day < self._now().date():
            return (
                f"incomplete: no {instrument.currency} rate was recorded on {day.isoformat()}, "
                "the fill's trade date"
            )
        return f"no {instrument.currency} rate recorded yet today"

    def _apply(
        self, engine: LotEngine, fill: Fill, rate: Decimal
    ) -> tuple[list[Realisation], list[str]]:
        on = fill.executed_at.date()
        pair = pair_of(fill.conid, self._pairs)
        realisations: list[Realisation] = []
        notes: list[str] = []
        if pair is not None:
            buying = fill.side is OrderSide.BUY
            moves = {pair.base: fill.quantity, pair.quote: -fill.quantity * fill.price}
            if not buying:
                moves = {currency: -amount for currency, amount in moves.items()}
            base_paid = -moves[self._base] if self._base in moves else None
            if base_paid is None:
                raise TaxError(f"the pair {pair.symbol} does not name the base currency")
            base_paid += conversion_fee(fill, pair, self._base)
            for currency, amount in moves.items():
                if currency == self._base:
                    continue
                if amount > ZERO:
                    self._take_in(engine, currency, amount, base_paid, on)
                else:
                    realisations += self._pay_out(engine, currency, -amount, -base_paid, on, notes)
            return realisations, notes
        instrument = self._directory.describe(fill.conid)
        assert instrument is not None  # _rate refused an undescribed conid already
        identity = identity_of(fill.conid, self._directory, self._facts)
        if identity is None:
            raise TaxError(
                f"conid {fill.conid} has no tax facts (an ISIN in its universe attributes)"
            )
        engine.register(identity)
        key = identity.key
        value = fill.quantity * fill.price * instrument.multiplier
        commission = fill.commission or ZERO
        foreign = instrument.currency != self._base
        if fill.side is OrderSide.BUY:
            paid = value + commission
            cost = paid * rate
            if foreign:
                realisations += self._pay_out(engine, instrument.currency, paid, cost, on, notes)
            engine.acquire(key, on=on, quantity=fill.quantity, cost=cost)
            return realisations, notes
        held = engine.quantity(key)
        if fill.quantity > held:
            raise TaxError(
                f"a sale of {fill.quantity} of conid {fill.conid} exceeds the {held} the lots "
                "hold (units the bot did not buy)"
            )
        received = value - commission
        proceeds = max(received * rate, ZERO)
        realisations += engine.dispose(key, on=on, quantity=fill.quantity, proceeds=proceeds)
        if foreign and received > ZERO:
            self._take_in(engine, instrument.currency, received, proceeds, on)
        return realisations, notes

    def _take_in(
        self, engine: LotEngine, currency: str, amount: Decimal, cost: Decimal, on: date
    ) -> None:
        """Foreign currency coming in: a currency lot, when the policy keeps them."""
        if not self._policy.currency_lots:
            return
        identity = currency_identity(currency)
        engine.register(identity)
        engine.acquire(identity.key, on=on, quantity=amount, cost=max(cost, ZERO))

    def _pay_out(
        self,
        engine: LotEngine,
        currency: str,
        amount: Decimal,
        proceeds: Decimal,
        on: date,
        notes: list[str],
    ) -> list[Realisation]:
        """Foreign currency going out: its lots consumed first in, first out at ``proceeds``."""
        if not self._policy.currency_lots:
            return []
        identity = currency_identity(currency)
        engine.register(identity)
        held = engine.quantity(identity.key)
        used = min(held, amount)
        if used < amount:
            notes.append(
                f"{amount - used} {currency} paid from a balance with no lots: its gain or loss "
                "is not computed"
            )
        if used <= ZERO:
            return []
        share = max(proceeds, ZERO) * used / amount
        return list(engine.dispose(identity.key, on=on, quantity=used, proceeds=share))

    def _settle(self, engine: LotEngine) -> list[int]:
        """Settle every year that is over and that no open loss window can still change."""
        today = self._now().date()
        settled: list[int] = []
        for year in engine.ledger.years_with_activity():
            if year >= today.year:
                break
            if any(w.sold_on.year == year and w.closes_on >= today for w in engine.loss_windows()):
                break
            engine.ledger.settle(year)
            settled.append(year)
        return settled

    async def _settle_due(self, engine: LotEngine) -> list[int]:
        """:meth:`_settle`, saved."""
        settled = self._settle(engine)
        if settled:
            await self._worker.run(
                lots_repo.save_tax_state, self._state(engine), saved_at=self._now()
            )
        return settled


def _book_executions(store: Store) -> frozenset[str]:
    """The executions of the trades the managed book's cash counts."""
    return frozenset(
        entry.fill.execution_id
        for entry in orders_repo.intent_fills(store)
        if not is_test_conversion(entry)
    )


def _all_fills(store: Store) -> list[Fill]:
    """Every recorded fill, oldest first."""
    return orders_repo.fills_between(store, since=_EPOCH, as_of=datetime.max.replace(tzinfo=UTC))


def _all_changes(store: Store) -> list[ShareChange]:
    """Every recorded split."""
    return [change for found in change_repo.changes(store).values() for change in found]


def _split_late(store: Store) -> list[str]:
    """The securities whose split the lots are not on yet, though they took a trade of its new
    shares."""
    done = lots_repo.taken_changes(store)
    ahead = [change for change in _all_changes(store) if change.change_id not in done]
    if not ahead:
        return []
    taken = lots_repo.taken_fills(store)
    traded = [
        fill
        for fill in _all_fills(store)
        if (one := taken.get(fill.execution_id)) is not None and one.outcome != "outside"
    ]
    return [
        f"conid {change.conid}"
        for change in ahead
        if any(f.conid == change.conid and f.executed_at >= change.effective_at for f in traded)
    ]


def _entries(store: Store) -> tuple[list[OpeningLot], list[IncomeFlow]]:
    """The opening lots and the income the record counts, in the order they were entered."""
    held = [one for one in entry_repo.openings(store) if one.cancelled_at is None]
    return held, entry_repo.income_flows(store)


def _key(entry: OpeningLot | IncomeFlow) -> tuple[EntryKind, int]:
    """How ``entry`` is known: its kind and its number, zero for one not recorded yet."""
    if isinstance(entry, OpeningLot):
        return "opening", entry.opening_id or 0
    return "flow", entry.flow_id


def _changed_years(before: TaxState, engine: LotEngine) -> list[YearChange]:
    """The years settled in ``before`` whose tax ``engine``'s ledger no longer says."""
    settled = {one.tax_year: one for one in engine.ledger.settled()}
    changed: list[YearChange] = []
    for was in before.ledger.settled:
        now = settled.get(was.tax_year) or engine.ledger.provisional(was.tax_year)
        if now.tax_due != was.tax_due:
            changed.append(YearChange(was.tax_year, was.tax_due, now.tax_due))
    return changed


def _in_order(
    fills: Sequence[Fill],
    changes: Sequence[ShareChange],
    openings: Sequence[OpeningLot] = (),
    income: Sequence[IncomeFlow] = (),
) -> list[_Event]:
    """The fills, oldest first, with each split before the first fill on the new shares and each
    opening lot and income before the fills of its day."""
    # One moment's openings come before its splits, and those before its income; each in the order
    # it was recorded.
    ahead: list[tuple[datetime, _Event]] = [
        *((start_of(one.acquired_on), one) for one in openings),
        *((one.effective_at, one) for one in sorted(changes, key=lambda c: c.change_id or 0)),
        *((start_of(one.received_on), one) for one in income),
    ]
    ahead.sort(key=lambda entry: entry[0])
    events: list[_Event] = []
    place = 0
    for fill in fills:
        while place < len(ahead) and ahead[place][0] <= fill.executed_at:
            events.append(ahead[place][1])
            place += 1
        events.append(fill)
    return [*events, *(event for _, event in ahead[place:])]
