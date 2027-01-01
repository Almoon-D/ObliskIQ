"""The live tax book: the account's fills become lots under the active policy, checked against
Session 4b's lot engine and by hand; the two-month rule triggered by a live buy after a loss sale,
deferred and later released; currency lots on a conversion and its repatriation; carry-forward
expiry; what the book cannot account for; whose trades count on a real and on a paper account, and
a paper record worked out again; persistence across a restart; the annual report; a jurisdiction
switch that swaps the policy with no code change; and what the account held before the bot and was
paid since.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import csv
import io
import shutil
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from obliskiq.capital.flows import CashLedger
from obliskiq.config import ObliskConfig, load_config
from obliskiq.domain.capital import AdjustmentKind
from obliskiq.domain.orders import (
    ExecutionMode,
    Fill,
    IntentRole,
    LimitPrice,
    OrderSide,
    OrderTerms,
    Sleeve,
    TimeInForce,
)
from obliskiq.domain.share_change import ShareChange
from obliskiq.domain.tax import OpeningLot, Realisation, SecurityKind, TaxLot
from obliskiq.errors import StoreError, TaxError
from obliskiq.execution.account import CashLine, CashRead
from obliskiq.execution.capped_book import TEST_CONVERSION
from obliskiq.execution.instruments import UniverseDirectory
from obliskiq.execution.intents import new_intent
from obliskiq.execution.modes import Profile
from obliskiq.jurisdiction import TAX_POLICIES, load_profile
from obliskiq.store import capital as capital_repo
from obliskiq.store import fx as fx_repo
from obliskiq.store import lots as lots_repo
from obliskiq.store import open_store
from obliskiq.store import orders as repo
from obliskiq.store import share_changes as change_repo
from obliskiq.store import tax_entries as entry_repo
from obliskiq.store.db import Store
from obliskiq.store.fx import FxRate
from obliskiq.store.tax_entries import CountedIncome, TakenEntry
from obliskiq.store.worker import StoreWorker
from obliskiq.tax.book import (
    TaxBook,
    YearChange,
    identity_of,
    security_key,
    universe_tax_facts,
)
from obliskiq.tax.lots import LotEngine
from obliskiq.tax.report import annual_csv, year_bounds

D = Decimal
PAPER, SHADOW = ExecutionMode.PAPER, ExecutionMode.SHADOW
#: The skeleton's euro bond fund on Amsterdam, its world fund on London in dollars, the pair.
IBGM, IWDA, EXV1, EURUSD = 43614383, 78999785, 89005163, 12087792


class Clock:
    def __init__(self, at: datetime) -> None:
        self.now = at

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
async def worker(shipped_settings: ObliskConfig, tmp_path: Path) -> AsyncIterator[StoreWorker]:
    made = StoreWorker(lambda: open_store(shipped_settings, tmp_path))
    yield made
    await made.aclose()


def without_isin(settings: ObliskConfig, *conids: int) -> ObliskConfig:
    """``settings`` whose universe declares no ISIN for ``conids`` (for none at all, by default)."""
    instruments = [
        item.model_copy(update={"attributes": item.attributes.model_copy(update={"isin": None})})
        if not conids or item.conid in conids
        else item
        for item in settings.universe.instruments
    ]
    universe = settings.universe.model_copy(update={"instruments": instruments})
    return settings.model_copy(update={"universe": universe})


@pytest.fixture
def clock() -> Clock:
    return Clock(datetime(2026, 12, 1, 12, 0, tzinfo=UTC))


def book_of(
    settings: ObliskConfig, worker: StoreWorker, clock: Callable[[], datetime],
    jurisdiction: str = "es",
    config_dir: Path | None = None,
    broker_profile: Profile | None = "live",
) -> TaxBook:  # fmt: skip
    root = config_dir or Path(__file__).resolve().parents[2] / "config"
    policy = TAX_POLICIES.resolve(load_profile(root, jurisdiction), settings)
    return TaxBook(
        settings,
        policy,
        worker=worker,
        directory=UniverseDirectory.from_settings(settings),
        broker_profile=broker_profile,
        now=clock,
    )


_counter = iter(range(1, 10_000))


def fill(
    conid: int, side: OrderSide, quantity: str, price: str, on: date, commission: str = "0"
) -> Fill:
    return Fill(
        execution_id=f"x{next(_counter)}",
        coid=None,
        conid=conid,
        side=side,
        quantity=D(quantity),
        price=D(price),
        commission=D(commission),
        executed_at=datetime(on.year, on.month, on.day, 10, 0, tzinfo=UTC),
    )


async def record(worker: StoreWorker, *fills: Fill) -> None:
    await worker.run(repo.upsert_fills, list(fills))


BUY, SELL = OrderSide.BUY, OrderSide.SELL


# ── fills open and close lots ──


async def test_fills_open_and_close_lots_with_fees_as_the_engine_does(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    book = book_of(shipped_settings, worker, clock)
    first = fill(IBGM, BUY, "10", "100", date(2026, 3, 2), "2")
    second = fill(IBGM, BUY, "5", "110", date(2026, 4, 1), "1")
    sale = fill(IBGM, SELL, "12", "120", date(2026, 9, 1), "3")
    await record(worker, first, second, sale)
    outcome = await book.catch_up()
    assert outcome.applied == [first.execution_id, second.execution_id, sale.execution_id]
    assert outcome.incomplete == []
    assert outcome.waiting is None
    # The same events on Session 4b's engine directly.
    engine = LotEngine(book.policy, [identity_of(IBGM, book._directory, book._facts)])
    key = security_key(IBGM)
    engine.acquire(key, on=date(2026, 3, 2), quantity=D(10), cost=D(1002))
    engine.acquire(key, on=date(2026, 4, 1), quantity=D(5), cost=D(551))
    expected = engine.dispose(key, on=date(2026, 9, 1), quantity=D(12), proceeds=D(1437))
    live = await book.engine()
    assert live.lots() == engine.lots()
    (left,) = live.lots()
    assert (left.quantity, left.cost) == (D(3), D("330.6"))  # the partial lot: 3 of 5 at 551
    realised = await worker.run(
        lots_repo.realisations_between, since=date(2026, 1, 1), until=date(2026, 12, 31)
    )
    assert realised == list(expected)
    assert sum(r.counted for r in realised) == D(1437) - D(1002) - D("220.4")
    # Nothing is taken twice.
    again = await book.catch_up()
    assert again.applied == []
    assert again.incomplete == []


async def test_a_live_buy_after_a_loss_sale_defers_the_loss_until_those_units_are_sold(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    book = book_of(shipped_settings, worker, clock)
    await record(
        worker,
        fill(IBGM, BUY, "10", "100", date(2026, 1, 5)),
        fill(IBGM, SELL, "10", "80", date(2026, 3, 2)),  # a loss of 200
    )
    await book.catch_up()
    hooks = await book.hooks(PAPER)
    assert hooks.provisional(2026).gains == D(-200)
    assert hooks.purchase_defers_loss(IBGM, date(2026, 3, 20))  # inside the two months after
    assert not hooks.purchase_defers_loss(IBGM, date(2026, 5, 3))
    assert hooks.purchase_defers_loss(EXV1, date(2026, 3, 20)) is False  # not homogeneous
    # The rebuy inside the window takes the loss: it leaves the year.
    await record(worker, fill(IBGM, BUY, "10", "85", date(2026, 3, 20)))
    await book.catch_up()
    engine = await book.engine()
    (lot,) = engine.lots()
    assert (lot.deferred_loss, lot.replacement_units) == (D(200), D(10))
    assert engine.ledger.provisional(2026).gains == 0
    # Its sale after the window releases the loss with its own result: 900 - 850 - 200.
    await record(worker, fill(IBGM, SELL, "10", "90", date(2026, 6, 1)))
    await book.catch_up()
    assert (await book.engine()).ledger.provisional(2026).gains == D(-150)


async def test_a_conversion_and_its_repatriation_keep_currency_lots(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    book = book_of(shipped_settings, worker, clock)
    assert book.policy.currency_lots
    # The commission of 2 dollars is charged in euros, at each conversion's price.
    out = fill(EURUSD, SELL, "100", "1.25", date(2026, 5, 4), "2")  # 100 EUR for 125 USD
    back = fill(EURUSD, BUY, "100", "1.00", date(2026, 7, 1), "2")  # 100 USD for 100 EUR
    await record(worker, out)
    await book.catch_up()
    (dollars,) = (await book.engine()).lots()
    assert dollars.security == "CCY:USD"
    assert (dollars.quantity, dollars.cost) == (D(125), D("101.6"))  # 100 EUR and its commission
    await record(worker, back)
    await book.catch_up()
    (left,) = (await book.engine()).lots()
    assert left.quantity == D(25)
    (gain,) = await worker.run(
        lots_repo.realisations_between, since=date(2026, 7, 1), until=date(2026, 7, 1)
    )
    assert gain.security == "CCY:USD"
    assert gain.quantity == D(100)
    assert gain.proceeds == D(98)  # 100 EUR received less the commission
    assert gain.cost == D("81.28")


async def test_a_dollar_buy_pays_out_currency_lots_at_the_trade_dates_rate(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    book = book_of(shipped_settings, worker, clock)
    day = date(2026, 5, 4)
    await worker.run(
        fx_repo.record_rates,
        [FxRate("USD", day, D("0.9"), "test", datetime(2026, 5, 4, 9, tzinfo=UTC))],
    )
    await record(
        worker,
        fill(EURUSD, SELL, "100", "1.10", day),  # 110 USD at 100 EUR
        fill(IWDA, BUY, "1", "100", day, "1"),  # 101 USD paid at 0.9: 90.90 EUR
    )
    outcome = await book.catch_up()
    assert len(outcome.applied) == 2
    engine = await book.engine()
    (fund,) = engine.lots(security_key(IWDA))
    assert fund.cost == D("90.9")
    (left,) = engine.lots("CCY:USD")
    assert left.quantity == D(9)
    (paid,) = await worker.run(lots_repo.realisations_between, since=day, until=day)
    assert (paid.quantity, paid.proceeds) == (D(101), D("90.9"))
    # The sale brings dollars back in as a new currency lot.
    await worker.run(
        fx_repo.record_rates,
        [FxRate("USD", date(2026, 6, 1), D("0.95"), "test", datetime(2026, 6, 1, tzinfo=UTC))],
    )
    await record(worker, fill(IWDA, SELL, "1", "120", date(2026, 6, 1), "1"))
    await book.catch_up()
    assert (await book.engine()).quantity("CCY:USD") == D(9) + D(119)


async def test_losses_carried_forward_expire_after_the_profiles_years(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    book = book_of(shipped_settings, worker, clock)
    await record(
        worker,
        fill(IBGM, BUY, "10", "100", date(2026, 1, 5)),
        fill(IBGM, SELL, "10", "50", date(2026, 6, 1)),  # a loss of 500
    )
    await book.catch_up()
    clock.now = datetime(2026, 7, 15, tzinfo=UTC)
    assert (await book.catch_up()).settled == []  # the year is not over
    clock.now = datetime(2027, 1, 2, tzinfo=UTC)
    assert (await book.catch_up()).settled == [2026]  # over, and its loss window closed
    (carry,) = (await book.engine()).ledger.carried_forward()
    assert (carry.arising_year, carry.amount) == (2026, D(500))
    gain_day = date(2031, 3, 2)
    await record(
        worker,
        fill(IBGM, BUY, "10", "100", date(2031, 1, 5)),
        fill(IBGM, SELL, "10", "200", gain_day),  # a gain of 1,000 five years later
    )
    clock.now = datetime(2031, 6, 1, tzinfo=UTC)
    await book.catch_up()
    clock.now = datetime(2032, 3, 1, tzinfo=UTC)
    await book.catch_up()
    summary = {s.tax_year: s for s in (await book.engine()).ledger.settled()}[2031]
    assert summary.expired == D(500)  # 2026's loss is beyond its four years
    assert summary.base == D(1000)


# ── what the book cannot account for ──


async def test_what_the_book_cannot_account_for_is_recorded_incomplete(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    book = book_of(shipped_settings, worker, clock)
    unknown = fill(424242, BUY, "1", "10", date(2026, 3, 2))
    orphan_sale = fill(IBGM, SELL, "5", "100", date(2026, 3, 3))
    no_rate = fill(IWDA, BUY, "1", "100", date(2026, 3, 4))
    await record(worker, unknown, orphan_sale, no_rate)
    outcome = await book.catch_up()
    assert outcome.applied == []
    assert [line.split(":")[0] for line in outcome.incomplete] == [
        unknown.execution_id,
        orphan_sale.execution_id,
        no_rate.execution_id,
    ]
    assert "no instrument" in outcome.incomplete[0]
    assert "units the bot did not buy" in outcome.incomplete[1]
    assert "no USD rate was recorded on 2026-03-04" in outcome.incomplete[2]
    hooks = await book.hooks(PAPER)
    assert not hooks.complete(IBGM, D(5))  # an incomplete fill: its tax is not answered
    taken = await worker.run(lots_repo.taken_fills)
    assert {t.outcome for t in taken.values()} == {"incomplete"}
    # A fill of today without a rate waits for the day's ledger read; the rate arrives.
    clock.now = datetime(2026, 12, 1, 12, tzinfo=UTC)
    today = fill(IWDA, BUY, "1", "100", clock.now.date())
    await record(worker, today)
    waiting = await book.catch_up()
    assert waiting.waiting is not None
    assert "no USD rate recorded yet today" in waiting.waiting
    read = CashRead(
        lines=(CashLine("EUR", D(1), D(1)), CashLine("USD", D(1), D("0.9")),
               CashLine("GBP", D(1), None)),
        nav=D(1), nav_refusal=None, observed_at=clock.now,
    )  # fmt: skip
    assert await book.note_rates(read) == 1
    assert (await book.catch_up()).applied == [today.execution_id]
    empty = CashRead(lines=(), nav=None, nav_refusal=None, observed_at=clock.now)
    assert await book.note_rates(empty) == 0


async def test_currency_paid_from_a_balance_without_lots_is_noted(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    book = book_of(shipped_settings, worker, clock)
    back = fill(EURUSD, BUY, "100", "1.05", date(2026, 7, 1))
    await record(worker, back)
    outcome = await book.catch_up()
    assert outcome.applied == [back.execution_id]
    assert "105 USD paid from a balance with no lots" in outcome.notes[0].replace(".00", "")


async def test_saved_lots_that_no_tax_facts_describe_refuse_to_load(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    book = book_of(shipped_settings, worker, clock)
    await record(worker, fill(IBGM, BUY, "1", "100", date(2026, 3, 2)))
    await book.catch_up()
    bare = without_isin(shipped_settings)
    with pytest.raises(TaxError, match="no tax facts describe"):
        await book_of(bare, worker, clock).engine()


def test_an_instrument_without_tax_facts_has_no_identity(shipped_settings: ObliskConfig) -> None:
    directory = UniverseDirectory.from_settings(shipped_settings)
    facts = universe_tax_facts(shipped_settings.universe)
    identity = identity_of(IWDA, directory, facts)
    assert identity is not None
    assert identity.kind is SecurityKind.ETF
    assert identity_of(424242, directory, facts) is None
    wrong = {IWDA: replace(facts[IWDA], issuer=None)}
    assert identity_of(IWDA, directory, wrong) is None  # an ETF names its issuer


# ── whose trades count ──


async def ordered(
    settings: ObliskConfig, worker: StoreWorker, made: Fill, *, reason: str = "rebalance"
) -> Fill:  # fmt: skip
    """``made`` recorded as the fill of an order of the bot's."""
    at = made.executed_at - timedelta(minutes=1)
    converts = made.conid == EURUSD
    trades = IntentRole.ENTRY if made.side is BUY else IntentRole.EXIT
    intent = new_intent(
        settings,
        sleeve=Sleeve.CORE,
        role=IntentRole.CONVERSION if converts else trades,
        terms=OrderTerms(
            conid=made.conid, side=made.side, conversion=converts,
            quantity=None if converts else made.quantity,
            cash_quantity=made.quantity if converts else None,
            price=LimitPrice(limit=made.price), tif=TimeInForce.DAY, venue="SMART",
        ),
        reason=reason,
        mode=ExecutionMode.PAPER,
        approval_required=False,
        created_at=at,
        expires_at=at + timedelta(hours=8),
    )  # fmt: skip
    coid = str(intent.intent_id)
    await worker.run(repo.insert_intent, intent, coid=coid, at=at)
    own = made.model_copy(update={"coid": coid})
    await record(worker, own)
    return own


#: The day of the hand-made trades below, three weeks after the bot's purchase.
BY_HAND = date(2026, 6, 23)


async def bought_and_traded_by_hand(settings: ObliskConfig, worker: StoreWorker) -> Fill:
    """The bot buys one unit; three weeks later somebody buys and sells one of the same security
    in the account, at a loss. The bot's purchase."""
    own = await ordered(settings, worker, fill(IBGM, BUY, "1", "100", date(2026, 6, 1), "1"))
    await record(
        worker,
        fill(IBGM, BUY, "1", "99", BY_HAND, "1"),
        fill(IBGM, SELL, "1", "98", BY_HAND, "1"),
    )
    return own


async def test_on_a_real_account_a_trade_made_by_hand_moves_the_bots_lot(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    """FIFO is the taxpayer's (LIRPF art. 37.2): the unit sold is the first one bought, the bot's,
    and its loss waits on the unit bought by hand (art. 33.5.f)."""
    await bought_and_traded_by_hand(shipped_settings, worker)
    book = book_of(shipped_settings, worker, clock)
    outcome = await book.catch_up()
    assert (len(outcome.applied), outcome.outside) == (3, [])
    (lot,) = (await book.engine()).lots()
    assert (lot.acquired_on, lot.cost, lot.deferred_loss) == (BY_HAND, D(100), D(4))


async def test_on_paper_a_trade_that_is_not_the_bots_moves_nothing(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    own = await bought_and_traded_by_hand(shipped_settings, worker)
    # One in an instrument nobody describes, and one of today whose currency has no rate yet.
    today = clock.now.date()
    await record(worker, fill(424242, BUY, "1", "10", today), fill(IWDA, BUY, "1", "100", today))
    later = await ordered(shipped_settings, worker, fill(IBGM, BUY, "2", "90", today, "1"))
    book = book_of(shipped_settings, worker, clock, broker_profile="paper")
    outcome = await book.catch_up()
    assert outcome.applied == [own.execution_id, later.execution_id]
    assert (len(outcome.outside), outcome.incomplete, outcome.waiting) == (4, [], None)
    engine = await book.engine()
    assert [(lot.cost, lot.deferred_loss) for lot in engine.lots()] == [(D(101), 0), (D(181), 0)]
    assert engine.ledger.years_with_activity() == ()
    assert (await book.hooks(PAPER)).complete(IBGM, D(3))
    taken = await worker.run(lots_repo.taken_fills)
    assert sorted(t.outcome for t in taken.values()) == ["applied"] * 2 + ["outside"] * 4
    again = await book.catch_up()  # and each is taken once
    assert (again.applied, again.outside) == ([], [])


# ── the simulated book's lots ──


def simulated(*args: Any, **kwargs: Any) -> Fill:
    return fill(*args, **kwargs).model_copy(update={"simulated": True})


async def test_the_simulated_book_has_lots_of_its_own_fills_alone(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    await ordered(shipped_settings, worker, fill(IBGM, BUY, "5", "100", date(2026, 6, 1)))
    await record(
        worker,
        simulated(IBGM, BUY, "10", "100", date(2026, 3, 2), "2"),
        simulated(IBGM, BUY, "5", "110", date(2026, 4, 1), "1"),
        simulated(IBGM, SELL, "12", "90", date(2026, 11, 20), "3"),
    )
    book = book_of(shipped_settings, worker, clock, broker_profile="paper")
    await book.catch_up()
    hooks = await book.hooks(SHADOW)
    assert hooks.complete(IBGM, D(3))
    (left,) = hooks.lots(IBGM)
    assert (left.quantity, left.cost) == (D(3), D("330.6"))
    assert hooks.provisional(2026).gains == D(12 * 90 - 3) - D(1002) - D("220.4")
    # Its loss bars its own purchases, and not the broker's book's; nor the other way round.
    assert hooks.purchase_defers_loss(IBGM, clock.now.date())
    broker = await book.hooks(PAPER)
    assert broker.complete(IBGM, D(5))
    assert not broker.purchase_defers_loss(IBGM, clock.now.date())
    # Nothing of it is saved.
    assert [lot.cost for lot in (await book.engine()).lots()] == [D(500)]
    assert len(await worker.run(lots_repo.taken_fills)) == 1


async def test_simulated_lots_that_cannot_answer_say_so(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    """What nobody describes, what is sold without lots and what waits for its day's rate: none of
    them stops the lots of the others."""
    today = clock.now.date()
    await record(
        worker,
        simulated(424242, BUY, "1", "10", date(2026, 3, 2)),
        simulated(EXV1, SELL, "1", "10", date(2026, 3, 3)),
        simulated(IWDA, BUY, "2", "100", today),
        simulated(IBGM, BUY, "1", "100", today),
    )
    book = book_of(shipped_settings, worker, clock, broker_profile="paper")
    hooks = await book.hooks(SHADOW)
    assert hooks.complete(IBGM, D(1))
    assert not any(hooks.complete(conid, D(n)) for conid, n in ((424242, 1), (EXV1, 0), (IWDA, 2)))
    await worker.run(fx_repo.record_rates, [FxRate("USD", today, D("0.9"), "test", clock.now)])
    hooks = await book.hooks(SHADOW)  # the day's rate has come
    assert hooks.complete(IWDA, D(2))
    assert hooks.basis(IWDA) == D(180)


async def test_simulated_lots_follow_a_split_and_close_their_years(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    await record(
        worker,
        simulated(IBGM, BUY, "10", "100", date(2024, 2, 1)),
        simulated(IBGM, SELL, "5", "50", date(2024, 6, 3)),  # a loss of 250, carried forward
    )
    split = datetime(2026, 5, 4, 7, 0, tzinfo=UTC)
    await worker.run(
        change_repo.insert_change,
        ShareChange(
            conid=IBGM, new_shares=4, old_shares=1, last_session=date(2026, 5, 1),
            effective_at=split, recorded_at=split, price_after=D(20), recorded_by="test",
            detail="a split",
        ),
    )  # fmt: skip
    book = book_of(shipped_settings, worker, clock, broker_profile="paper")
    hooks = await book.hooks(SHADOW)
    assert hooks.complete(IBGM, D(20))
    assert hooks.basis(IBGM) == D(500)
    # Two years later the loss still pays for the gain of a sale.
    gain = [(IBGM, D(20), D("37.5"))]  # 250 more than they cost
    assert hooks.trial_tax(gain, on=clock.now.date()) == 0
    assert hooks.trial_tax([(IBGM, D(20), D(50))], on=clock.now.date()) > 0


async def test_on_paper_the_owners_test_conversion_is_not_the_books(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    """As in the book's cash (D220): the conversion of a connectivity test counts for nothing, and
    the share the test bought is held by the book."""
    day = date(2026, 6, 1)
    await worker.run(fx_repo.record_rates, [FxRate("USD", day, D("0.9"), "test", clock.now)])
    test = await ordered(
        shipped_settings, worker, fill(EURUSD, SELL, "2500", "1.10", day, "2"),
        reason=TEST_CONVERSION,
    )  # fmt: skip
    share = await ordered(
        shipped_settings, worker, fill(IWDA, BUY, "1", "100", day, "1"), reason=TEST_CONVERSION
    )
    paper = book_of(shipped_settings, worker, clock, broker_profile="paper")
    outcome = await paper.catch_up()
    assert (outcome.outside, outcome.applied) == ([test.execution_id], [share.execution_id])
    assert [lot.security for lot in (await paper.engine()).lots()] == [security_key(IWDA)]


# ── a paper record worked out again ──


def realised(worker: StoreWorker) -> Awaitable[list[Realisation]]:
    first, last = year_bounds(2026)
    return worker.run(lots_repo.realisations_between, since=first, until=last)


async def test_a_paper_record_is_worked_out_again_from_its_own_trades(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    """A record that took the hand-made trades, as a real account's does."""
    await bought_and_traded_by_hand(shipped_settings, worker)
    shadow = fill(IBGM, BUY, "5", "100", BY_HAND).model_copy(update={"simulated": True})
    await ordered(shipped_settings, worker, shadow)  # the shadow book's: in no tax record
    await record(worker, fill(424242, BUY, "1", "10", BY_HAND))
    await book_of(shipped_settings, worker, clock).catch_up()
    state = await worker.run(lots_repo.load_tax_state)
    taken = await worker.run(lots_repo.taken_fills)
    (sold,) = await realised(worker)
    book = book_of(shipped_settings, worker, clock, broker_profile="paper")

    asked = await book.rebuild(actor="test", reason="a look", save=False)
    assert asked.before == state
    assert asked.outcomes_before == {"applied": 3, "incomplete": 1}
    assert asked.outcomes_after == {"applied": 1, "outside": 3}
    assert await worker.run(lots_repo.load_tax_state) == state  # a look changes nothing
    assert await worker.run(lots_repo.taken_fills) == taken
    assert await realised(worker) == [sold]

    made = await book.rebuild(actor="test", reason="trades of a paper test", save=True)
    assert made.after == await worker.run(lots_repo.load_tax_state)
    (lot,) = made.after.lots
    assert (lot.acquired_on, lot.cost, lot.deferred_loss) == (date(2026, 6, 1), D(101), 0)
    assert await realised(worker) == []  # the sale of before counts no more
    after = await book.catch_up()
    assert (after.applied, after.incomplete, after.outside) == ([], [], [])
    # What the book sells from here on counts, and only that.
    sale = await ordered(shipped_settings, worker, fill(IBGM, SELL, "1", "120", date(2026, 7, 1)))
    assert (await book.catch_up()).applied == [sale.execution_id]
    assert [r.gain for r in await realised(worker)] == [D(19)]


async def test_a_rebuild_reopens_a_settled_year_and_the_next_pass_settles_it(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    await ordered(shipped_settings, worker, fill(IBGM, BUY, "1", "100", date(2026, 6, 1)))
    await ordered(shipped_settings, worker, fill(IBGM, SELL, "1", "110", date(2026, 7, 1)))
    clock.now = datetime(2027, 1, 4, tzinfo=UTC)
    book = book_of(shipped_settings, worker, clock, broker_profile="paper")
    assert (await book.catch_up()).settled == [2026]
    await book.rebuild(actor="test", reason="again", save=True)
    assert (await book.engine()).ledger.settled() == ()
    assert (await book.catch_up()).settled == [2026]
    assert [s.gains for s in (await book.engine()).ledger.settled()] == [D(10)]


async def test_a_rebuild_stops_at_a_fill_that_waits_and_the_next_pass_goes_on(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    today = clock.now.date()
    first = await ordered(shipped_settings, worker, fill(IBGM, BUY, "1", "100", date(2026, 6, 1)))
    second = await ordered(shipped_settings, worker, fill(IWDA, BUY, "1", "100", today))
    book = book_of(shipped_settings, worker, clock, broker_profile="paper")
    made = await book.rebuild(actor="test", reason="again", save=True)
    assert made.waiting is not None
    assert "no USD rate recorded yet today" in made.waiting
    assert set(await worker.run(lots_repo.taken_fills)) == {first.execution_id}
    await worker.run(fx_repo.record_rates, [FxRate("USD", today, D("0.9"), "test", clock.now)])
    assert (await book.catch_up()).applied == [second.execution_id]


@pytest.mark.parametrize("profile", ["live", None])
async def test_only_a_paper_record_is_worked_out_again(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock, profile: Profile | None
) -> None:
    await bought_and_traded_by_hand(shipped_settings, worker)
    book = book_of(shipped_settings, worker, clock, broker_profile=profile)
    await book.catch_up()
    state = await worker.run(lots_repo.load_tax_state)
    with pytest.raises(TaxError, match="only a paper account's"):
        await book.rebuild(actor="test", reason="again", save=True)
    assert await worker.run(lots_repo.load_tax_state) == state


async def test_a_rebuild_that_cannot_be_saved_leaves_the_record_as_it_was(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    await bought_and_traded_by_hand(shipped_settings, worker)
    await book_of(shipped_settings, worker, clock).catch_up()
    state = await worker.run(lots_repo.load_tax_state)
    taken = await worker.run(lots_repo.taken_fills)
    results = await realised(worker)
    (one, *_) = taken.values()
    with pytest.raises((StoreError, sqlite3.Error)):
        await worker.run(
            lots_repo.record_tax_rebuild, [(one, ()), (one, ())],  # a fill taken twice
            changes=(), entries=(), state=state, at=clock.now, actor="test", reason="broken",
        )  # fmt: skip
    assert await worker.run(lots_repo.load_tax_state) == state
    assert await worker.run(lots_repo.taken_fills) == taken
    assert await realised(worker) == results


# ── the annual report ──


async def test_the_annual_report_lists_realised_results_and_deferred_losses(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    book = book_of(shipped_settings, worker, clock)
    await record(
        worker,
        fill(IBGM, BUY, "10", "100", date(2026, 1, 5)),
        fill(IBGM, SELL, "10", "80", date(2026, 11, 2)),  # a loss waiting for a buy-back
        fill(EXV1, BUY, "4", "20", date(2026, 2, 2)),
        fill(EXV1, SELL, "2", "15", date(2026, 3, 2)),  # deferred: two units still held
        fill(IWDA, BUY, "1", "100", date(2026, 1, 5)),  # a lot with no deferred loss
    )
    await worker.run(
        fx_repo.record_rates, [FxRate("USD", date(2026, 1, 5), D("0.9"), "test", clock.now)]
    )
    await book.catch_up()
    engine = await book.engine()
    first, last = year_bounds(2026)
    assert (first, last) == (date(2026, 1, 1), date(2026, 12, 31))
    earlier = Realisation(
        security=str(IBGM), lot_id="L0", acquired_on=date(2025, 1, 2), disposed_on=date(2025, 6, 2),
        quantity=D(1), proceeds=D(1), cost=D(1), released=D(0), deferred=D(0),
    )  # fmt: skip
    text = annual_csv(
        2026,
        realisations=[
            earlier,  # another year's: not this report's
            *await worker.run(lots_repo.realisations_between, since=first, until=last),
        ],
        lots=engine.lots(),
        windows=engine.loss_windows(),
        summary=engine.ledger.provisional(2026),
        settled=False,
        identities={str(IBGM): "IE00B1FZS806"},
    )
    rows = list(csv.DictReader(io.StringIO(text)))
    sections = [row["section"] for row in rows]
    assert sections.count("realised") == 2
    assert "deferred_on_lot" in sections
    assert "deferred_pending" in sections
    assert f"IE00B1FZS806 ({IBGM})" in [row["security"] for row in rows]
    assert rows[-1]["section"] == "summary"
    assert "provisional" in rows[-1]["note"]
    assert "not tax advice" in rows[-1]["note"]


# ── a jurisdiction switch swaps the policy, with no code change ──


async def test_switching_the_jurisdiction_swaps_the_policy_without_code(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock, tmp_path: Path
) -> None:
    config_dir = tmp_path / "config"
    shutil.copytree(Path(__file__).resolve().parents[2] / "config", config_dir)
    spain = (config_dir / "jurisdictions" / "es.yaml").read_text(encoding="utf-8")
    elsewhere = spain.replace("id: es", "id: xx").replace("name: Spain", "name: Elsewhere")
    elsewhere = elsewhere.replace("  tax: es_irpf", "  tax: generic")
    (config_dir / "jurisdictions" / "xx.yaml").write_text(elsewhere, encoding="utf-8")
    owner = config_dir / "owner.yaml"
    owner.write_text(
        owner.read_text(encoding="utf-8").replace("jurisdiction: es", "jurisdiction: xx")
    )
    settings = load_config(config_dir).settings
    assert settings.jurisdiction == "xx"
    book = book_of(settings, worker, clock, settings.jurisdiction, config_dir)
    assert book.policy.policy_id == "generic"
    await record(
        worker,
        fill(IBGM, BUY, "10", "100", date(2026, 1, 5)),
        fill(IBGM, SELL, "10", "80", date(2026, 3, 2)),
        fill(IBGM, BUY, "10", "85", date(2026, 3, 20)),
    )
    await book.catch_up()
    # Without the two-month rule the loss stays in the year; under es_irpf it would leave it.
    assert (await book.engine()).ledger.provisional(2026).gains == D(-200)
    assert (await book.hooks(PAPER)).purchase_defers_loss(IBGM, date(2026, 3, 21)) is False


async def test_a_year_with_a_loss_window_still_open_waits_to_settle(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    book = book_of(shipped_settings, worker, clock)
    await record(
        worker,
        fill(IBGM, BUY, "10", "100", date(2026, 1, 5)),
        fill(IBGM, SELL, "10", "90", date(2026, 12, 15)),  # its window runs to February
    )
    clock.now = datetime(2027, 1, 10, tzinfo=UTC)
    assert (await book.catch_up()).settled == []
    clock.now = datetime(2027, 2, 16, tzinfo=UTC)
    assert (await book.catch_up()).settled == [2026]


# ── the decision hooks over the live lots ──


async def test_the_hooks_answer_from_the_live_lots(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    book = book_of(shipped_settings, worker, clock)
    await record(
        worker,
        fill(IBGM, BUY, "10", "100", date(2026, 1, 5)),
        fill(IBGM, SELL, "4", "80", date(2026, 11, 20)),  # a loss: its window runs to January
    )
    await book.catch_up()
    hooks = await book.hooks(PAPER)
    (lot,) = hooks.lots(IBGM)
    assert lot.quantity == D(6)
    assert hooks.basis(IBGM) == D(600)  # six units at 100, no loss deferred onto them
    assert hooks.complete(IBGM, D(6))
    assert not hooks.complete(EXV1, D(0))  # nothing the lots ever held
    gain = hooks.tax_cost(IBGM, units=D(2), price=D(130), on=date(2026, 12, 1))
    assert gain.realised == D(60)
    assert gain.tax == 0  # the year's loss of 80 absorbs it
    buy_back = hooks.wash_sale_conflict(
        IBGM, side=OrderSide.BUY, units=D(4), price=D(85), on=date(2026, 12, 1)
    )
    assert buy_back is not None
    assert buy_back.kind == "purchase_defers_earlier_loss"
    assert buy_back.dates == (date(2026, 11, 20),)
    sale = hooks.wash_sale_conflict(
        IBGM, side=OrderSide.SELL, units=D(2), price=D(90), on=date(2026, 12, 1)
    )
    assert sale is None  # the units held were bought outside the window: the loss counts now
    (loss,) = hooks.harvestable_losses({IBGM: D(90)}, on=date(2026, 12, 1))
    assert (loss.security, loss.quantity, loss.unrealised_loss) == (str(IBGM), D(6), D(60))
    assert hooks.provisional(2026).gains < 0
    engine = await book.engine()  # restored from the store: its ledger holds the year
    with pytest.raises(TaxError, match="only when it holds nothing"):
        engine.ledger.restore(engine.ledger.snapshot())


async def test_a_conversion_on_a_pair_without_the_base_currency_is_incomplete(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    currency = shipped_settings.execution.currency
    yen = currency.pairs[0].model_copy(
        update={"symbol": "USD.JPY", "conid": 15016059, "base": "USD", "quote": "JPY"}
    )
    execution = shipped_settings.execution.model_copy(
        update={"currency": currency.model_copy(update={"pairs": [*currency.pairs, yen]})}
    )
    settings = shipped_settings.model_copy(update={"execution": execution})
    book = book_of(settings, worker, clock)
    cross = fill(15016059, BUY, "100", "150", date(2026, 6, 1))
    await record(worker, cross)
    (why,) = (await book.catch_up()).incomplete
    assert "the pair USD.JPY does not name the base currency" in why


async def test_a_fill_of_an_instrument_without_tax_facts_is_incomplete(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    book = book_of(without_isin(shipped_settings, IBGM), worker, clock)
    await record(worker, fill(IBGM, BUY, "1", "100", date(2026, 6, 1)))
    (why,) = (await book.catch_up()).incomplete
    assert "has no tax facts (an ISIN in its universe attributes)" in why


async def test_saved_lots_under_a_key_no_security_has_refuse_to_load(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    stray = TaxLot(
        lot_id="L1", security="not-a-conid", acquired_on=date(2026, 1, 2), quantity=D(1),
        cost=D(1), deferred_loss=D(0), replacement_units=D(0),
    )  # fmt: skip
    await worker.run(lots_repo.save_tax_lots, [stray], saved_at=clock.now)
    with pytest.raises(TaxError, match="not-a-conid"):
        await book_of(shipped_settings, worker, clock).engine()


async def test_a_profile_that_keeps_no_currency_lots_counts_no_currency_result(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock, tmp_path: Path
) -> None:
    config_dir = tmp_path / "config"
    shutil.copytree(Path(__file__).resolve().parents[2] / "config", config_dir)
    spain = config_dir / "jurisdictions" / "es.yaml"
    text = spain.read_text(encoding="utf-8")
    assert "kept_as_lots: true" in text
    spain.write_text(text.replace("kept_as_lots: true", "kept_as_lots: false"), encoding="utf-8")
    book = book_of(shipped_settings, worker, clock, "es", config_dir)
    assert book.policy.currency_lots is False
    await worker.run(
        fx_repo.record_rates,
        [FxRate("USD", date(2026, 6, 2), D("0.9"), "test", clock.now)],
    )
    await record(
        worker,
        fill(EURUSD, BUY, "1000", "1.10", date(2026, 6, 1)),  # euros into dollars
        fill(IWDA, BUY, "1", "100", date(2026, 6, 2)),  # dollars paid out
        fill(EURUSD, SELL, "500", "1.20", date(2026, 6, 3)),  # dollars back into euros
    )
    outcome = await book.catch_up()
    assert len(outcome.applied) == 3
    engine = await book.engine()
    assert [lot.security for lot in engine.lots()] == [str(IWDA)]
    assert engine.ledger.provisional(2026).gains == 0
    with pytest.raises(TaxError, match="keeps no lots of a currency: CCY:USD"):
        await book.with_openings([opening("CCY:USD", "5", "4", date(2025, 1, 2), clock.now)])


def test_an_etc_is_a_debt_security_for_tax(shipped_settings: ObliskConfig) -> None:
    """An ETC is secured notes, not a share of a fund: the tax book reads it as a bond, as Session
    4c's pre-registration taxed the gold ETC."""
    directory = UniverseDirectory.from_settings(shipped_settings)
    facts = universe_tax_facts(shipped_settings.universe)
    igln = shipped_settings.universe.instrument("IGLN")
    assert igln is not None
    assert igln.conid is not None
    identity = identity_of(igln.conid, directory, facts)
    assert identity is not None
    assert identity.kind is SecurityKind.BOND
    assert identity.isin == "IE00B4ND3602"


# ── splits ──


async def split(
    worker: StoreWorker, new: int, old: int, last: date, *, conid: int = IBGM
) -> ShareChange:
    """A split whose last session on the old shares was ``last``."""
    after = datetime(last.year, last.month, last.day, 22, 0, tzinfo=UTC)
    change = ShareChange(
        conid=conid, new_shares=new, old_shares=old, last_session=last, effective_at=after,
        recorded_at=after + timedelta(hours=12), price_after=D(10), recorded_by="test",
        detail="test",
    )  # fmt: skip
    stored: ShareChange = await worker.run(change_repo.insert_change, change)
    return stored


async def test_a_split_moves_no_cost_and_sells_nothing(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    book = book_of(shipped_settings, worker, clock)
    await record(
        worker,
        fill(IBGM, BUY, "10", "100", date(2026, 3, 2)),
        fill(IBGM, BUY, "5", "110", date(2026, 4, 1)),
    )
    await book.catch_up()
    await split(worker, 10, 1, date(2026, 5, 4))
    outcome = await book.catch_up()
    assert (outcome.applied, outcome.incomplete) == ([], [])
    assert outcome.notes == [f"conid {IBGM}'s lots are on its new shares"]
    engine = await book.engine()
    assert [(lot.quantity, lot.cost) for lot in engine.lots()] == [
        (D(100), D(1000)),
        (D(50), D(550)),
    ]
    assert await realised(worker) == []
    # Twelve of the old shares are 120 of the new: a sale of them earns what it would have.
    await record(worker, fill(IBGM, SELL, "120", "12", date(2026, 9, 1)))
    await book.catch_up()
    assert sum(r.counted for r in await realised(worker)) == D(1440) - D(1000) - D(220)
    assert (await book.catch_up()).notes == []  # taken once
    assert (await book.hooks(PAPER)).complete(IBGM, D(30))


async def test_what_the_broker_lists_late_goes_in_on_its_own_shares(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    book = book_of(shipped_settings, worker, clock)
    await split(worker, 10, 1, date(2026, 5, 4))
    await book.catch_up()
    await record(
        worker,
        fill(IBGM, BUY, "3", "100", date(2026, 5, 4)),  # on the old shares, listed after
        fill(IBGM, BUY, "7", "10", date(2026, 5, 5)),  # on the new ones
    )
    await book.catch_up()
    lots = (await book.engine()).lots()
    assert [(lot.quantity, lot.cost) for lot in lots] == [(D(30), D(300)), (D(7), D(70))]


async def test_a_rebuild_takes_the_splits_in_their_place(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    await bought_and_traded_by_hand(shipped_settings, worker)
    change = await split(worker, 10, 1, date(2026, 11, 30))
    book = book_of(shipped_settings, worker, clock, broker_profile="paper")
    await book.catch_up()
    lots = (await book.engine()).lots()
    await book.rebuild(actor="test", reason="again", save=True)
    assert await worker.run(lots_repo.taken_changes) == {change.change_id}
    assert (await book.engine()).lots() == lots
    assert (await book.catch_up()).notes == []


async def test_a_reverse_split_keeps_the_fraction_in_the_lots(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    book = book_of(shipped_settings, worker, clock)
    await record(
        worker,
        fill(IBGM, BUY, "10", "3", date(2026, 3, 2)),
        fill(IBGM, BUY, "15", "4", date(2026, 4, 1)),
    )
    await split(worker, 1, 10, date(2026, 5, 4))
    await book.catch_up()
    assert [(lot.quantity, lot.cost) for lot in (await book.engine()).lots()] == [
        (D(1), D(30)),
        (D("1.5"), D(60)),
    ]
    hooks = await book.hooks(PAPER)
    assert hooks.complete(IBGM, D(2))  # the broker holds the whole shares
    assert hooks.complete(IBGM, D("2.5"))
    assert not hooks.complete(IBGM, D(3))


async def test_a_loss_waiting_for_its_two_months_follows_the_new_shares(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    """A loss of 200 on ten shares, a split, and a rebuy of fifty new ones, half of what was
    sold: half of the loss waits with them."""
    book = book_of(shipped_settings, worker, clock)
    await record(
        worker,
        fill(IBGM, BUY, "10", "100", date(2026, 1, 5)),
        fill(IBGM, SELL, "10", "80", date(2026, 3, 2)),
    )
    await book.catch_up()
    await split(worker, 7, 1, date(2026, 3, 9), conid=EXV1)  # another security's changes nothing
    await split(worker, 10, 1, date(2026, 3, 10))
    await record(worker, fill(IBGM, BUY, "50", "8.5", date(2026, 3, 20)))
    await book.catch_up()
    (lot,) = (await book.engine()).lots()
    assert (lot.quantity, lot.deferred_loss, lot.replacement_units) == (D(50), D(100), D(50))
    # And a lot that carries one keeps it through another split.
    await split(worker, 1, 5, date(2026, 4, 10))
    await book.catch_up()
    (lot,) = (await book.engine()).lots()
    assert (lot.quantity, lot.deferred_loss, lot.replacement_units) == (D(10), D(100), D(10))


@pytest.mark.parametrize("profile", ["paper", "live"])
async def test_a_split_learned_after_a_trade_of_its_new_shares_puts_the_record_right(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock, profile: Profile
) -> None:
    """The bot sold thirty new shares before it knew: they had been taken as thirty old ones."""
    held = await ordered(shipped_settings, worker, fill(IBGM, BUY, "50", "100", date(2026, 3, 2)))
    book = book_of(shipped_settings, worker, clock, broker_profile=profile)
    await ordered(shipped_settings, worker, fill(IBGM, SELL, "30", "11", date(2026, 5, 5)))
    await book.catch_up()
    assert sum(r.counted for r in await realised(worker)) == D(330) - D(3000)  # a false loss
    await split(worker, 10, 1, date(2026, 5, 4))
    outcome = await book.catch_up()
    assert outcome.notes == [
        "the record was worked out again: conid 43614383 split before a trade the lots took as "
        "one of its old shares"
    ]
    assert sum(r.counted for r in await realised(worker)) == D(330) - D(300)
    (lot,) = (await book.engine()).lots()
    assert (lot.quantity, lot.cost) == (D(470), D(4700))
    assert held.execution_id in await worker.run(lots_repo.taken_fills)
    assert (await book.catch_up()).notes == []


# ── what the account held before the bot, and what it was paid (D249) ──


def opening(security: str, quantity: str, cost: str, bought: date, entered: datetime) -> OpeningLot:
    return OpeningLot(
        security=security, acquired_on=bought, quantity=D(quantity), cost=D(cost),
        entered_at=entered, entered_by="test", note="the broker's statement",
    )  # fmt: skip


async def enter(worker: StoreWorker, lot: OpeningLot) -> OpeningLot:
    return await worker.run(entry_repo.add_opening, lot)


async def paid(
    worker: StoreWorker,
    clock: Clock,
    amount: str,
    kind: AdjustmentKind,
    *,
    currency: str = "EUR",
    shown: date = date(2026, 11, 30),
    in_book: bool = True,
    **said: Any,
) -> int:
    """A cash change the broker showed on ``shown``, classified as ``kind`` with what is ``said``
    of it; the flow's number."""
    at = datetime(shown.year, shown.month, shown.day, 11, 0, tzinfo=UTC)
    event = await worker.run(capital_repo.note_unexplained, currency, D(amount), at=at)
    ledger = CashLedger(worker, base_currency="EUR", now=clock)
    flow = ledger.classification(event, kind, actor="test", in_book=in_book, note=None)
    terms = ledger.terms(
        flow, **({"on": None, "gross": None, "withheld": None, "country": None} | said), seen=shown
    )
    made = await ledger.classify(event, flow, actor="test", terms=terms)
    assert made.flow_id is not None
    return made.flow_id


async def dollar(worker: StoreWorker, on: date, rate: str) -> None:
    at = datetime(on.year, on.month, on.day, 9, 0, tzinfo=UTC)
    await worker.run(fx_repo.record_rates, [FxRate("USD", on, D(rate), "test", at)])


async def entries(worker: StoreWorker) -> dict[int, TakenEntry]:
    """What the saved record made of each income flow."""
    taken = await worker.run(entry_repo.taken_entries)
    return {one.entry_id: one for one in taken if one.entry == "flow"}


async def rebuilds(worker: StoreWorker) -> list[str]:
    return await worker.run(
        lambda store: [
            row["reason"]
            for row in store.execute("SELECT reason FROM tax_rebuilds ORDER BY rebuild_id")
        ]
    )


async def test_what_the_account_held_before_the_bot_is_sold_first(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    """A sale of units the bot never bought is accounted for once they are entered, and the hooks
    answer for the holding."""
    book = book_of(shipped_settings, worker, clock)
    await record(
        worker,
        fill(IBGM, BUY, "10", "100", date(2026, 3, 2)),
        fill(IBGM, SELL, "15", "110", date(2026, 5, 4)),
    )
    first = await book.catch_up()
    assert len(first.incomplete) == 1  # 15 sold, 10 bought
    assert not (await book.hooks(ExecutionMode.LIVE)).complete(IBGM, D(15))
    await enter(worker, opening(str(IBGM), "20", "1800", date(2024, 6, 3), clock.now))
    again = await book.catch_up()
    assert again.notes == ["the record was worked out again: L1 entered"]
    (sold,) = await realised(worker)
    assert (sold.acquired_on, sold.quantity, sold.cost) == (date(2024, 6, 3), D(15), D(1350))
    hooks = await book.hooks(ExecutionMode.LIVE)
    assert hooks.complete(IBGM, D(15))
    assert hooks.basis(IBGM) == D(450) + D(1000)
    # Nothing new: the record stands, and is not worked out at every heartbeat.
    assert (await book.catch_up()).notes == []
    assert await rebuilds(worker) == ["L1 entered"]


async def test_a_cancelled_opening_lot_leaves_the_record_as_without_it(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    book = book_of(shipped_settings, worker, clock)
    await record(worker, fill(IBGM, BUY, "10", "100", date(2026, 3, 2)))
    await book.catch_up()
    before = (await book.engine()).lots()
    await enter(worker, opening(str(IBGM), "20", "1800", date(2024, 6, 3), clock.now))
    await book.catch_up()
    assert (await book.engine()).quantity(str(IBGM)) == D(30)
    await worker.run(entry_repo.cancel_opening, 1, at=clock.now)
    assert (await book.catch_up()).notes == ["the record was worked out again: L1 cancelled"]
    assert (await book.engine()).lots() == before
    with pytest.raises(StoreError, match="unknown or already cancelled"):
        await worker.run(entry_repo.cancel_opening, 1, at=clock.now)


async def test_a_wrong_opening_lot_is_corrected_without_losing_the_sale_that_rests_on_it(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    book = book_of(shipped_settings, worker, clock)
    await enter(worker, opening(str(IBGM), "20", "1800", date(2024, 6, 3), clock.now))
    await record(worker, fill(IBGM, SELL, "15", "110", date(2026, 5, 4)))
    await book.catch_up()
    with pytest.raises(TaxError, match="no longer count 1 trade"):
        await book.with_openings([])
    await enter(worker, opening(str(IBGM), "20", "2000", date(2024, 6, 3), clock.now))
    await worker.run(entry_repo.cancel_opening, 1, at=clock.now)
    assert (await book.catch_up()).notes == [
        "the record was worked out again: L2 entered; L1 cancelled"
    ]
    (sold,) = await realised(worker)
    assert sold.cost == D(1500)


@pytest.mark.parametrize(
    ("entered", "units"),
    [(datetime(2026, 5, 1, tzinfo=UTC), "10"), (datetime(2026, 9, 1, tzinfo=UTC), "20")],
    ids=["before the split", "after it"],
)
async def test_an_opening_lot_counts_the_shares_of_the_day_it_is_entered(
    shipped_settings: ObliskConfig,
    worker: StoreWorker,
    clock: Clock,
    entered: datetime,
    units: str,
) -> None:
    """Two new shares for one in June: 10 entered before it or 20 entered after are one holding."""
    await split(worker, 2, 1, date(2026, 6, 1))
    await enter(worker, opening(str(IBGM), units, "900", date(2024, 6, 3), entered))
    book = book_of(shipped_settings, worker, clock)
    await book.catch_up()
    (lot,) = (await book.engine()).lots()
    assert (lot.quantity, lot.cost, lot.acquired_on) == (D(20), D(900), date(2024, 6, 3))


async def test_dollars_held_before_the_bot_are_paid_out_at_their_cost(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    book = book_of(shipped_settings, worker, clock)
    day = date(2026, 5, 4)
    await dollar(worker, day, "0.9")
    await enter(worker, opening("CCY:USD", "500", "480", date(2025, 2, 3), clock.now))
    await record(worker, fill(IWDA, BUY, "1", "99", day, "1"))
    outcome = await book.catch_up()
    assert not any("no lots" in note for note in outcome.notes)
    (used,) = await realised(worker)
    assert (used.security, used.quantity, used.cost, used.proceeds) == (
        "CCY:USD", D(100), D(96), D(90),
    )  # fmt: skip


async def test_opening_lots_are_refused_where_they_mean_nothing(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    lot = opening(str(IBGM), "1", "100", date(2025, 1, 2), clock.now)
    for profile in ("paper", None):
        other = book_of(shipped_settings, worker, clock, broker_profile=profile)
        with pytest.raises(TaxError, match="opening lots are the real account's"):
            await other.with_openings([lot])
    book = book_of(without_isin(shipped_settings, IBGM), worker, clock)
    with pytest.raises(TaxError, match="which no tax facts describe"):
        await book.with_openings([lot])
    with pytest.raises(ValidationError, match="bought before it is entered"):
        opening(str(IBGM), "1", "100", date(2027, 1, 2), clock.now)
    # A trial saves nothing.
    made = await book_of(shipped_settings, worker, clock).with_openings([lot])
    assert [one.quantity for one in made.after.lots] == [D(1)]
    assert (await book_of(shipped_settings, worker, clock).engine()).lots() == ()


async def test_a_real_record_is_not_worked_out_again_at_the_price_of_a_trade_it_counted(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    """The fund sold whole last spring left the universe: counting the past again would lose it."""
    await record(
        worker,
        fill(IBGM, BUY, "10", "100", date(2026, 3, 2)),
        fill(IBGM, SELL, "10", "110", date(2026, 5, 4)),
    )
    await book_of(shipped_settings, worker, clock).catch_up()
    results = await realised(worker)
    await enter(worker, opening(str(EXV1), "1", "20", date(2025, 1, 2), clock.now))
    gone = without_isin(shipped_settings, IBGM)
    with pytest.raises(TaxError, match=r"not worked out again \(L1 entered\).*2 trade\(s\)"):
        await book_of(gone, worker, clock).catch_up()
    assert await realised(worker) == results
    # On paper nothing rests on the record: it is worked out with what is known, and what the
    # account held is not the managed book's.
    paper = book_of(gone, worker, clock, broker_profile="paper")
    assert (await paper.catch_up()).notes == ["the record was worked out again: L1 entered"]
    assert (await paper.engine()).lots() == ()
    assert (await paper.catch_up()).notes == []


async def test_dividends_and_interest_enter_the_year_they_were_paid_in(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    book = book_of(shipped_settings, worker, clock)
    shown = await paid(worker, clock, "12.50", AdjustmentKind.INTEREST)
    earlier = await paid(
        worker, clock, "8", AdjustmentKind.DIVIDEND, in_book=False, on=date(2025, 12, 30)
    )
    assert (await book.catch_up()).notes == [
        f"the record was worked out again: F{shown}, F{earlier} entered"
    ]
    ledger = (await book.engine()).ledger
    assert ledger.provisional(2026).income == D("12.5")
    (before,) = ledger.settled()  # 2025 is over: it settled with the dividend in it
    assert (before.tax_year, before.income) == (2025, D(8))
    assert (await book.catch_up()).notes == []


async def test_tax_kept_in_the_united_states_is_credited_up_to_the_treatys_rate(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    """15 % is credited whole; of 30 % (no form signed) only the treaty's 15 % is."""
    book = book_of(shipped_settings, worker, clock)
    await dollar(worker, date(2026, 11, 27), "0.9")  # a Friday; paid on the Monday after it
    dividend = AdjustmentKind.DIVIDEND
    right = await paid(worker, clock, "85", dividend, currency="USD", withheld=D(15), country="US")
    wrong = await paid(worker, clock, "70", dividend, currency="USD", gross=D(100), country="US")
    await book.catch_up()
    taken = await entries(worker)
    assert taken[right].income == CountedIncome(
        date(2026, 11, 30), D("90.0"), D("13.5"), D("13.500"), "US"
    )
    assert taken[right].detail == "counted; the tax US kept is credited"
    counted = taken[wrong].income
    assert counted is not None
    assert (counted.gross, counted.withheld, counted.credited) == (D(90), D(27), D("13.5"))
    assert "up to 15% of the income" in taken[wrong].detail
    engine = await book.engine()
    summary = engine.ledger.provisional(2026)
    assert summary.income == D(180)
    assert summary.tax_before_credit == D("34.2")  # 19 % of 180
    assert summary.foreign_tax_credit == D(27)
    # What arrived, and no more, is now held in dollars.
    assert [(lot.quantity, lot.cost) for lot in engine.lots("CCY:USD")] == [
        (D(85), D("76.5")),
        (D(70), D(63)),
    ]


async def test_tax_kept_where_the_profile_states_no_rate_is_not_credited(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    book = book_of(shipped_settings, worker, clock)
    irish = await paid(
        worker, clock, "80", AdjustmentKind.INTEREST, gross=D(100), withheld=D(20), country="IE"
    )
    # The profile's rate for the United States is for dividends.
    american = await paid(
        worker, clock, "70", AdjustmentKind.INTEREST, withheld=D(30), country="US"
    )
    await book.catch_up()
    taken = await entries(worker)
    assert "the tax IE kept is not credited" in taken[irish].detail
    assert "the tax US kept is not credited" in taken[american].detail
    summary = (await book.engine()).ledger.provisional(2026)
    assert (summary.income, summary.foreign_tax_credit) == (D(200), D(0))


async def test_money_out_and_tax_kept_apart_are_listed_and_lower_nothing(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    book = book_of(shipped_settings, worker, clock)
    whole = await paid(
        worker, clock, "100", AdjustmentKind.DIVIDEND, gross=D(100), withheld=D(15), country="US"
    )
    apart = await paid(worker, clock, "-15", AdjustmentKind.WITHHOLDING_TAX)
    margin = await paid(worker, clock, "-3", AdjustmentKind.INTEREST)
    await paid(worker, clock, "-2", AdjustmentKind.FEE)  # no income at all
    await book.catch_up()
    taken = await entries(worker)
    assert {number: one.outcome for number, one in taken.items()} == {
        whole: "applied", apart: "outside", margin: "outside",
    }  # fmt: skip
    assert "counts with the income it was kept from" in taken[apart].detail
    assert "lowers no income" in taken[margin].detail
    summary = (await book.engine()).ledger.provisional(2026)
    assert (summary.income, summary.foreign_tax_credit) == (D(100), D(15))


async def test_on_paper_only_the_books_income_counts(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    book = book_of(shipped_settings, worker, clock, broker_profile="paper")
    mine = await paid(worker, clock, "5", AdjustmentKind.DIVIDEND)
    other = await paid(worker, clock, "900", AdjustmentKind.INTEREST, in_book=False)
    await book.catch_up()
    taken = await entries(worker)
    assert (taken[mine].outcome, taken[other].outcome) == ("applied", "outside")
    assert (await book.engine()).ledger.provisional(2026).income == D(5)


async def test_income_without_a_rate_near_its_day_is_reported_once(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    book = book_of(shipped_settings, worker, clock)
    await dollar(worker, date(2026, 11, 2), "0.9")  # four weeks before: too old
    number = await paid(worker, clock, "10", AdjustmentKind.DIVIDEND, currency="USD")
    outcome = await book.catch_up()
    assert outcome.incomplete == [
        f"F{number}: no USD rate was recorded in the 7 days to 2026-11-30, when it was paid"
    ]
    assert (await entries(worker))[number].outcome == "incomplete"
    assert (await book.engine()).lots() == ()
    second = await paid(worker, clock, "1", AdjustmentKind.INTEREST)
    later = await book.catch_up()  # worked out again for the interest: the dividend is old news
    assert (later.incomplete, later.notes) == (
        [], [f"the record was worked out again: F{second} entered"],
    )  # fmt: skip


@pytest.mark.parametrize("profile", ["live", "paper"])
async def test_a_settled_year_that_learns_of_a_dividend_says_how_its_tax_changed(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock, profile: Profile
) -> None:
    await paid(worker, clock, "100", AdjustmentKind.INTEREST)
    clock.now = datetime(2027, 1, 4, 12, 0, tzinfo=UTC)
    book = book_of(shipped_settings, worker, clock, broker_profile=profile)
    assert (await book.catch_up()).settled == [2026]
    await paid(worker, clock, "50", AdjustmentKind.DIVIDEND, shown=date(2026, 12, 30))
    outcome = await book.catch_up()
    assert outcome.settled == [2026]
    (year,) = (await book.engine()).ledger.settled()
    assert year.income == D(150)
    expected = [YearChange(2026, D(19), D("28.5"))] if profile == "live" else []
    assert outcome.changed_years == expected
    await paid(worker, clock, "20", AdjustmentKind.INTEREST, shown=date(2027, 1, 4))
    later = await book.catch_up()  # income of the open year: the settled one owes what it did
    assert (later.settled, later.changed_years) == ([2026], [])


async def test_terms_the_store_cannot_read_stop_the_record(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    number = await paid(worker, clock, "85", AdjustmentKind.DIVIDEND)

    def damage(store: Store) -> None:
        store.execute(
            "INSERT INTO flow_income (flow_id, received_on, gross, withheld, source_country) "
            "VALUES (?, '2026-11-30', '100 or so', '15', 'US')",
            (number,),
        )

    await worker.run(damage)
    with pytest.raises(StoreError, match="a flow_income row cannot be read"):
        await book_of(shipped_settings, worker, clock).catch_up()
    assert await entries(worker) == {}  # nothing is counted with what the owner said left out


async def test_a_reclassified_dividend_replaces_what_the_record_counted(
    shipped_settings: ObliskConfig, worker: StoreWorker, clock: Clock
) -> None:
    book = book_of(shipped_settings, worker, clock)
    first = await paid(worker, clock, "85", AdjustmentKind.DIVIDEND)
    await book.catch_up()
    ledger = CashLedger(worker, base_currency="EUR", now=clock)
    flow = await ledger.matched_flow(first)
    replacement = ledger.reclassification(
        flow, AdjustmentKind.DIVIDEND, actor="t", in_book=None, note=None, restated=True
    )
    terms = ledger.terms(
        replacement, on=None, gross=None, withheld=D(15), country="US",
        seen=await ledger.seen_on(flow),
    )  # fmt: skip
    made = await ledger.reclassify(flow, replacement, terms)
    outcome = await book.catch_up()
    assert outcome.notes == [
        f"the record was worked out again: F{made.flow_id} entered; F{first} cancelled"
    ]
    assert (await book.engine()).ledger.provisional(2026).income == D(100)


async def test_the_entries_rows_the_store_cannot_read_fail_loudly(worker: StoreWorker) -> None:
    await enter(worker, opening("1", "1", "1", date(2025, 1, 2), datetime(2026, 1, 1, tzinfo=UTC)))

    def spoil(store: Store) -> None:
        store.execute("DROP TRIGGER tax_openings_identity_fixed")
        store.execute("UPDATE tax_openings SET quantity = '1x'")

    await worker.run(spoil)
    with pytest.raises(StoreError, match="tax_openings row cannot be read"):
        await worker.run(entry_repo.openings)
    await worker.run(
        lambda store: store.execute(
            "INSERT INTO tax_entries (entry, entry_id, outcome, detail, received_on, gross, "
            "withheld, credited, taken_at) VALUES ('flow', 1, 'applied', 'x', '2026-01-01', 'x', "
            "'0', '0', '2026-01-01T00:00:00Z')"
        )
    )
    with pytest.raises(StoreError, match="not a decimal"):
        await worker.run(entry_repo.taken_entries)
