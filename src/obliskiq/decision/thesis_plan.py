"""What a survey of the thesis book reads and decides: the shared vocabulary of its rebalancer
(``rebalance_thesis.py``) and of the option a thesis may be held as (``thesis_options.py``).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from ..capital.allocation import Claims
from ..capital.managed import CapitalView
from ..capital.planner import FundingPlan
from ..capital.viability import IdeaSize
from ..domain.options import OptionPosition, ThesisOption
from ..domain.orders import ExecutionMode, Fill, OrderIntent
from ..domain.thesis import Thesis
from ..engines.fx.outlook import WHOLE, CurrencyOutlook, Kept
from ..engines.options_sleeve.thesis_link import Chosen
from ..engines.options_sleeve.zombie import OptionRisk
from ..engines.thesis.gate import Finding
from ..execution.account import CashRead
from ..store.h13 import Holdbacks
from ..store.orders import IntentFill
from .book_cash import EntryRoom
from .share_isin import FoundIsin
from .vehicle_selector import VehicleMarket

ZERO = Decimal(0)

#: Who the book's own log entries are written by.
ACTOR = "thesis book"
#: The reason an entry intent gives.
ENTRY_REASON = "thesis"
#: What the plan does with one thesis. ``fund``: it is approved and the reserve sells for it.
RESOLVE, REFUSE, EXPIRE, WAIT, FUND, ENTER, HOLD, EXIT, CLOSE = (
    "resolve",
    "refuse",
    "expire",
    "wait",
    "fund",
    "enter",
    "hold",
    "exit",
    "close",
)


@dataclass(frozen=True, slots=True)
class ThesisDecision:
    """What the plan does with one thesis this cycle, and why."""

    thesis: Thesis
    action: str
    reason: str
    findings: tuple[Finding, ...] = ()
    quantity: Decimal = ZERO
    size_base: Decimal | None = None
    held: Decimal = ZERO
    fills: tuple[Fill, ...] = ()
    #: An approved thesis whose entry has filled becomes active when the plan is applied.
    opened: bool = False
    #: The traded instrument's currency in the base, when a close was read with one.
    rate: Decimal | None = None
    #: Something to write in the thesis's log when the plan is applied (why an ``auto`` idea is
    #: not held as an option).
    note: str | None = None
    #: A thesis held as an option: the contract (``chosen`` when this cycle chose it), the
    #: sleeve's position, the underlying's price, the session's zombie reading to record and the
    #: loss to book at its detection.
    option: ThesisOption | None = None
    chosen: Chosen | None = None
    position: OptionPosition | None = None
    underlying: Decimal | None = None
    review: OptionRisk | None = None
    detected_loss: Decimal | None = None
    #: The reserve's sales that fund a thesis approved without the cash for it (``fund``).
    funding: FundingPlan | None = None
    #: What real money would do with an idea shadow or paper enters as shares (D216): recorded
    #: with its approval.
    live: IdeaSize | None = None
    #: A candidate whose own checks passed this cycle (the gate's but the slot and the size): it
    #: is written into the idea ledger when the plan is applied, once (H14, D187).
    ledger: bool = False

    @property
    def conid(self) -> int | None:
        """What the decision trades or holds: the option when there is one, else the
        instrument."""
        return self.thesis.instrument.conid if self.option is None else self.option.option_conid

    @property
    def trades(self) -> bool:
        return self.action in (ENTER, EXIT)


@dataclass(frozen=True, slots=True)
class TwinClose:
    """A twin that reached one of its thesis's exits: the underlying's price and the reason."""

    thesis_id: int
    price: Decimal
    reason: str


@dataclass
class ThesisPlan:
    """A survey of the thesis book: its capital, every open thesis's decision, and why nothing
    is entered."""

    mode: ExecutionMode
    at: datetime
    capital: Decimal | None = None
    decisions: list[ThesisDecision] = field(default_factory=list)
    blocked: str | None = None
    entries_blocked: str | None = None
    #: The securities no thesis enters now, by conid, and why (the off-hours alarm, a split that
    #: may have come).
    held: Mapping[int, str] = field(default_factory=dict)
    #: The holdings of the book valued without a quote now, each with the price taken instead.
    aged: tuple[str, ...] = ()
    #: Why new theses are entered below their size (the loss brake), when they are.
    entries_reduced: str | None = None
    #: The twins of option theses that reached one of their thesis's exits this cycle.
    twins: list[TwinClose] = field(default_factory=list)
    #: What the reserve's funding sales still working will bring, not yet counted toward an
    #: approved thesis this survey; and whether this survey already funds one (one a cycle).
    funding_credit: Decimal = ZERO
    funded: bool = False
    #: What this survey's entries take of each currency, in that currency.
    spent: dict[str, Decimal] = field(default_factory=dict)
    #: What the book holds at today's value, what its approved ideas will still take of its
    #: capital, and the premiums of those held as options whose position is not open yet, which
    #: the option pool does not count (DECISIONS D243). This survey's entries join both.
    holds: Decimal = ZERO
    claims: Claims = field(default_factory=lambda: Claims({}))
    option_premiums: Claims = field(default_factory=lambda: Claims({}))
    #: What each currency of the open theses is expected to lose against the base.
    outlooks: Mapping[str, CurrencyOutlook] = field(default_factory=dict)
    #: What each open thesis on a line in New York keeps of its price once the premium over the
    #: home share goes as expected.
    premiums: Mapping[int, Kept] = field(default_factory=dict)
    #: The home share each open thesis's conid is, or is a line in New York of.
    home_shares: Mapping[int, str] = field(default_factory=dict)
    #: For each candidate that needs an ISIN to reach the broker, the one found this survey or why
    #: none was.
    isins: Mapping[int, FoundIsin | str] = field(default_factory=dict)

    def kept(self, currency: str | None, until: date) -> Kept:
        """What ``currency`` is expected to keep of its value in the base from the survey's day
        until ``until``; no share when the survey read no outlook for it."""
        outlook = None if currency is None else self.outlooks.get(currency)
        if outlook is None:
            return Kept(None, f"no outlook was read for its currency ({currency or 'not known'})")
        return outlook.kept((until - self.at.date()).days)

    def committed_beside(self, thesis: Thesis) -> Decimal:
        """What the book's other ideas hold and will take of its capital before ``thesis``."""
        return self.holds + sum(self.claims.ahead(thesis.thesis_id), ZERO)

    def enters(self, decision: ThesisDecision) -> None:
        """Count an entry this survey makes against the ideas judged after it."""
        assert decision.size_base is not None  # an entry carries its size
        self.claims.waiting[decision.thesis.thesis_id] = decision.size_base
        if decision.option is not None:
            self.option_premiums.waiting[decision.thesis.thesis_id] = decision.size_base

    def premium(self, thesis: Thesis) -> Kept:
        """What the thesis's instrument keeps of its price once its premium goes as expected. A
        fall gains by that, which is not counted."""
        return WHOLE if thesis.falls else self.premiums.get(thesis.thesis_id, WHOLE)

    def kept_share(self, thesis: Thesis) -> Decimal | None:
        """Both, as one share of the price paid; ``None`` when nothing says one of them."""
        currency = self.kept(thesis.instrument.currency, thesis.horizon).share
        premium = self.premium(thesis).share
        return None if currency is None or premium is None else currency * premium

    def blocked_for(self, conid: int) -> str | None:
        """Why no thesis enters ``conid`` (an option's underlying) now; ``None`` when one may."""
        return self.entries_blocked or self.held.get(conid)

    @property
    def trades(self) -> list[ThesisDecision]:
        return [decision for decision in self.decisions if decision.trades]

    def render(self) -> str:
        lines = [f"thesis book ({self.mode.value}) at {self.at.isoformat()}"]
        if self.capital is not None:
            lines.append(f"  the book's capital {self.capital:.2f}")
        lines += [f"  {line}" for line in self.aged]
        if self.blocked is not None:
            lines.append(f"  nothing is decided: {self.blocked}")
        if self.entries_blocked is not None:
            lines.append(f"  no entry now: {self.entries_blocked}")
        lines += [f"  no entry in it now: {why}" for why in dict.fromkeys(self.held.values())]
        if self.entries_reduced is not None:
            lines.append(f"  smaller entries now: {self.entries_reduced}")
        if not self.decisions and self.blocked is None:
            lines.append("  no open thesis: the book holds nothing")
        for d in self.decisions:
            t = d.thesis
            trade = f" {d.quantity}" if d.trades else ""
            what = "" if d.option is None else f" as {d.option.symbol}"
            lines.append(
                f"  {t.ref} {t.instrument.symbol}{what} ({t.source.value}, {t.conviction.value}, "
                f"{t.state.value}) held {d.held}: {d.action}{trade} ({d.reason})"
            )
            if d.live is not None and d.action in (ENTER, FUND):
                lines.append(f"    with real money: {live_words(d.live)}")
        lines += [
            f"  T{twin.thesis_id}'s twin in the underlying leaves at {twin.price} ({twin.reason})"
            for twin in self.twins
        ]
        return "\n".join(lines)


def live_words(found: IdeaSize) -> str:
    """What real money would do with an idea, in words."""
    if found.refusal is not None:
        return f"refused, {found.refusal.code.value}: {found.refusal.reason}"
    trip = found.trip
    assert trip is not None  # an idea real money opens has a priced round trip
    assert trip.share is not None
    return (
        f"{found.quantity} for {found.size:.2f}, a round trip at {trip.share:.2%} of it "
        f"({trip.spread.words})"
    )


@dataclass(frozen=True, slots=True)
class BookRead:
    """What one survey read for every thesis. ``real_money``: the account is the live one."""

    real_money: bool
    view: CapitalView
    cash: CashRead
    capital: Decimal
    room: EntryRoom
    minimum: Decimal
    fills: Sequence[IntentFill]
    busy: Sequence[OrderIntent]
    market: Mapping[int, VehicleMarket]
    owners: Mapping[int, str]
    today: date
    at: datetime
    #: What H13's looks hold back on the live account (``None`` in shadow and paper), and each
    #: analyst thesis's segment.
    holdbacks: Holdbacks | None = None
    segments: Mapping[int, str] = field(default_factory=dict)
    #: The configured segment each analyst thesis came from (``None`` before segments).
    segment_names: Mapping[int, str | None] = field(default_factory=dict)
    #: The share of its size a new thesis is entered at (the loss brake's, D193).
    entry_size: Decimal = Decimal(1)
    #: What one unit of a currency is worth in the base, for each a round trip is priced with
    #: (one missing leaves the trip unpriced), and what each currency has free in the account.
    rates: Mapping[str, Decimal] = field(default_factory=dict)
    free: Mapping[str, Decimal] = field(default_factory=dict)
    #: The book's capital were the account live (``None`` on the live account, where ``capital``
    #: is it).
    live_capital: Decimal | None = None
    #: The securities whose price may be of other shares than the levels it would be judged by
    #: (``decision/share_guard.py``), by conid, and why: nothing is decided on them.
    doubts: Mapping[int, str] = field(default_factory=dict)
    #: The analyst's ideas real money may not enter yet, by thesis, and why (``capital/entry.py``);
    #: empty in shadow and paper.
    unproven: Mapping[int, str] = field(default_factory=dict)
