"""The capital allocation rule on the live account (DECISIONS D65, D149, D155, D156; MASTER_PLAN
§5.19; research/preregistrations/scoreboard.md "Capital").

Shares are of investable capital. On the live account each layer's share is its latest
``allocation_events`` row, which only the scoreboard's monthly run writes, by these rules and with
every change audited; no step needs an owner command:

* **The stock book** takes its first share on a sufficient outcome and its activation condition,
  then steps up at its looks when the pooled re-test is still sufficient, no gap breach is
  outstanding and the live-account minimums of months and closed positions are met; never above
  investable capital less the cash floor. Paper months and the twin count for nothing.
* **Any other layer** with a sufficient outcome takes a share of its sleeve's budget and steps the
  same way, to the sleeve's budget at most.
* **The thesis book** takes the owner's exploration share while its paper record is not below
  H13's boundary, steps by H13's looks on its live record, and goes back to shadow below one.
* **A twin breach** sends a layer back to shadow, and its share to zero.
* **The reserve** (the core) holds whatever the layers do not, less the cash floor; what the
  thesis book holds or has approved is taken from it as it is committed (:func:`reserve_budget`).

The rule's numbers are the pre-registrations', handed in as :class:`StepRule`: this module is read
by the live decision path, which never reads research (DECISIONS D64).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final

from ..config.schema import ObliskConfig
from ..domain.orders import ExecutionMode, Sleeve
from ..domain.thesis import Thesis, ThesisState
from ..store import scoreboard as repo
from ..store import theses as thesis_repo
from ..store.db import Store
from ..store.worker import StoreWorker
from .budgets import Allocation, SleeveBudgets, book_allocation
from .managed import CapitalView

ZERO = Decimal(0)
ONE = Decimal(1)

#: The layers whose shares the rule sets by name; any other is a registry entry's id.
STOCK_BOOK: Final = "stock_book"
THESIS_BOOK: Final = "thesis_book"
#: Between a registry layer's sleeve and its id in its allocation key.
LAYER_SEPARATOR: Final = ":"
#: The actor of every change the rule makes.
ALLOCATION_ACTOR: Final = "allocation rule"

#: The modes of the live account.
LIVE_MODES: Final = frozenset(mode for mode in ExecutionMode if mode.real_money)


@dataclass(frozen=True, slots=True)
class StepRule:
    """Where a layer's share starts, how it steps and what a step needs (the layer's
    pre-registration's, else the scoreboard's)."""

    first: Decimal
    step: Decimal
    ceiling: Decimal
    every_months: int
    min_months_first: int
    min_months_between: int
    min_closed_first: int
    min_closed_between: int


@dataclass(frozen=True, slots=True)
class StepEvidence:
    """What the rule reads at a look. ``retest_sufficient`` is ``None`` when the pooled re-test
    could not be run (it then counts as not sufficient: an untested gate never passes)."""

    sufficient: bool
    activation: bool
    twin_breached: bool
    gap_breach_outstanding: bool
    live_months: int
    months_since_step: int
    closed: int
    closed_since_step: int
    steps_taken: int
    retest_sufficient: bool | None


@dataclass(frozen=True, slots=True)
class ShareDecision:
    """The share a look leaves a layer with, and why."""

    share: Decimal
    changed: bool
    reason: str


def step_share(current: Decimal, rule: StepRule, evidence: StepEvidence) -> ShareDecision:
    """The share of a layer whose capital follows a sufficient test: its first share, a step at a
    look, a return to zero on a twin breach, or no change."""
    if evidence.twin_breached:
        return ShareDecision(
            ZERO, current != ZERO, "its twin breached its boundary: back to shadow"
        )
    if not evidence.sufficient or not evidence.activation:
        missing = "a sufficient outcome" if not evidence.sufficient else "its activation condition"
        return ShareDecision(ZERO, current != ZERO, f"no share without {missing}")
    if current == ZERO:
        return ShareDecision(
            rule.first, True, "a sufficient outcome and its activation condition: its first share"
        )
    first = evidence.steps_taken == 0
    months_needed = rule.min_months_first if first else rule.min_months_between
    closed_needed = rule.min_closed_first if first else rule.min_closed_between
    closed_seen = evidence.closed if first else evidence.closed_since_step
    blockers: list[str] = []
    if current >= rule.ceiling:
        blockers.append("it is at its ceiling")
    if evidence.months_since_step < rule.every_months:
        blockers.append(
            f"{evidence.months_since_step} live months since its last change, a look every "
            f"{rule.every_months}"
        )
    months_seen = evidence.live_months if first else evidence.months_since_step
    if months_seen < months_needed:
        blockers.append(f"fewer than {months_needed} live-account months")
    if closed_seen < closed_needed:
        blockers.append(f"{closed_seen} closed positions, {closed_needed} needed")
    if evidence.gap_breach_outstanding:
        blockers.append("a gap breach is outstanding")
    if evidence.retest_sufficient is not True:
        blockers.append(
            "the pooled re-test could not be run"
            if evidence.retest_sufficient is None
            else "the pooled re-test is no longer sufficient"
        )
    if blockers:
        return ShareDecision(current, False, "no step: " + "; ".join(blockers))
    return ShareDecision(
        min(rule.ceiling, current + rule.step), True, "a step at its look: every condition holds"
    )


# ── the allocation the live decision path reads ──


@dataclass(frozen=True, slots=True)
class LiveShares:
    """Each layer's share of investable capital on the live account, by sleeve."""

    satellite: Decimal
    options: Decimal
    thesis: Decimal

    @classmethod
    def none(cls) -> LiveShares:
        return cls(ZERO, ZERO, ZERO)


def layer_key(sleeve: Sleeve, entry: str) -> str:
    """The allocation key of a registry entry's layer: its sleeve, then its id."""
    return f"{sleeve.value}{LAYER_SEPARATOR}{entry}"


def _sleeve_of(layer: str) -> Sleeve | None:
    if layer in (STOCK_BOOK, THESIS_BOOK):
        return Sleeve.SATELLITE
    prefix, separator, _ = layer.partition(LAYER_SEPARATOR)
    if not separator:
        return None
    try:
        return Sleeve(prefix)
    except ValueError:
        return None


def live_shares(shares: Mapping[str, Decimal]) -> LiveShares:
    """The recorded shares summed by sleeve: the stock book and the thesis book are the
    satellite's; a registry entry's layer counts toward the sleeve its key names. A key naming
    no sleeve counts toward none, so its share stays in the reserve."""
    satellite = options = ZERO
    for layer, share in shares.items():
        sleeve = _sleeve_of(layer)
        if sleeve is Sleeve.SATELLITE:
            satellite += share
        elif sleeve is Sleeve.OPTIONS:
            options += share
    return LiveShares(satellite, options, shares.get(THESIS_BOOK, ZERO))


def recorded_shares(store: Store) -> dict[str, Decimal]:
    """Each layer's latest recorded share (the store's ``allocation_events``)."""
    return repo.current_shares(store)


def live_allocation(settings: ObliskConfig, investable: Decimal, shares: LiveShares) -> Allocation:
    """What each sleeve may use of ``investable`` on the live account: the layers' recorded
    shares, within the satellite's ceiling and what the cash floor leaves; the reserve holds the
    rest."""
    budgets = settings.capital.budgets
    room = ONE - budgets.cash_floor
    satellite = min(shares.satellite, settings.capital.satellite_ceiling, room)
    options = min(shares.options, budgets.option_premium, room - satellite)
    # The thesis book's part of the satellite stays budgeted to the reserve until the book
    # commits it (reserve_budget, D159 amended).
    core = room - satellite - options + min(shares.thesis, satellite)
    return Allocation(
        investable=investable,
        core=investable * core,
        satellite=investable * satellite,
        options=investable * options,
        cash_floor=investable * budgets.cash_floor,
        thesis_book=investable * min(shares.thesis, satellite),
    )


def first_live_shares(settings: ObliskConfig, recorded: Mapping[str, Decimal]) -> LiveShares:
    """The shares the live account would trade on: the recorded ones, and for a thesis book the
    rule has given none yet the one it starts at, the owner's hunting share. Every ceiling is
    :func:`live_allocation`'s to apply. It answers what live would do; what live does reads the
    recorded shares alone (:func:`allocation_now`)."""
    share = settings.thesis.capital_share
    return live_shares(recorded if THESIS_BOOK in recorded else {**recorded, THESIS_BOOK: share})


def allocation_in(
    settings: ObliskConfig, investable: Decimal, mode: ExecutionMode, shares: LiveShares
) -> Allocation:
    """The allocation in ``mode``: shadow and paper keep the configured book share (D159); the
    live account takes ``shares``."""
    if mode not in LIVE_MODES:
        return book_allocation(settings, investable, mode)
    return live_allocation(settings, investable, shares)


async def allocation_now(
    worker: StoreWorker, settings: ObliskConfig, investable: Decimal, mode: ExecutionMode
) -> Allocation:
    """The allocation in ``mode`` now: on the live account by the rule's recorded shares (none
    recorded: the reserve holds it all)."""
    recorded = await worker.run(recorded_shares) if mode in LIVE_MODES else {}
    return allocation_in(settings, investable, mode, live_shares(recorded))


def thesis_commitment(view: CapitalView, approved: Sequence[Thesis], capital: Decimal) -> Decimal:
    """What the thesis book holds or has approved, in the base currency: its satellite and option
    holdings at their value, and what its approved theses will still take
    (:func:`approved_unfilled`)."""
    return sum(thesis_holdings(view).values(), ZERO) + approved_unfilled(view, approved, capital)


def thesis_holdings(view: CapitalView) -> dict[int, Decimal]:
    """The value of what the thesis book holds, shares and options, by conid."""
    return {
        holding.conid: holding.value or ZERO
        for holding in view.holdings
        if holding.sleeve in (Sleeve.SATELLITE, Sleeve.OPTIONS)
    }


def approved_unfilled(view: CapitalView, approved: Sequence[Thesis], capital: Decimal) -> Decimal:
    """What the ``approved`` theses (approved and not filled, of the view's mode) will still take:
    each one's size less its own holding, and together no more than the book's ``capital`` has
    left beside what it holds, for the book buys no more than that (DECISIONS D243)."""
    held = thesis_holdings(view)
    waiting = ZERO
    for thesis in approved:
        conid = thesis.instrument.conid
        waiting += unfilled(thesis, held.get(conid, ZERO) if conid is not None else ZERO)
    return min(waiting, max(ZERO, capital - sum(held.values(), ZERO)))


@dataclass(slots=True)
class Claims:
    """What the book's approved ideas will still take, by thesis, in the order they are served:
    first those whose order works, then by approval. One idea is judged beside those before it,
    so two that do not fit together do not keep each other out."""

    waiting: dict[int, Decimal]

    def ahead(self, thesis_id: int) -> list[Decimal]:
        """The claims served before ``thesis_id``'s; every one, for an idea not approved yet."""
        found: list[Decimal] = []
        for owner, amount in self.waiting.items():
            if owner == thesis_id:
                break
            found.append(amount)
        return found


def unfilled(thesis: Thesis, holding: Decimal) -> Decimal:
    """What an approved ``thesis`` will still take beside the ``holding`` of its own."""
    return max(ZERO, (thesis.size_base or ZERO) - holding)


async def reserve_budget(
    worker: StoreWorker,
    allocation: Allocation,
    view: CapitalView,
    mode: ExecutionMode,
    *,
    today: date,
) -> Decimal:
    """The reserve's budget now: its part of the ``allocation`` in ``mode`` less what the thesis
    book holds or has approved (D159 amended, D185), plus the withdrawals whose window has not
    opened (D240). Capital no thesis has taken waits in the reserve; a thesis approved without the
    cash for it is funded by the reserve's funding sale (``capital/planner.py``)."""
    committed = await committed_now(worker, view, mode, allocation.thesis_book, today=today)
    return max(ZERO, allocation.core + view.waiting - committed)


async def committed_now(
    worker: StoreWorker, view: CapitalView, mode: ExecutionMode, capital: Decimal, *, today: date
) -> Decimal:
    """What the thesis book, of ``capital``, holds or has approved in ``mode``
    (:func:`thesis_commitment`)."""
    return thesis_commitment(view, await approved_now(worker, mode, today=today), capital)


async def approved_now(worker: StoreWorker, mode: ExecutionMode, *, today: date) -> list[Thesis]:
    """The theses approved in the book of ``mode`` and not filled yet."""
    return [
        thesis
        for thesis in await worker.run(
            thesis_repo.theses, as_of=today, states=[ThesisState.APPROVED]
        )
        if mode.shares_book(thesis.mode)
    ]


def sleeve_budget(settings: ObliskConfig, sleeve: Sleeve) -> Decimal:
    """A sleeve's configured budget, the ceiling of a layer in it."""
    return SleeveBudgets(settings.capital).share(sleeve)
