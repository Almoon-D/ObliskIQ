"""Splits and reverse splits: what a restated history says (``data/market/share_changes.py``) and
what was written before one, read on today's shares (``domain/share_change.py`` and the stores of
fills, ideas and the idea ledger).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import sqlite3
from collections.abc import Iterable, Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from order_rig import CONID, terms
from pydantic import ValidationError
from thesis_rig import instrument, thesis

from obliskiq.config import ObliskConfig
from obliskiq.config.schema_share_changes import ShareChangesConfig, split_terms
from obliskiq.data.market.share_changes import (
    Learned,
    Restatement,
    known_splits,
    lags,
    last_old_session,
    learn,
    restatement,
    settle,
    watched,
)
from obliskiq.domain.enums import AssetClass, InstrumentRole
from obliskiq.domain.instrument import Instrument
from obliskiq.domain.market import Bar
from obliskiq.domain.orders import (
    ExecutionMode,
    Fill,
    IntentRole,
    OrderIntent,
    OrderSide,
    Sleeve,
)
from obliskiq.domain.share_change import (
    JUMP,
    UNEXPLAINED,
    ShareChange,
    ShareDoubt,
    fill_since,
    price_since,
    shares_since,
    whole,
    written_before,
)
from obliskiq.domain.thesis import ThesisState
from obliskiq.errors import StoreError
from obliskiq.execution.intents import new_intent
from obliskiq.ibkr.orders import coid_for
from obliskiq.store import orders as orders_repo
from obliskiq.store import repos
from obliskiq.store import share_changes as repo
from obliskiq.store import theses as thesis_repo
from obliskiq.store.db import Store, open_database

NEW_YORK = ZoneInfo("America/New_York")
#: Friday 9 October 2026, the last session on the old shares, and the Monday the bot learns of it.
LAST = date(2026, 10, 9)
BOUGHT = datetime(2026, 10, 6, 15, 0, tzinfo=UTC)
LEARNED = datetime(2026, 10, 12, 13, 30, tzinfo=UTC)
EFFECTIVE = datetime(2026, 10, 10, 4, 0, tzinfo=UTC)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with open_database(tmp_path / "t.sqlite", busy_timeout_ms=1000, synchronous="FULL") as opened:
        repos.upsert_instrument(
            opened,
            Instrument(
                conid=CONID,
                symbol="STK1",
                listing_exchange="NYSE",
                currency="USD",
                asset_class=AssetClass.STOCK,
                domicile=None,
                ucits=None,
                kid_status=None,
                share_class=None,
                lot_size=None,
                option_exchange=None,
                history_exchange=None,
                roles=frozenset({InstrumentRole.DATA}),
                superseded_by=None,
                created_at=BOUGHT - timedelta(days=90),
                superseded_at=None,
            ),
        )
        yield opened


def bars(closes: Iterable[float], *, last: date = LAST, conid: int = CONID) -> list[Bar]:
    """Weekday bars ending on ``last``, one per close."""
    found: list[Bar] = []
    day = last
    for close in list(closes)[::-1]:
        while day.weekday() > 4:
            day -= timedelta(days=1)
        found.append(
            Bar(conid=conid, session_date=day, open=close, high=close * 1.01, low=None,
                close=close, volume=1000.0, source="t")
        )  # fmt: skip
        day -= timedelta(days=1)
    return found[::-1]


def change(new: int = 10, old: int = 1, **kw: Any) -> ShareChange:
    fields: dict[str, Any] = {
        "conid": CONID,
        "new_shares": new,
        "old_shares": old,
        "last_session": LAST,
        "effective_at": EFFECTIVE,
        "recorded_at": LEARNED,
        "price_after": D(10),
        "recorded_by": "test",
        "detail": "test",
    }
    return ShareChange(**{**fields, **kw})


def a_fill(
    quantity: str, price: str, at: datetime = BOUGHT, *, side: str = "BUY", n: int = 1, **kw: Any
) -> Fill:
    return Fill(
        execution_id=f"x{n}",
        coid=kw.pop("coid", None),
        conid=CONID,
        side=OrderSide(side),
        quantity=D(quantity),
        price=D(price),
        commission=D(1),
        executed_at=at,
        simulated=kw.pop("simulated", True),
    )


def bought(
    store: Store,
    settings: ObliskConfig,
    quantity: str,
    price: str,
    at: datetime = BOUGHT,
    n: int = 1,
) -> OrderIntent:
    """An intent of the core's and its fill."""
    intent = new_intent(
        settings,
        sleeve=Sleeve.CORE,
        role=IntentRole.ENTRY,
        terms=terms(quantity=quantity, limit=price),
        reason="entry",
        mode=ExecutionMode.SHADOW,
        approval_required=False,
        created_at=at,
        expires_at=at + timedelta(hours=6),
    )
    coid = coid_for(intent.intent_id, settings.execution.orders.coid_max_length)
    orders_repo.insert_intent(store, intent, coid=coid, at=at)
    orders_repo.upsert_fills(store, [a_fill(quantity, price, at, n=n, coid=coid)])
    return intent


# ── what a change does to what was written ──


def test_ten_for_one_leaves_ten_times_the_shares_at_a_tenth_and_the_same_money() -> None:
    split = change()
    now = fill_since(a_fill("7", "123.45"), [split])
    assert (now.quantity, now.price) == (D(70), D("12.345"))
    assert now.quantity * now.price == D(7) * D("123.45")
    assert split.price(D(90)) == D(9)
    assert split.terms == "10 new for 1 old"


def test_a_reverse_split_gathers_shares_at_a_higher_price() -> None:
    gathered = change(1, 8)
    now = fill_since(a_fill("20", "2"), [gathered])
    assert (now.quantity, now.price) == (D("2.5"), D(16))
    assert gathered.price(D("1.5")) == D(12)
    assert (whole(now.quantity), whole(D("2.9999999"))) == (D(2), D(3))


def test_a_fill_counts_by_its_time_and_a_level_by_when_the_bot_learned() -> None:
    split = change()
    # Bought on the morning of the split before the bot knew: of the new shares already.
    assert fill_since(a_fill("7", "12", EFFECTIVE), [split]).quantity == D(7)
    assert fill_since(a_fill("7", "120", EFFECTIVE - timedelta(seconds=1)), [split]).quantity == 70
    # A level written then was read against bars of the old shares.
    assert price_since(D(90), EFFECTIVE, [split]) == D(9)
    assert price_since(D(9), LEARNED, [split]) == D(9)
    assert shares_since(D(3), EFFECTIVE, [split]) == D(30)
    assert written_before(EFFECTIVE, [split]) is split
    assert written_before(LEARNED, [split]) is None


def test_two_splits_follow_one_another() -> None:
    later = change(
        1, 3, last_session=date(2026, 11, 6),
        effective_at=EFFECTIVE + timedelta(days=28), recorded_at=LEARNED + timedelta(days=28),
    )  # fmt: skip
    now = fill_since(a_fill("3", "90"), [change(), later])
    assert (now.quantity, now.quantity * now.price) == (D(10), D(270))
    assert price_since(D(90), BOUGHT, [change(), later]) == D(27)


def test_a_change_is_stated_in_its_lowest_terms() -> None:
    for new, old in ((1, 1), (4, 2)):
        with pytest.raises(ValidationError):
            change(new, old)


# ── the configuration ──


def test_the_splits_told_apart_and_what_is_none(shipped_settings: ObliskConfig) -> None:
    config = shipped_settings.share_changes
    known = known_splits(shipped_settings)
    assert {(10, 1), (1, 10), (3, 2), (2, 3), (100, 1), (21, 20)} <= known
    assert (101, 1) not in known
    for text in ("2", "0:1", "4:2", "3:3", "a:b", "-2:1"):
        with pytest.raises(ValueError, match=r"split|new shares"):
            split_terms(text)
    with pytest.raises(ValidationError, match="beyond look_move"):
        ShareChangesConfig.model_validate(config.model_dump() | {"doubt_move": config.look_move})


# ── what a served history says ──


@pytest.mark.parametrize(
    ("factor", "expected"),
    [(0.1, (10, 1)), (0.5, (2, 1)), (2 / 3, (3, 2)), (0.8, (5, 4)), (20.0, (1, 20)), (1.5, (2, 3))],
)
def test_a_restated_history_names_its_split(
    shipped_settings: ObliskConfig, factor: float, expected: tuple[int, int]
) -> None:
    held = bars([40, 41, 39, 42])
    served = bars([round(close * factor, 2) for close in (40, 41, 39, 42)])
    found = restatement(held, served, shipped_settings)
    assert found is not None
    assert found.terms == expected
    assert (found.session, found.close) == (LAST, 42)


def test_a_figure_of_no_split_is_not_named(shipped_settings: ObliskConfig) -> None:
    held = bars([40, 41, 39, 42])
    apart = restatement(held, bars([c * 0.87 for c in (40, 41, 39, 42)]), shipped_settings)
    assert apart is not None
    assert apart.terms is None
    uneven = restatement(held, bars([20, 21, 25, 30]), shipped_settings)
    assert uneven is not None
    assert uneven.terms is None


def test_the_bars_after_the_split_may_be_held_already(shipped_settings: ObliskConfig) -> None:
    """The nightly collection stored the first new session beside the old ones while IBKR still
    served the old history: the sessions before it are the ones to restate."""
    held = bars([40, 41, 39, 4.2])
    found = restatement(held, bars([4.0, 4.1, 3.9, 4.2]), shipped_settings)
    assert found is not None
    assert (found.terms, found.close) == ((10, 1), 39)
    assert found.session < LAST


def test_corrected_closes_are_no_restated_history(shipped_settings: ObliskConfig) -> None:
    held = bars([40, 41, 39, 42])
    for served in (
        [40, 41, 39, 45],  # the newest corrected
        [20, 41, 39, 42],  # one, by a split's figure
        [44.7, 45.8, 39, 42],  # two, by none
        [40, 20.5, 39, 21],  # not the oldest ones
        [40.2, 41, 39, 42],  # a rounding
    ):
        assert restatement(held, bars(served), shipped_settings) is None
    assert restatement([], bars([4]), shipped_settings) is None
    assert restatement(bars([0]), bars([4]), shipped_settings) is None


def test_an_old_history_served_again_is_no_second_split(shipped_settings: ObliskConfig) -> None:
    back = Restatement(10.0, (1, 10), LAST, 4.2, 42.0)
    assert lags(back, [change()], shipped_settings, at=LEARNED + timedelta(days=1))
    assert not lags(back, [], shipped_settings, at=LEARNED)
    assert not lags(back, [change()], shipped_settings, at=LEARNED + timedelta(days=90))
    again = Restatement(0.1, (10, 1), LAST, 42.0, 4.2)
    assert not lags(again, [change()], shipped_settings, at=LEARNED + timedelta(days=1))
    unnamed = Restatement(0.87, None, LAST, 42.0, 36.5)
    assert not lags(unnamed, [change()], shipped_settings, at=LEARNED)


def test_a_fill_shows_a_later_session_on_the_old_shares() -> None:
    """The collection missed Thursday and Friday; a fill of Friday at an old price says that the
    old shares traded until then."""
    held = date(2026, 10, 7)
    found = Restatement(0.1, (10, 1), held, 40.0, 4.0)
    served = bars([4.0, 4.1, 4.2])
    friday = datetime(2026, 10, 9, 15, 0, tzinfo=UTC)
    assert last_old_session(found, served, [a_fill("5", "41.5", friday)], NEW_YORK) == LAST
    assert last_old_session(found, served, [a_fill("5", "4.15", friday)], NEW_YORK) == held
    after = datetime(2026, 10, 12, 15, 0, tzinfo=UTC)  # no close served for that day
    assert last_old_session(found, served, [a_fill("5", "41.5", after)], NEW_YORK) == held


# ── taking it into the store ──


def found_in(store: Store, settings: ObliskConfig, served: list[Bar]) -> Restatement:
    held = repos.bar_series(store, CONID, as_of=LAST)
    found = restatement(held, served, settings)
    assert found is not None
    return found


def take(
    store: Store, found: Restatement, served: list[Bar], *, whole_history: bool = False
) -> Learned | None:
    return learn(
        store, CONID, found, served, zone=NEW_YORK, at=LEARNED, by="test", whole=whole_history
    )


def an_idea(store: Store, **kw: Any) -> int:
    fields = {
        "instrument": instrument(symbol="STK1", conid=CONID, listing_exchange="NYSE",
                                 currency="USD"),
        "target": D(150), "invalidation": D(90), "entry_max": D(110), "created_at": BOUGHT,
    }  # fmt: skip
    return thesis_repo.insert_thesis(store, thesis(**{**fields, **kw}), actor="test").thesis_id


def test_a_split_restates_bars_fills_and_levels_together(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    repos.upsert_bars(store, bars([98, 99, 101, 100]))
    bought(store, shipped_settings, "7", "100")
    first = an_idea(store)
    ended = an_idea(store)
    elsewhere = an_idea(
        store, instrument=instrument(symbol="STK2", conid=CONID + 1, listing_exchange="NYSE",
                                     currency="USD"),
    )  # fmt: skip
    thesis_repo.move(store, ended, ThesisState.WITHDRAWN, at=BOUGHT, actor="test", detail="x")
    served = bars([9.8, 9.9, 10.1, 10.0])
    learned = take(store, found_in(store, shipped_settings, served), served)
    assert learned is not None
    assert learned.change is not None
    assert (learned.change.terms, learned.change.effective_at) == ("10 new for 1 old", EFFECTIVE)

    kept = repos.bar_series(store, CONID, as_of=LAST)
    assert [bar.close for bar in kept] == pytest.approx([9.8, 9.9, 10.1, 10.0])
    assert kept[-1].volume == pytest.approx(10000)
    assert kept[-1].low is None
    (entry,) = orders_repo.intent_fills(store)
    assert (entry.fill.quantity, entry.fill.price) == (D(70), D(10))
    assert (entry.as_traded.quantity, entry.as_traded.price) == (D(7), D(100))
    idea = thesis_repo.get_thesis(store, first)
    assert idea is not None
    assert (idea.target, idea.invalidation, idea.entry_max) == (D(15), D(9), D(11))
    old = thesis_repo.get_thesis(store, ended)
    assert old is not None
    assert old.invalidation == D(90)  # it ended on the old shares
    said = [entry.detail for entry in thesis_repo.log_entries(store, first)]
    assert "its target is now 15 and its invalidation 9" in said[-1]
    for untouched in (ended, elsewhere):
        assert "shares changed" not in str(thesis_repo.log_entries(store, untouched)[-1].detail)


def test_the_same_split_is_taken_once(store: Store, shipped_settings: ObliskConfig) -> None:
    """The nightly collection and the guard may read the held bars before either writes."""
    repos.upsert_bars(store, bars([98, 99, 101, 100]))
    served = bars([9.8, 9.9, 10.1, 10.0])
    found = found_in(store, shipped_settings, served)
    assert take(store, found, served) is not None
    assert take(store, found, served, whole_history=True) is None
    assert len(repo.changes_of(store, CONID)) == 1
    assert restatement(repos.bar_series(store, CONID, as_of=LAST), served, shipped_settings) is None


def test_a_whole_history_takes_the_place_of_the_held_one(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    repos.upsert_bars(store, bars([98, 99, 101, 100]))
    served = bars([9.7, 9.8, 9.9, 10.1, 10.0])
    take(store, found_in(store, shipped_settings, served), served, whole_history=True)
    assert repos.bar_series(store, CONID, as_of=LAST) == tuple(served)


def test_an_unknown_figure_leaves_the_share_to_the_owner(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    repos.upsert_bars(store, bars([98, 99, 101, 100]))
    served = bars([85, 86, 87.7, 86.9])
    found = found_in(store, shipped_settings, served)
    an_idea(store)
    learned = take(store, found, served)
    assert learned is not None
    assert learned.change is None
    assert learned.doubt is not None
    assert repo.changes(store) == {}
    assert repo.open_doubts(store)[CONID].kind == UNEXPLAINED
    # The bars go on the new shares all the same, so that it is not found again every night.
    closes = [bar.close for bar in repos.bar_series(store, CONID, as_of=LAST)]
    assert closes == pytest.approx(
        [98 * found.ratio, 99 * found.ratio, 101 * found.ratio, 86.87], abs=0.1
    )
    assert restatement(repos.bar_series(store, CONID, as_of=LAST), served, shipped_settings) is None


def test_an_unknown_figure_of_a_share_nobody_holds_asks_nothing(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    repos.upsert_bars(store, bars([98, 99, 101, 100]))
    served = bars([85, 86, 87.7, 86.9])
    assert take(store, found_in(store, shipped_settings, served), served) == Learned()
    assert repo.open_doubts(store) == {}


def test_the_owner_says_what_changed(store: Store, shipped_settings: ObliskConfig) -> None:
    repos.upsert_bars(store, bars([98, 99, 101, 100]))
    served = bars([85, 86, 87.7, 86.9])
    idea = an_idea(store)
    take(store, found_in(store, shipped_settings, served), served)
    before = repos.bar_series(store, CONID, as_of=LAST)
    later = LEARNED + timedelta(hours=1)
    settled = settle(store, CONID, (8, 7), zone=NEW_YORK, at=later, actor="owner")
    assert settled is not None
    assert (settled.terms, settled.price_after) == ("8 new for 7 old", D("87.5"))
    assert repos.bar_series(store, CONID, as_of=LAST) == before
    assert repo.open_doubts(store) == {}
    found = thesis_repo.get_thesis(store, idea)
    assert found is not None
    assert found.invalidation == D("78.75")
    with pytest.raises(StoreError, match="nothing waits"):
        settle(store, CONID, (8, 7), zone=NEW_YORK, at=later, actor="owner")


def test_the_owner_says_the_shares_are_the_same(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    repos.upsert_bars(store, bars([98, 99, 101, 100]))
    served = bars([85, 86, 87.7, 86.9])
    idea = an_idea(store)
    take(store, found_in(store, shipped_settings, served), served)
    assert settle(store, CONID, None, zone=NEW_YORK, at=LEARNED, actor="owner") is None
    assert repo.open_doubts(store) == {}
    found = thesis_repo.get_thesis(store, idea)
    assert found is not None
    assert found.invalidation == D(90)


def test_what_ends_by_itself_is_not_the_owners_to_settle(store: Store) -> None:
    repo.open_doubt(store, doubt(JUMP))
    with pytest.raises(StoreError, match="nothing waits"):
        settle(store, CONID, None, zone=NEW_YORK, at=LEARNED, actor="owner")


# ── fills on today's shares ──


def test_thirds_of_a_share_add_up_and_leave_no_dust(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    for n in range(1, 4):
        bought(store, shipped_settings, "1", "30", BOUGHT + timedelta(minutes=n), n)
    repo.insert_change(store, change(1, 3, price_after=D(90)))
    fills = [entry.fill for entry in orders_repo.intent_fills(store)]
    assert sum(f.quantity for f in fills) == D(1)
    assert len(fills) == 3


def test_a_reverse_split_leaves_whole_shares_and_sells_the_fraction(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    bought(store, shipped_settings, "25", "2")
    repo.insert_change(store, change(1, 10, price_after=D(20)))
    bought(store, shipped_settings, "3", "21", LEARNED + timedelta(minutes=1), 2)
    own, paid, later = orders_repo.intent_fills(store)
    assert (own.fill.quantity, own.fill.price) == (D("2.5"), D(20))
    assert (paid.fill.side, paid.fill.quantity, paid.fill.price) == (
        OrderSide.SELL,
        D("0.5"),
        D(20),
    )
    assert paid.intent_id is None
    assert later.fill.quantity == D(3)


# ── the stores ──


def doubt(kind: Any = JUMP, **kw: Any) -> ShareDoubt:
    fields: dict[str, Any] = {
        "conid": CONID, "kind": kind, "opened_at": LEARNED, "session": LAST, "close": D(100),
        "detail": "it jumped",
    }  # fmt: skip
    return ShareDoubt(**{**fields, **kw})


def test_one_doubt_a_security_and_the_owners_outlasts_the_other(store: Store) -> None:
    assert repo.open_doubt(store, doubt())
    assert not repo.open_doubt(store, doubt())
    assert repo.open_doubt(store, doubt(UNEXPLAINED))
    assert not repo.open_doubt(store, doubt())
    assert repo.open_doubts(store)[CONID].kind == UNEXPLAINED
    assert not repo.close_doubt(store, CONID, at=LEARNED, outcome="x", kind=JUMP)
    assert repo.close_doubt(store, CONID, at=LEARNED, outcome="x")
    assert not repo.close_doubt(store, CONID, at=LEARNED, outcome="x")
    assert repo.open_doubt(store, doubt())


def test_what_is_recorded_is_never_edited(store: Store) -> None:
    stored = repo.insert_change(store, change())
    assert repo.changes(store) == {CONID: (stored,)}
    assert repo.changes_of(store, CONID + 1) == ()
    repo.open_doubt(store, doubt())
    repo.close_doubt(store, CONID, at=LEARNED, outcome="x")
    for sql in (
        "UPDATE share_changes SET new_shares = 2",
        "DELETE FROM share_changes",
        "DELETE FROM share_doubts",
        "UPDATE share_doubts SET outcome = 'y'",
    ):
        with pytest.raises((sqlite3.DatabaseError, StoreError)):
            store.execute(sql)


def test_a_split_matters_to_what_is_held_and_to_open_ideas(
    store: Store, shipped_settings: ObliskConfig
) -> None:
    assert watched(store, at=LEARNED) == frozenset()
    bought(store, shipped_settings, "7", "100")
    assert watched(store, at=LEARNED) == {CONID}
    orders_repo.upsert_fills(store, [a_fill("7", "100", LEARNED, side="SELL", n=9)])
    an_idea(store)
    assert watched(store, at=LEARNED) == {CONID}


def test_a_row_that_cannot_be_read_is_a_store_error(store: Store) -> None:
    store.execute(
        "INSERT INTO share_doubts (conid, kind, opened_at, session, close, detail) "
        "VALUES (?, 'jump', '2026-10-12T13:30:00Z', '2026-10-09', '1x', 'x')",
        (CONID,),
    )
    with pytest.raises(StoreError, match="a share_doubts row cannot be read"):
        repo.open_doubts(store)
