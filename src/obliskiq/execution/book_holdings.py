"""Whether the book's cash and its holdings are of the same moment (MASTER_PLAN §5.15).

The book's cash comes from the fills the store holds, its holdings from the positions the broker
reports, and the two do not move together: an order may fill while the service is stopped or
between two reads, a trade may be listed before its position moves or after it. Valued in that gap
the book loses, or gains, what the order moved. A loss brake then judges a fall nobody had
(DECISIONS D219).

A holding is in step when the broker's units are those of the last green reconciliation plus the
fills since it, which is also what reconciliation compares (``execution/reconcile.py``). Both are
counted on today's shares: where a security has split since, the broker holds the new ones
(``domain/share_change.py``).

IBKR may list a trade minutes after it was made, in its trades and its positions alike. One made
before the last green reconciliation and listed after it was not in the positions that run read,
since the run compared them with the fills it knew: it counts as a fill since.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Iterable, Sequence
from datetime import datetime
from decimal import Decimal

from ..domain.orders import UNMANAGED, ExecutionMode, Fill, OrderSide, Position
from ..domain.share_change import (
    SHARE_PLACES,
    ShareChange,
    fill_since,
    shares_since,
    whole,
)
from ..store import orders as repo
from ..store.db import Store
from ..store.share_changes import Changes, changes
from .account import PositionsRead
from .capped_book import book_fills, is_shadow_family

ZERO = Decimal(0)


def came_after(
    fill: Fill, since: datetime, *, same_second: bool, compared_at: datetime | None = None
) -> bool:
    """Whether a fill came after a read at ``since``; ``same_second``: a fill stamped in the
    read's own second counts as after it (second-resolution stamps cannot order them). One the
    store learned of after the read was compared (``Anchor.compared_at``) was not in it."""
    if fill.simulated:
        return False
    if compared_at is not None and fill.recorded_at is not None and fill.recorded_at > compared_at:
        return True
    return fill.executed_at >= since if same_second else fill.executed_at > since


def expected_units(
    anchor: Sequence[Position],
    fills: Iterable[Fill],
    conid: int,
    *,
    since: datetime,
    changed: Changes,
    compared_at: datetime | None = None,
) -> frozenset[Decimal]:
    """What the broker should hold of ``conid``: the positions read at ``since`` plus the fills
    after it, as traded, on the shares ``changed`` leaves. Two values when a fill shares the
    read's second: it may or may not be in it. Where a split leaves a fraction of a share, the
    broker may have paid it, kept it or made it a whole one."""
    before = sum((row.quantity for row in anchor if row.conid == conid), ZERO)
    mine = changed.get(conid, ())
    own = [fill_since(fill, mine) for fill in fills if fill.conid == conid]
    since_read = [change for change in mine if since < change.recorded_at]
    counts = {
        shares_since(before, since, mine)
        + sum(
            (
                fill.quantity if fill.side is OrderSide.BUY else -fill.quantity
                for fill in own
                if came_after(fill, since, same_second=same, compared_at=compared_at)
            ),
            ZERO,
        )
        for same in (False, True)
    }
    return frozenset(shown for count in counts for shown in _settled(count, since_read))


def _settled(count: Decimal, changed: Sequence[ShareChange]) -> tuple[Decimal, ...]:
    """What a broker may show of ``count`` shares once a split has ``changed`` them."""
    if not changed:
        return (count,)
    kept = count.quantize(SHARE_PLACES)
    floor = whole(count)
    return (floor,) if kept == floor else (floor, kept, floor + 1)


def out_of_step(
    store: Store, mode: ExecutionMode, positions: PositionsRead, *, pairs: frozenset[int]
) -> str | None:
    """Why the book of ``mode`` cannot be valued on ``positions``: a holding whose units and
    recorded fills disagree, or one filled that no sleeve owns yet. ``None`` when all agree.
    ``pairs``: the currency pairs' conids, whose fills move cash alone. The shadow book's cash
    and holdings are the same simulated fills, so they always agree."""
    if is_shadow_family(mode):
        return None
    fills = [
        entry.as_traded
        for entry in book_fills(repo.intent_fills(store), mode)
        if entry.fill.conid not in pairs and entry.intent_id is not None
    ]
    changed = changes(store)
    owners = {a.conid: a.owner for a in repo.holding_assignments(store)}
    for conid in sorted({fill.conid for fill in fills} - owners.keys()):
        if positions.quantity(conid) != ZERO:
            return f"conid {conid} was bought and is not registered to a sleeve yet"
    anchor = repo.reconciliation_anchor(store)
    if anchor is None:
        return None  # nothing was ever bought: an entry needs a green reconciliation first (D179)
    read, compared_at = anchor.positions, anchor.compared_at
    recent = {
        fill.conid
        for fill in fills
        if came_after(fill, read.observed_at, same_second=True, compared_at=compared_at)
    }
    for conid in sorted(owners.keys() | recent):
        if owners.get(conid) == UNMANAGED:
            continue
        held = positions.quantity(conid)
        expected = expected_units(
            read.rows,
            fills,
            conid,
            since=read.observed_at,
            changed=changed,
            compared_at=compared_at,
        )
        if held not in expected:
            shown = " or ".join(str(value) for value in sorted(expected))
            return f"the broker holds {held} of conid {conid}, the bot's fills say {shown}"
    return None
