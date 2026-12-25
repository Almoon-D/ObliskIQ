"""Learning of a split from IBKR's history, and putting the store on the new shares (MASTER_PLAN
§5.15, DECISIONS D233).

IBKR restates a security's daily closes by the splits since. So where the closes it serves again
differ from those held for the same sessions, and by the same figure in all of them, the shares
changed after the last of them, and the figure says into how many (:func:`restatement`). A figure
of no split (a spin-off, a merger) is not guessed: the security is left alone until the owner says
what it was (:func:`settle`).

**One transaction.** :func:`learn` records the change, puts every stored bar on the new shares and
notes it on the open ideas together, and only while the bars are still the ones the history was
compared with: the nightly collection and the guard of each heartbeat may find the same split at
once, and it is taken once. From then on the readers of fills, levels and stops hand back what was
written before it on today's shares (``store/share_changes.py``).

**IBKR may lag.** Its servers may serve the old history again after the new one: closes that differ
by exactly the last change recorded, the other way round, are that and no second split
(:func:`lags`).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from math import gcd
from zoneinfo import ZoneInfo

from ...config.schema import ObliskConfig
from ...config.schema_share_changes import split_terms
from ...domain.market import Bar
from ...domain.orders import Fill, OrderSide
from ...domain.share_change import UNEXPLAINED, ShareChange, ShareDoubt
from ...domain.thesis import OPEN_STATES, LogKind
from ...errors import StoreError
from ...store import orders as orders_repo
from ...store import repos
from ...store import share_changes as change_repo
from ...store import theses as thesis_repo
from ...store.db import Store

#: New shares for old ones.
type Terms = tuple[int, int]


@dataclass(frozen=True, slots=True)
class Restatement:
    """A history served on other shares than the one held: ``ratio``, the served closes over the
    held ones (a tenth after ten for one); the split it is of, ``None`` when it is none the bot
    knows; and the last ``session`` held on the old shares, with its ``close`` as held and as
    ``served``."""

    ratio: float
    terms: Terms | None
    session: date
    close: float
    served: float


def restatement(
    held: Iterable[Bar], served: Iterable[Bar], settings: ObliskConfig
) -> Restatement | None:
    """What the ``served`` closes say of the ``held`` ones of the same sessions; ``None`` when they
    agree or none can be compared.

    The sessions after the change may be held already as they are served now; then the ones before
    it must differ by a split's figure, and be more than one: anything else is closes corrected."""
    apart = settings.collectors.backfill.restated_min_move
    closes = {bar.session_date: bar.close for bar in held if bar.close > 0}
    both = sorted(
        (bar.session_date, closes[bar.session_date], bar.close)
        for bar in served
        if bar.session_date in closes and bar.close > 0
    )
    differs = [abs(now / before - 1) >= apart for _, before, now in both]
    count = differs.index(False) if False in differs else len(differs)
    if count == 0 or any(differs[count:]):
        return None
    moved = both[:count]
    ratio = math.fsum(now for *_, now in moved) / math.fsum(before for _, before, _ in moved)
    even = all(abs(now / before / ratio - 1) < apart for _, before, now in moved)
    terms = _split_of(ratio, settings) if even else None
    if count < len(both) and (terms is None or count == 1):
        return None
    session, close, now = moved[-1]
    return Restatement(ratio, terms, session, close, now)


def known_splits(settings: ObliskConfig) -> frozenset[Terms]:
    """Every split a restated history is compared with, the reverse ones too."""
    config = settings.share_changes
    found = {(n, 1) for n in range(2, config.most_for_one + 1)}
    found |= {split_terms(text) for text in config.others}
    return frozenset(found | {(old, new) for new, old in found})


def _split_of(ratio: float, settings: ObliskConfig) -> Terms | None:
    """The split that takes a price to ``ratio`` of itself, within the tolerance."""
    off = {abs(ratio * new / old - 1): (new, old) for new, old in known_splits(settings)}
    nearest = min(off)
    return off[nearest] if nearest <= settings.share_changes.tolerance else None


def lags(
    found: Restatement, changes: Sequence[ShareChange], settings: ObliskConfig, *, at: datetime
) -> bool:
    """Whether ``found`` is IBKR serving the history of before the last change recorded."""
    if found.terms is None or not changes:
        return False
    last = changes[-1]
    recent = at - last.recorded_at <= timedelta(days=settings.share_changes.history_days)
    return recent and found.terms == (last.old_shares, last.new_shares)


def day_end(session: date, zone: ZoneInfo) -> datetime:
    """The end of ``session``'s day in its venue."""
    return datetime.combine(session + timedelta(days=1), time.min, tzinfo=zone).astimezone(UTC)


def last_old_session(
    found: Restatement, served: Iterable[Bar], fills: Iterable[Fill], zone: ZoneInfo
) -> date:
    """The last session known to be traded on the old shares: the last held on them, or a later
    one with a fill at a price of the old shares (the collection may have missed its bar)."""
    closes = {bar.session_date: bar.close for bar in served if bar.close > 0}
    last = found.session
    for fill in fills:
        day = fill.executed_at.astimezone(zone).date()
        close = closes.get(day)
        if day <= last or close is None:
            continue
        as_new = math.log(float(fill.price) / close)
        if abs(as_new + math.log(found.ratio)) < abs(as_new):
            last = day
    return last


def on_new_shares(bar: Bar, ratio: float) -> Bar:
    """A bar of the old shares on the new ones, whose price is ``ratio`` of the old: the same
    money traded."""

    def price(value: float | None) -> float | None:
        return None if value is None else value * ratio

    return bar.model_copy(
        update={
            "open": price(bar.open),
            "high": price(bar.high),
            "low": price(bar.low),
            "close": bar.close * ratio,
            "volume": None if bar.volume is None else bar.volume / ratio,
        }
    )


@dataclass(frozen=True, slots=True)
class Learned:
    """What came of a restated history: the ``change`` recorded, or the ``doubt`` opened for the
    owner to settle. Neither when it is of no split and the bot neither holds the security nor has
    an idea on it, or the owner is asked already."""

    change: ShareChange | None = None
    doubt: ShareDoubt | None = None


def learn(
    store: Store,
    conid: int,
    found: Restatement,
    served: Sequence[Bar],
    *,
    zone: ZoneInfo,
    at: datetime,
    by: str,
    whole: bool,
) -> Learned | None:
    """Take a restated history into the store: a split is recorded; any other figure leaves the
    security alone until the owner says what it was. Either way the bars go on the new shares:
    ``served`` in their place where it is the ``whole`` history, else the held ones restated.
    ``None``, and nothing written, when the held bars are no longer the ones ``found`` was read
    from."""
    with store.transaction():
        held = repos.bar_series(store, conid, as_of=found.session, limit=1)
        if not held or (held[0].session_date, held[0].close) != (found.session, found.close):
            return None
        bars = (
            list(served)
            if whole
            else [
                on_new_shares(bar, found.ratio) if bar.session_date <= found.session else bar
                for bar in repos.bar_series(store, conid, as_of=date.max)
            ]
        )
        repos.supersede_bars(store, conid, bars)
        restated = (
            f"IBKR restated the close of {found.session.isoformat()} from {found.close:.6g} to "
            f"{found.served:.6g}"
        )
        if found.terms is None:
            return Learned(doubt=_ask(store, conid, found, restated, at=at))
        fills = orders_repo.fills_for_conid(
            store, conid, since=day_end(found.session, zone), as_of=at
        )
        change = _record(
            store,
            conid,
            found.terms,
            last=last_old_session(found, served, fills, zone),
            price_after=Decimal(str(found.served)),
            zone=zone,
            at=at,
            by=by,
            detail=restated,
        )
    return Learned(change=change)


def _ask(
    store: Store, conid: int, found: Restatement, restated: str, *, at: datetime
) -> ShareDoubt | None:
    """Leave the security alone until the owner says what changed, where it matters to the bot."""
    if conid not in watched(store, at=at):
        return None
    doubt = ShareDoubt(
        conid=conid,
        kind=UNEXPLAINED,
        opened_at=at,
        session=found.session,
        close=Decimal(str(found.close)),
        detail=(
            f"{restated}, which is no split the bot knows: nothing is decided on it until the "
            f"owner says what it was (obliskiq splits settle {conid})"
        ),
    )
    return doubt if change_repo.open_doubt(store, doubt) else None


def settle(
    store: Store, conid: int, terms: Terms | None, *, zone: ZoneInfo, at: datetime, actor: str
) -> ShareChange | None:
    """The owner's word on a security whose history was restated by no split the bot knows:
    ``terms``, or ``None``: its shares are the ones they were."""
    with store.transaction():
        doubt = change_repo.open_doubts(store).get(conid)
        if doubt is None or doubt.kind != UNEXPLAINED:
            raise StoreError(f"nothing waits for the owner's word on the shares of conid {conid}")
        if terms is None:
            outcome = f"{actor}: its shares did not change"
            change_repo.close_doubt(store, conid, at=at, outcome=outcome)
            return None
        divisor = gcd(*terms)
        new, old = terms[0] // divisor, terms[1] // divisor
        return _record(
            store,
            conid,
            (new, old),
            last=doubt.session,
            price_after=doubt.close * old / new,
            zone=zone,
            at=at,
            by=actor,
            detail=f"{actor} said so after IBKR restated its closes",
        )


def _record(
    store: Store,
    conid: int,
    terms: Terms,
    *,
    last: date,
    price_after: Decimal,
    zone: ZoneInfo,
    at: datetime,
    by: str,
    detail: str,
) -> ShareChange:
    """The change, the end of any doubt over it and a line in the log of every open idea on it."""
    change = change_repo.insert_change(
        store,
        ShareChange(
            conid=conid,
            new_shares=terms[0],
            old_shares=terms[1],
            last_session=last,
            effective_at=day_end(last, zone),
            recorded_at=at,
            price_after=price_after,
            recorded_by=by,
            detail=detail,
        ),
    )
    change_repo.close_doubt(store, conid, at=at, outcome=f"{by}: {change.terms}")
    for thesis in thesis_repo.theses(store, as_of=at.date(), states=OPEN_STATES):
        if thesis.instrument.conid == conid:
            thesis_repo.append_log(
                store,
                thesis.thesis_id,
                at=at,
                actor=by,
                kind=LogKind.STATE,
                detail=(
                    f"its shares changed, {change.terms}: its target is now {thesis.target} and "
                    f"its invalidation {thesis.invalidation}"
                ),
            )
    return change


def watched(store: Store, *, at: datetime) -> frozenset[int]:
    """The securities a split matters to now: those held in either book and those of open
    ideas."""
    units: dict[tuple[int, bool], Decimal] = {}
    for entry in orders_repo.intent_fills(store):
        fill = entry.fill
        signed = fill.quantity if fill.side is OrderSide.BUY else -fill.quantity
        key = fill.conid, fill.simulated
        units[key] = units.get(key, Decimal(0)) + signed
    ideas = thesis_repo.theses(store, as_of=at.date(), states=OPEN_STATES)
    return frozenset(
        {conid for (conid, _), quantity in units.items() if quantity > 0}
        | {idea.instrument.conid for idea in ideas if idea.instrument.conid is not None}
    )
