"""The thesis book over the fake broker: one owner idea from ``idea add`` to a shadow fill, its
exit at the invalidation and its grade in the digest; and the failure branches of its money path.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import asyncio
import io
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import ideas_rig
import pytest
from alarm_rig import SPY, alarmed, confirmed
from currency_rig import reading, seed_policy_rates
from eligibility_double import AllowlistEligibility
from service_rig import CURRENCY, EMIM, ServiceRig
from tests.unit.test_stocks_abroad import hold
from thesis_rig import draft

from obliskiq.capital.allocation import THESIS_BOOK
from obliskiq.capital.entry import ExamSource
from obliskiq.capital.planner import FundingPlan
from obliskiq.cli import idea as idea_cli
from obliskiq.cli.app import EXIT_INVALID, EXIT_OK, run
from obliskiq.config import ObliskConfig
from obliskiq.config.schema_sources import ReceiptConfig
from obliskiq.data.candidates import parse_ishares
from obliskiq.decision import rebalance_thesis, thesis_intake
from obliskiq.decision.rebalance_thesis import ThesisPlan, ThesisRebalancer
from obliskiq.decision.share_isin import FoundIsin
from obliskiq.decision.thesis_intake import ThesisIntake
from obliskiq.decision.thesis_options import ThesisOptions
from obliskiq.domain.enums import AssetClass, InstrumentRole
from obliskiq.domain.instrument import Instrument
from obliskiq.domain.market import Bar
from obliskiq.domain.orders import (
    ExecutionMode,
    HoldingAssignment,
    IntentRole,
    IntentState,
    ModeChange,
    OrderIntent,
    OrderSide,
    ReconcileFinding,
    ReconcileRun,
    ReconcileStatus,
    Sleeve,
)
from obliskiq.domain.research import ExamReading
from obliskiq.domain.share_change import ShareDoubt
from obliskiq.domain.stocks import BoardLot, FiledIsin, IsinDataSet, StockBar, StockListing
from obliskiq.domain.thesis import (
    Conviction,
    Expression,
    Thesis,
    ThesisDraft,
    ThesisSource,
    ThesisState,
    View,
)
from obliskiq.errors import CalendarError, ObliskError
from obliskiq.execution.instruments import UniverseDirectory, describe_pinned
from obliskiq.execution.runtime import schedule_references
from obliskiq.llm.analyst import Proposal
from obliskiq.llm.analyst_prompts import DraftAnswer
from obliskiq.orchestration import jobs
from obliskiq.orchestration.assemble import build_thesis_book
from obliskiq.orchestration.parts import build_capital
from obliskiq.store import Store, open_database, repos
from obliskiq.store import breakers as breaker_repo
from obliskiq.store import fx as fx_repo
from obliskiq.store import ledger as ledger_repo
from obliskiq.store import orders as repo
from obliskiq.store import stocks as stocks_repo
from obliskiq.store import theses as thesis_repo
from obliskiq.store import universe as universe_repo
from obliskiq.store.breakers import ManagedReading
from obliskiq.store.h13 import H13Look, book_capital, record_h13_look
from obliskiq.store.ledger import SegmentState
from obliskiq.store.live_checks import live_checks
from obliskiq.store.scoreboard import AllocationEvent, record_allocation
from obliskiq.store.share_changes import open_doubt
from obliskiq.tax.book import identity_of

D = Decimal
#: SPPW on Xetra's ETF segment, and FCX, ALB and CCJ on the NYSE (config/universe.yaml).
SPPW, FCX = 355720826, 7089
ALB, CCJ = 4347, 1447060
#: A second Xetra fund for a second idea in the same cycle.
EXV1 = 89005163
CURRENCY.update({SPPW: "EUR", FCX: "USD", ALB: "USD", CCJ: "USD", EXV1: "EUR"})
#: Monday 26 October 2026: 09:00 UTC is 10:00 on Xetra; the NYSE opens at 13:30 UTC.
EUROPE = datetime(2026, 10, 26, 9, 0, tzinfo=UTC)
NEW_YORK = datetime(2026, 10, 26, 14, 30, tzinfo=UTC)
TOKYO = datetime(2026, 10, 26, 1, 0, tzinfo=UTC)
MONDAY = EUROPE.date()
HORIZON = "2027-04-30"
#: Units a day that make an instrument near 45 trade as a large company's share does.
LIQUID = 10_000_000


def sized(settings: ObliskConfig, cap_base: int = 100000, **thesis: Any) -> ObliskConfig:
    """A book of 100,000 (the thesis book works on 10,000, 1,250 a normal idea)."""
    capital = settings.capital.model_copy(update={"cap_base": D(cap_base)})
    # The share these tests were sized at, below the owner's 1 (D195).
    book = settings.thesis.model_copy(update={"capital_share": D("0.10"), **thesis})
    return settings.model_copy(update={"capital": capital, "thesis": book})


async def seed_bars(
    s: ServiceRig,
    conid: int,
    close: float,
    volume: float | None = 100000,
    *,
    listed: tuple[str, str, str] | None = None,
) -> None:
    declared = s.path.settings.universe.pinned(conid)
    if listed is None:
        listed = (
            (f"C{conid}", "TSEJ", "JPY")
            if declared is None
            else (declared.symbol, declared.listing_exchange, declared.currency)
        )
    await s.rig.store(
        repos.upsert_instrument,
        Instrument(
            conid=conid,
            symbol=listed[0],
            listing_exchange=listed[1],
            currency=listed[2],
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
            created_at=EUROPE - timedelta(days=90),
            superseded_at=None,
        ),
    )
    days = [MONDAY - timedelta(days=n) for n in range(1, 40)]
    bars = [
        Bar(conid=conid, session_date=d, open=None, high=None, low=None, close=close,
            volume=volume, source="t")
        for d in days
        if d.weekday() < 5
    ]  # fmt: skip
    await s.rig.store(repos.upsert_bars, bars)


def quote(s: ServiceRig, conid: int, last: str) -> None:
    price = D(last)
    s.broker.quote(
        conid, bid=str(price - D("0.02")), ask=str(price + D("0.02")), last=last, sigma="15%"
    )


def walked(s: ServiceRig, conid: int, last: str) -> None:
    """The price goes to ``last`` through today's trades: far as it is, no split does that."""
    before = float(s.broker.quotes[conid]["31"])
    prices = sorted((before, float(last)))
    s.broker.day_bar(conid, s.clock.now().date(), low=prices[0], high=prices[1])  # type: ignore[attr-defined]
    quote(s, conid, last)


async def started(make: Any, shipped_settings: ObliskConfig, **kw: Any) -> ServiceRig:
    paper, usd = kw.pop("paper", False), kw.pop("usd", 3.6)
    s: ServiceRig = await make(settings=sized(shipped_settings, **kw), paper=paper)
    s.clock.wall.now = EUROPE
    await s.rig.reconciled()
    s.broker.cash = {"EUR": (D(200000), None), "USD": (D(20000), D("0.86"))}
    s.broker.nav = D(250000)
    quote(s, SPPW, "45")
    quote(s, FCX, "45")
    await seed_bars(s, SPPW, 45.0)
    await seed_bars(s, FCX, 45.0)
    if usd is not None:  # the dollar's policy rate, in per cent: what its outlook reads
        await s.rig.store(lambda store: seed_policy_rates(store, MONDAY, usd=usd))
    return s


def book(s: ServiceRig, **kw: Any) -> ThesisRebalancer:
    settings = s.path.settings
    parts = build_capital(settings, s.path, now=s.clock.now)
    built = build_thesis_book(settings, s.path, parts, now=s.clock.now)
    for name, value in kw.items():
        setattr(built, f"_{name}", value)
    return built


async def idea(s: ServiceRig, **changes: Any) -> Thesis:
    intake = ThesisIntake(s.path.settings, worker=s.rig.worker, now=s.clock.now)
    fields = {"symbol": "SPPW", "target": D(60), "invalidation": D(40)}
    stored = await intake.submit(draft(**{**fields, **changes}), actor="test")
    assert not isinstance(stored, list), stored
    return stored


async def state(s: ServiceRig, thesis_id: int = 1) -> Thesis:
    found = await s.rig.store(thesis_repo.get_thesis, thesis_id)
    assert found is not None
    return found


async def log(s: ServiceRig, thesis_id: int = 1) -> list[str]:
    return [
        f"{e.kind.value}: {e.detail}" for e in await s.rig.store(thesis_repo.log_entries, thesis_id)
    ]


async def thesis_intents(s: ServiceRig) -> list[Any]:
    every = await s.rig.store(repo.intents_in_states, list(IntentState))
    return [i.intent for i in every if i.intent.thesis_id is not None]


async def work(s: ServiceRig, minutes: int = 30) -> None:
    """Heartbeats for ``minutes``: reprices reach the touch and simulated orders fill."""
    for _ in range(minutes // 5):
        s.clock.wall.now += timedelta(minutes=5, seconds=1)
        await s.service.jobs.heartbeat()


async def cycle(s: ServiceRig) -> ThesisPlan:
    result = await s.service.jobs.cycle("test", MONDAY)
    assert result.theses is not None
    return result.theses


def only(plan: ThesisPlan) -> Any:
    (decision,) = plan.decisions
    return decision


def codes(plan: ThesisPlan) -> list[str]:
    return [finding.code.value for finding in only(plan).findings]


# ── acceptance ──


async def test_no_idea_a_cycle_places_nothing_for_the_book(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings)
    plan = await cycle(s)
    assert (plan.decisions, plan.trades, plan.blocked) == ([], [], None)
    assert "no open thesis: the book holds nothing" in plan.render()
    await work(s)
    assert await thesis_intents(s) == []
    every = await s.rig.store(repo.intents_in_states, list(IntentState))
    assert {i.intent.sleeve for i in every} == {Sleeve.CORE}  # the reserve alone traded


async def test_an_owner_idea_goes_from_idea_add_to_a_shadow_fill_an_exit_and_its_grade(
    make: Any, shipped_settings: ObliskConfig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    s = await started(make, shipped_settings)
    config = shipped_settings.store
    monkeypatch.setenv("OBLISK_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(idea_cli, "utc_now", s.clock.now)
    monkeypatch.setattr(
        idea_cli,
        "open_store",
        lambda _settings, _dir: open_database(
            s.rig.db_path, busy_timeout_ms=config.busy_timeout_ms, synchronous=config.synchronous
        ),
    )

    def command(*argv: str) -> tuple[int, str]:
        out = io.StringIO()
        status = run(["idea", *argv], env_file=None, stdout=out, stderr=out)
        return status, out.getvalue()

    status, said = await asyncio.to_thread(
        command, "add", "SPPW", "--expect", "world equities re-rate", "--target", "60",
        "--invalidation", "40", "--horizon", HORIZON, "--conviction", "high",
    )  # fmt: skip
    assert status == EXIT_OK, said
    assert "stored: T1 SPPW candidate (owner, high, bullish)" in said

    # Cycle one: the gate passes it, it takes a slot at 1.5 times the base size and is entered.
    plan = await cycle(s)
    entered = only(plan)
    assert plan.capital == D(10000), plan.render()
    assert entered.action == "enter", plan.render()
    assert (entered.action, entered.size_base, entered.quantity) == ("enter", D(1875), D(41))
    held = await state(s)
    assert (held.state, held.mode, held.size_base) == (
        ThesisState.APPROVED,
        ExecutionMode.SHADOW,
        D(1875),
    )
    (entry,) = await thesis_intents(s)
    assert (entry.thesis_id, entry.sleeve, entry.role) == ("T1", Sleeve.SATELLITE, IntentRole.ENTRY)
    assert entry.protective is not None
    assert entry.protective.stop == D(40)  # its stop rests at the invalidation
    assert entry.price_cap is not None
    # The most it may pay: 46.67, where its gain is twice its loss, and 0.5 % for the spread.
    assert entry.price_cap.quantize(D("0.01")) == D("46.90")
    status, said = await asyncio.to_thread(command, "withdraw", "T1")
    assert (status, "entry order is working" in said) == (EXIT_INVALID, True)
    await work(s)
    assert s.broker.placements == []  # shadow: nothing reached the broker
    status, said = await asyncio.to_thread(command, "withdraw", "T1")
    assert (status, "entry has filled" in said) == (EXIT_INVALID, True)
    # What real money would have done is written once, with the approval.
    (check,) = await s.rig.store(live_checks, ExecutionMode.SHADOW, as_of=MONDAY)
    assert (check.thesis_id, check.size_base, check.code) == (1, D(1875), None)
    assert (
        "41 for 1875.00, a round trip at 0.61% of it (its spread is 0.09%: real-time quote)"
        in check.reason
    )
    assert f"    with real money: {check.reason}" in plan.render()

    # Cycle two: the fill makes it active; inside its levels it is held.
    plan = await cycle(s)
    assert (only(plan).action, only(plan).held) == ("hold", D(41))
    assert (await state(s)).state is ThesisState.ACTIVE
    assert "T1 SPPW (owner, high, approved) held 41: hold (at 45" in plan.render()

    # The price falls through the invalidation: the thesis's own exit, then its close and grade.
    quote(s, SPPW, "39.5")
    plan = await cycle(s)
    assert (only(plan).action, only(plan).reason, only(plan).quantity) == (
        "exit",
        "invalidation",
        D(41),
    )
    await work(s)
    plan = await cycle(s)
    assert (only(plan).action, only(plan).reason) == ("close", "invalidation")
    closed = await state(s)
    assert (closed.state, closed.exit_reason) == (ThesisState.CLOSED, "invalidation")
    (graded,) = await s.rig.store(thesis_repo.grades, as_of=MONDAY)
    assert (graded.reached, graded.exit_reason, graded.quantity) == (False, "invalidation", D(41))
    assert graded.payoff < 0 < graded.stated_payoff
    assert (await cycle(s)).decisions == []  # the slot is free and holds nothing

    await s.service.jobs.digest(MONDAY)
    digest = s.notifier.digest()
    assert "Thesis book:" in digest
    assert "T1 SPPW closed today: closed by invalidation: payoff -" in digest
    assert "record, book: 1 closed, 0 reached their target, mean payoff -" in digest
    assert "record, source owner: 1 closed" in digest
    assert "record, conviction high: 1 closed" in digest
    status, said = await asyncio.to_thread(command, "show", "T1")
    assert "grade: did not reach its target; payoff -" in said
    assert "closed by invalidation" in said
    assert [line.split(":")[0] for line in await log(s)] == [
        "intake",
        "state",
        "order",
        "state",
        "order",
        "state",
    ]


# ── the gate's failure branches, in shadow ──

XEON = 46041702
CURRENCY[XEON] = "EUR"


async def surveyed(s: ServiceRig, **kw: Any) -> ThesisPlan:
    await s.rig.heartbeat_reconciled()
    return await book(s, **kw).survey(ExecutionMode.SHADOW)


async def test_an_ineligible_instrument_is_refused(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings)
    await idea(s)
    strict = book(s, eligibility=AllowlistEligibility([]))
    plan = await strict.survey(ExecutionMode.SHADOW)
    assert (only(plan).action, codes(plan)) == ("refuse", ["ineligible"])
    assert await strict.apply(plan) == []
    assert (await state(s)).state is ThesisState.REFUSED
    assert (await log(s))[-1] == f"state: ineligible: conid {SPPW} is not in the allowlist"
    assert (await surveyed(s)).decisions == []


async def test_an_illiquid_instrument_is_refused_and_an_unmeasured_one_waits(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings)
    quote(s, XEON, "45")
    await seed_bars(s, XEON, 45.0, volume=None)  # bars without a volume measure nothing
    await idea(s, symbol="XEON")
    plan = await surveyed(s)
    assert (only(plan).action, codes(plan)) == ("wait", ["liquidity_unmeasured"])
    await seed_bars(s, XEON, 45.0, volume=10)  # 450 a day: 1,250 is far above 1 % of it
    plan = await surveyed(s)
    assert (only(plan).action, codes(plan)) == ("refuse", ["illiquid"])


async def test_an_idea_under_the_smallest_trade_is_not_bought(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    trading = shipped_settings.trading
    smallest = trading.min_trade.model_copy(update={"absolute_base": D(1300)})
    settings = shipped_settings.model_copy(
        update={"trading": trading.model_copy(update={"min_trade": smallest})}
    )
    s = await started(make, settings)
    await idea(s)  # a normal one, of 1,250
    plan = await surveyed(s)
    assert (only(plan).action, codes(plan)) == ("wait", ["too_small"]), plan.render()


@pytest.mark.parametrize("sigma", ["15%", "60%"])
async def test_an_entry_s_stop_gives_way_by_how_much_the_share_moves(
    make: Any, shipped_settings: ObliskConfig, sigma: str
) -> None:
    s = await started(make, shipped_settings)
    s.broker.quote(SPPW, bid="44.98", ask="45.02", last="45", sigma=sigma)
    await idea(s)
    thesis_book = book(s)
    (entry,) = await thesis_book.apply(await thesis_book.survey(ExecutionMode.SHADOW))
    limits = s.path.settings.execution.protective.limit_offset
    daily = D(sigma.removesuffix("%")) / 100 / D(252).sqrt()
    expected = min(max(limits.floor_fraction, limits.sigma_multiple * daily), limits.max_fraction)
    assert entry.protective is not None
    assert entry.protective.limit_offset_fraction == pytest.approx(expected)


async def test_a_full_book_withholds_the_next_idea_in_order_of_arrival(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings, max_positions=1)
    quote(s, XEON, "45")
    await seed_bars(s, XEON, 45.0)
    await idea(s)
    await idea(s, symbol="XEON")
    thesis_book = book(s)
    plan = await thesis_book.survey(ExecutionMode.SHADOW)
    first, second = plan.decisions
    # One slot: with one position the base size is the whole book, held to the position cap.
    assert (first.action, first.size_base) == ("enter", D(2500))
    assert (second.action, [f.code.value for f in second.findings]) == ("wait", ["book_full"])
    (made,) = await thesis_book.apply(plan)
    assert made.thesis_id == "T1"
    assert (await log(s, 2))[-1].startswith("withheld: book_full: the book holds its 1 positions")
    await thesis_book.apply(await thesis_book.survey(ExecutionMode.SHADOW))
    assert len(await log(s, 2)) == 2  # the same reason is not logged again every cycle


async def five_ideas(s: ServiceRig, **convictions: Conviction) -> None:
    """An idea on each of five instruments at 45, three of Xetra and two of New York."""
    s.clock.wall.now = NEW_YORK
    for conid, symbol in (
        (XEON, "XEON"),
        (EXV1, "EXV1"),
        (SPPW, "SPPW"),
        (FCX, "FCX"),
        (ALB, "ALB"),
    ):
        quote(s, conid, "45")
        await seed_bars(s, conid, 45.0)
        await idea(s, symbol=symbol, conviction=convictions.get(symbol, Conviction.MAX))
    await s.rig.heartbeat_reconciled()


async def test_the_ideas_together_never_hold_more_than_the_book_s_capital(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    """Five of 2,500 were 12,500 of a book of 10,000 (DECISIONS D243)."""
    s = await started(make, shipped_settings)
    await five_ideas(s)
    plan = await cycle(s)
    assert plan.capital == D(10000)
    assert [d.action for d in plan.decisions] == ["enter"] * 4 + ["wait"], plan.render()
    assert plan.decisions[-1].findings[0].code.value == "book_capital"
    assert "is above the 0.00 the book's ideas leave of its capital" in plan.decisions[-1].reason
    # Nor while their orders work, nor once they are held: what was approved and what is held
    # are counted, and neither twice.
    again = await cycle(s)
    assert again.decisions[-1].findings[0].code.value == "book_capital", again.render()
    await work(s, 60)
    held = await book(s).survey(ExecutionMode.SHADOW)
    # Nothing prices a fill of FCX in the simulation, so its order goes on working.
    assert [d.action for d in held.decisions] == ["hold"] * 3 + ["wait"] * 2, held.render()
    assert held.decisions[-1].findings[0].code.value == "book_capital"
    assert held.holds == 3 * 55 * D(45)
    assert held.claims.waiting[4] == D(2500)


async def test_the_last_idea_is_bought_at_what_the_capital_has_left(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    """Half its size or more is left for it; a smaller rest is left for a later idea."""
    s = await started(make, shipped_settings)
    await five_ideas(s, FCX=Conviction.HIGH, ALB=Conviction.NORMAL)
    plan = await book(s).survey(ExecutionMode.SHADOW)
    sizes = [(d.action, d.size_base) for d in plan.decisions]
    assert sizes == [("enter", D(2500))] * 3 + [("enter", D(1875)), ("enter", D(625))]
    assert sum(size for _, size in sizes if size is not None) == plan.capital


async def approved_at(s: ServiceRig, thesis: Thesis, size: str, mode: ExecutionMode) -> None:
    """``thesis`` approved in ``mode`` at ``size`` in an earlier cycle, its order never made."""
    await s.rig.store(
        lambda store: thesis_repo.approve(
            store,
            thesis.thesis_id,
            mode=mode,
            size_base=D(size),
            at=s.clock.now(),
            actor="test",
            detail="approved",
        )
    )


async def held_idea(
    s: ServiceRig, stored: Thesis, mode: ExecutionMode, *, seen: bool = True
) -> None:
    """``stored``, an idea on SPPW, approved, bought in ``mode`` and held: ten units at 45.
    ``seen``: a cycle has read its fill since."""

    def held(store: Store) -> None:
        at = s.clock.now() - timedelta(minutes=30)
        thesis_repo.approve(
            store,
            stored.thesis_id,
            mode=mode,
            size_base=D(1250),
            at=at,
            actor="test",
            detail="approved",
        )
        ideas_rig.filled(
            store,
            thesis_id=stored.thesis_id,
            mode=mode,
            side=OrderSide.BUY,
            at=at,
            price="45",
            conid=SPPW,
        )
        if seen:
            thesis_repo.move(
                store, stored.thesis_id, ThesisState.ACTIVE, at=at, actor="test", detail="bought"
            )
        repo.assign_holding(
            store,
            HoldingAssignment(
                conid=SPPW,
                owner=Sleeve.SATELLITE,
                assigned_by="test",
                assigned_at=at,
                reason="entry",
            ),
        )

    await s.rig.store(held)
    s.broker.positions[SPPW] = (D(10), "EUR")
    s.broker.marks[SPPW] = D(45)


async def test_an_approved_idea_is_not_bought_once_the_book_has_no_capital(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    """Approved at 1,250 and not bought when the ideas' share went to nothing (D243)."""
    s = await started(make, shipped_settings, capital_share=D(0))
    await approved_at(s, await idea(s), "1250", ExecutionMode.SHADOW)
    plan = await cycle(s)
    assert (only(plan).action, codes(plan)) == ("wait", ["no_capital"]), plan.render()
    assert await thesis_intents(s) == []


async def test_an_approved_idea_is_bought_at_the_size_of_today_s_book(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings, cap_base=60000)  # 6,000 for ideas, 750 a normal one
    await approved_at(s, await idea(s), "1250", ExecutionMode.SHADOW)
    plan = await cycle(s)
    assert (only(plan).action, only(plan).size_base) == ("enter", D(750)), plan.render()
    assert only(plan).quantity == D(16)
    (order,) = [i for i in await thesis_intents(s) if i.side is OrderSide.BUY]
    assert order.terms.quantity == D(16)


async def test_two_approved_ideas_that_do_not_fit_together_do_not_keep_each_other_out(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    """The first approved is served first, and the other takes what is left or waits."""
    whole = shipped_settings.thesis.caps.model_copy(update={"position": D(1)})
    s = await started(make, shipped_settings, cap_base=25000, max_positions=1, caps=whole)
    quote(s, XEON, "45")
    await seed_bars(s, XEON, 45.0)
    first, second = await idea(s), await idea(s, symbol="XEON")
    await approved_at(s, first, "1500", ExecutionMode.SHADOW)
    s.clock.wall.now += timedelta(seconds=1)
    await approved_at(s, second, "1500", ExecutionMode.SHADOW)
    await s.rig.heartbeat_reconciled()
    plan = await book(s).survey(ExecutionMode.SHADOW)
    assert [(d.thesis.thesis_id, d.action, d.size_base) for d in plan.decisions] == [
        (1, "enter", D(1500)),
        (2, "enter", D(1000)),
    ], plan.render()


async def test_an_idea_of_the_simulation_takes_no_place_of_the_paper_book(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings, max_positions=1)
    quote(s, XEON, "45")
    await seed_bars(s, XEON, 45.0)
    await approved_at(s, await idea(s), "2500", ExecutionMode.SHADOW)
    await idea(s, symbol="XEON")
    plan = await book(s).survey(ExecutionMode.PAPER)
    assert [(d.thesis.instrument.symbol, d.action) for d in plan.decisions] == [
        ("SPPW", "hold"),
        ("XEON", "enter"),
    ], plan.render()
    assert plan.holds == 0
    assert list(plan.claims.waiting) == [2]  # the simulation's claims none of this book's money


@pytest.mark.parametrize(
    ("bought_in", "now_in"),
    [
        (ExecutionMode.LIVE_SMALL, ExecutionMode.LIVE),
        (ExecutionMode.LIVE, ExecutionMode.LIVE_SMALL),
    ],
)
async def test_what_one_level_of_real_money_bought_the_other_goes_on_managing(
    make: Any, shipped_settings: ObliskConfig, bought_in: ExecutionMode, now_in: ExecutionMode
) -> None:
    """Both are the live account: an idea wrong after the change is left, not held for ever."""
    s = await small_account(make, shipped_settings, cap_base=100000)
    stored = await idea(s)
    await held_idea(s, stored, bought_in)
    inside = only(await book(s).survey(now_in))
    assert (inside.action, inside.held) == ("hold", D(10))
    assert "inside its levels" in inside.reason
    walked(s, SPPW, "39")
    left = only(await book(s).survey(now_in))
    assert (left.action, left.reason, left.quantity) == ("exit", "invalidation", D(10))
    other = only(await book(s).survey(ExecutionMode.PAPER))
    assert "not this mode's" in other.reason


async def two_ideas_one_slot(
    s: ServiceRig, *, passed: bool, probability: float = 0.7
) -> ThesisPlan:
    """SPPW then XEON for one slot; XEON states ``probability``, the owner's segment is graded."""
    quote(s, XEON, "45")
    await seed_bars(s, XEON, 45.0)
    await idea(s)
    await idea(s, symbol="XEON", probability=probability)
    graded = SegmentState("owner", MONDAY - timedelta(days=1), passed, 0.5, 0.5, "graded")
    await s.rig.store(ledger_repo.record_segment, graded, at=EUROPE - timedelta(days=1))
    return await book(s).survey(ExecutionMode.SHADOW)


async def test_a_trusted_segment_s_better_idea_is_offered_the_free_slot_first(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings, max_positions=1)
    plan = await two_ideas_one_slot(s, passed=True)
    # XEON: believed 0.6 of a 15 gain against a 5 loss, at 45. It comes first; SPPW waits.
    assert [(d.thesis.thesis_id, d.action) for d in plan.decisions] == [(2, "enter"), (1, "wait")]
    thesis_book = book(s)
    await thesis_book.apply(plan)
    written = await s.rig.store(ledger_repo.calls, as_of=MONDAY)
    assert [(c.thesis_id, c.segment, c.probability) for c in written] == [
        (2, "owner", 0.7),
        (1, "owner", None),
    ]  # in the order they were judged, both: a full book is not a check the idea failed
    assert all(call.rises for call in written)  # as they say: graded as falls, each would be wrong
    await thesis_book.apply(await thesis_book.survey(ExecutionMode.SHADOW))
    assert len(await s.rig.store(ledger_repo.calls, as_of=MONDAY)) == 2  # written once each


async def test_a_segment_that_did_not_pass_leaves_the_order_of_arrival(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings, max_positions=1)
    plan = await two_ideas_one_slot(s, passed=False)
    assert [(d.thesis.thesis_id, d.action) for d in plan.decisions] == [(1, "enter"), (2, "wait")]


async def test_a_trusted_segment_s_idea_without_an_expected_gain_waits_its_turn(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings, max_positions=1)
    # Believed 0.25 of a 15 gain against 0.75 of a 5 loss: nothing expected, arrival decides.
    plan = await two_ideas_one_slot(s, passed=True, probability=0.0)
    assert [(d.thesis.thesis_id, d.action) for d in plan.decisions] == [(1, "enter"), (2, "wait")]


async def test_trusted_ideas_are_offered_by_what_each_is_expected_to_gain_at_its_own_price(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    """Both expect a gain and the better one came last. FCX is judged at its 45 dollars: at what
    they are worth in euros its target would look nearer twice the price, and it would go first."""
    s = await started(make, shipped_settings, max_positions=1)
    quote(s, XEON, "45")
    await seed_bars(s, XEON, 45.0)
    await idea(s, symbol="FCX", probability=0.4)
    await idea(s, symbol="XEON", probability=0.7)
    # Another source that has not passed takes nothing from the one that has.
    for segment, passed in (("owner", True), ("analyst:other", False)):
        graded = SegmentState(segment, MONDAY - timedelta(days=1), passed, 0.5, 0.5, "graded")
        await s.rig.store(ledger_repo.record_segment, graded, at=EUROPE - timedelta(days=1))
    plan = await book(s).survey(ExecutionMode.SHADOW)
    assert [d.thesis.instrument.symbol for d in plan.decisions] == ["XEON", "FCX"], plan.render()


async def test_an_approved_idea_of_a_trusted_segment_is_judged_once_a_cycle(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    """Offered with the positions and again with the candidates, it would be bought twice."""
    s = await started(make, shipped_settings)
    first = await idea(s, symbol="SPPW", probability=0.7)
    await approved_at(s, first, "1250", ExecutionMode.SHADOW)
    plan = await two_ideas_one_slot(s, passed=True)
    assert [d.thesis.thesis_id for d in plan.decisions] == [1, 3, 2], plan.render()


async def test_a_refused_idea_is_not_written_into_the_ledger(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings)
    await idea(s)
    strict = book(s, eligibility=AllowlistEligibility([]))
    await strict.apply(await strict.survey(ExecutionMode.SHADOW))
    assert await s.rig.store(ledger_repo.calls, as_of=MONDAY) == []


async def test_a_conid_another_book_or_thesis_holds_is_refused(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings)
    await cycle(s)
    await work(s)  # the reserve's shadow fills: it holds EMIM now
    await seed_bars(s, EMIM, 46.42)
    await idea(s, symbol="EMIM")
    await idea(s)
    await idea(s)
    await idea(s, symbol="XEON")
    quote(s, XEON, "45")
    await seed_bars(s, XEON, 45.0)
    await s.rig.assign(XEON, Sleeve.CORE)
    plan = await surveyed(s)
    core, first, twin, assigned = plan.decisions
    assert (core.action, core.reason) == ("refuse", "held_elsewhere: the core book holds EMIM")
    assert first.action == "enter"
    assert (twin.action, twin.reason) == (
        "refuse",
        "held_elsewhere: another thesis already holds a slot on SPPW",
    )
    assert (first.ledger, twin.ledger) == (True, False)
    assert assigned.reason == (
        "held_elsewhere: XEON is assigned to core, not to the thesis book's sleeve"
    )


async def test_a_stale_quote_at_entry_withholds_the_idea_and_no_order_is_made(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings)
    await idea(s)
    del s.broker.quotes[SPPW]
    plan = await surveyed(s)
    assert (only(plan).action, codes(plan)) == ("wait", ["no_quote"])
    # The quote is lost between the plan and the order: approved, nothing made, tried again.
    quote(s, SPPW, "45")
    thesis_book = book(s)
    plan = await thesis_book.survey(ExecutionMode.SHADOW)
    assert only(plan).action == "enter"
    del s.broker.quotes[SPPW]
    assert await thesis_book.apply(plan) == []
    assert (await state(s)).state is ThesisState.APPROVED
    assert (await log(s))[-1] == "withheld: not_priced: entry not made: it has no quote"
    assert await thesis_intents(s) == []
    quote(s, SPPW, "45")
    plan = await thesis_book.survey(ExecutionMode.SHADOW)
    assert (only(plan).action, only(plan).size_base) == ("enter", D(1250))
    (made,) = await thesis_book.apply(plan)
    assert made.terms.quantity == D(27)
    # Its entry order works: nothing more is decided on it.
    plan = await thesis_book.survey(ExecutionMode.SHADOW)
    assert (only(plan).action, codes(plan)) == ("wait", ["working"])


async def test_entries_wait_for_a_recent_reconciliation_and_a_dry_run_still_plans(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    """docs/AUDIT.md, 1: an aged green run blocks new entries as a drift does."""
    s = await started(make, shipped_settings)
    await idea(s)
    thesis_book = book(s)
    assert (await thesis_book.survey(ExecutionMode.SHADOW)).entries_blocked is None
    s.clock.wall.now += timedelta(seconds=s.path.settings.execution.reconcile.max_age_seconds + 1)
    aged = await thesis_book.survey(ExecutionMode.SHADOW)
    assert "old, beyond 900 s: new risk waits for a fresh one" in str(aged.entries_blocked)
    assert [f.code.value for f in aged.decisions[0].findings] == ["entries_blocked"]
    rehearsal = await thesis_book.survey(ExecutionMode.SHADOW, rehearsal=True)
    assert rehearsal.entries_blocked is None


# ── what an instrument's currency is expected to lose (D239) ──


async def dollars(s: ServiceRig, **levels: Any) -> ThesisPlan:
    """A survey of one idea in dollars while New York trades."""
    s.clock.wall.now = NEW_YORK
    await idea(s, symbol="FCX", **levels)
    return await surveyed(s)


async def test_an_idea_waits_when_its_currency_eats_its_gain(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    """A dollar with interest at 40 % against the euro's 2.5 % keeps 85 % until the horizon: 15 to
    gain and 5 to lose at 45 become 6 and 11."""
    s = await started(make, shipped_settings, usd=40.0)
    plan = await dollars(s)
    assert (only(plan).action, codes(plan)) == ("wait", ["currency_loss"])
    assert "its 3.00 becomes a gain of 0.57 times the loss in EUR" in only(plan).reason
    assert "USD is expected to lose 26.8% a year against EUR" in only(plan).reason
    assert not only(plan).ledger  # its own checks did not pass: nothing to grade
    assert await book(s).apply(plan) == []
    assert (await log(s))[-1].startswith("withheld: currency_loss: at 45")
    assert (await state(s)).state is ThesisState.CANDIDATE
    # The day the rates close, the same idea is entered.
    await s.rig.store(lambda store: seed_policy_rates(store, MONDAY, usd=3.6))
    assert only(await surveyed(s)).action == "enter"


async def test_a_target_far_enough_pays_the_currency_and_its_order_is_capped_lower(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings, usd=40.0)
    plan = await dollars(s, target=D(90))
    assert only(plan).action == "enter", plan.render()
    assert only(plan).ledger
    (entry,) = await book(s).apply(plan)
    # 0.853 x (90 + 2 x 40) / 3 and 0.5 % for the spread; 56.95 were the dollar to keep its value.
    assert entry.price_cap is not None
    assert entry.price_cap.quantize(D("0.01")) == D("48.58")


async def test_an_idea_waits_while_nothing_says_what_its_currency_may_lose(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings, usd=None)
    plan = await dollars(s)
    assert (only(plan).action, codes(plan)) == ("wait", ["currency_unknown"])
    assert "nothing says what USD may lose against EUR" in only(plan).reason
    assert not only(plan).ledger
    assert await book(s).apply(plan) == []
    await idea(s)  # an idea in the base currency asks for nothing
    s.clock.wall.now = EUROPE
    in_euros = next(d for d in (await surveyed(s)).decisions if d.thesis.thesis_id == 2)
    assert in_euros.action == "enter"


# ── the premium of a line in New York over its share at home (D244) ──


def in_seoul(settings: ObliskConfig, *symbols: str) -> ObliskConfig:
    """``symbols`` (FCX alone) as lines in New York of a share in Seoul, ten units to the share."""
    sources = settings.sources
    held = sources.stocks.receipts
    line = ReceiptConfig(home="000660.KS", shares=D("0.1"))
    korea = held.countries["KR"].model_copy(
        update={"lines": dict.fromkeys(symbols or ("FCX",), line)}
    )
    stocks = sources.stocks.model_copy(
        update={"receipts": held.model_copy(update={"countries": {"KR": korea}})}
    )
    return settings.model_copy(update={"sources": sources.model_copy(update={"stocks": stocks})})


async def at_home(s: ServiceRig, won: float) -> None:
    """FCX at 45 dollars and its share in Seoul at ``won``, a thousand won to the dollar."""
    days = [MONDAY - timedelta(days=n) for n in range(1, 15)]
    known = s.clock.now()
    bars = [
        StockBar(
            symbol=symbol, session=day, close=close, volume=LIQUID, change=None, known_at=known
        )
        for symbol, close in (("FCX", 45.0), ("000660.KS", won))
        for day in days
        if day.weekday() < 5
    ]  # fmt: skip
    friday = MONDAY - timedelta(days=3)
    rates = [reading("EURUSD", 1.25, on=friday), reading("EURKRW", 1250.0, on=friday)]
    await s.rig.store(stocks_repo.save_bars, bars)
    await s.rig.store(repos.upsert_macro, rates)


async def test_an_idea_waits_when_the_premium_expected_to_go_eats_its_gain(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    """45 dollars for what costs 32.14 in Seoul is 40 % more; half of it gone keeps 0.857."""
    s = await started(make, in_seoul(shipped_settings))
    await at_home(s, 321430.0)
    plan = await dollars(s)
    assert (only(plan).action, codes(plan)) == ("wait", ["premium_loss"])
    assert "FCX costs 40.0% more than 000660.KS at home" in only(plan).reason
    assert not only(plan).ledger  # its own checks did not pass: nothing to grade
    assert await book(s).apply(plan) == []
    assert (await state(s)).state is ThesisState.CANDIDATE


async def test_a_target_far_enough_pays_the_premium_and_its_order_is_capped_lower(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, in_seoul(shipped_settings))
    await at_home(s, 321430.0)
    plan = await dollars(s, target=D(90))
    assert only(plan).action == "enter", plan.render()
    (entry,) = await book(s).apply(plan)
    assert entry.price_cap is not None
    # 0.857 x (90 + 2 x 40) / 3 and 0.5 % for the spread; 56.95 were the premium to last.
    assert entry.price_cap.quantize(D("0.01")) == D("48.81")


async def test_another_exchange_s_share_of_the_same_ticker_has_no_premium(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    """SPPW trades on Xetra: a line of that name in New York is another company."""
    settings = in_seoul(shipped_settings, "SPPW")
    s = await started(make, settings)
    await idea(s)
    assert only(await surveyed(s)).action == "enter"


async def test_one_company_takes_one_slot_whichever_of_its_lines_an_idea_names(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, in_seoul(shipped_settings, "FCX", "ALB"))
    await at_home(s, 450000.0)
    await idea(s, symbol="ALB")
    s.clock.wall.now = NEW_YORK
    await idea(s, symbol="FCX")
    other, first = (await surveyed(s)).decisions
    assert other.action == "wait"  # nothing is measured of ALB here
    assert first.action == "enter"
    quote(s, ALB, "45")
    await seed_bars(s, ALB, 45.0)
    await book(s).apply(await surveyed(s))
    other = next(d for d in (await surveyed(s)).decisions if d.thesis.thesis_id == 1)
    assert (other.action, other.reason) == (
        "refuse",
        "held_elsewhere: another thesis already holds a slot on ALB's other line "
        "(000660.KS at home)",
    )


async def test_an_idea_waits_while_its_premium_cannot_be_read(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, in_seoul(shipped_settings))
    plan = await dollars(s)
    assert (only(plan).action, codes(plan)) == ("wait", ["premium_unknown"])
    assert "has no 5 recent closes" in only(plan).reason
    await at_home(s, 450000.0)  # the same price in both
    assert only(await surveyed(s)).action == "enter"


async def test_entries_wait_for_the_kill_switch_a_freeze_the_venue_and_cash(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings)
    await idea(s)
    await idea(s, symbol="FCX")
    await s.path.kill.turn_on(actor="test", reason="drill")
    plan = await surveyed(s)
    europe, new_york = plan.decisions
    assert plan.entries_blocked == "the kill switch is on"
    assert [f.code.value for f in europe.findings] == ["entries_blocked"]
    assert [f.code.value for f in new_york.findings] == ["entries_blocked", "venue_not_tradable"]
    assert "no entry now: the kill switch is on" in plan.render()
    await s.path.kill.turn_off(actor="test", reason="over")
    await s.rig.store(
        repo.record_reconciliation,
        ReconcileRun(
            at=s.clock.now(),
            status=ReconcileStatus.DRIFT,
            findings=(ReconcileFinding(kind="position", detail="x", freezes=True),),
        ),
    )
    plan = await surveyed(s)
    assert str(plan.entries_blocked).endswith(") is drift: new risk waits for a green one")
    # A frozen book enters nothing either (the breakers, decision/breakers.py).
    for days in (2, 1):
        day = MONDAY - timedelta(days=days)
        await s.rig.store(
            breaker_repo.record_reading,
            ManagedReading(
                book="shadow",
                as_of=day,
                managed=D(130000),
                reference_conid=None,
                reference_unit=None,
                is_close=True,
                recorded_at=EUROPE - timedelta(days=days),
            ),
        )
    plan = await surveyed(s)
    assert "the rolling-month breaker is tripped" in str(plan.entries_blocked)
    s.broker.cash = {"EUR": (D(1000), None)}
    assert "no_cash" in [f.code.value for f in (await surveyed(s)).decisions[0].findings]


async def closed_at(s: ServiceRig, managed: int, *days: int) -> None:
    for back in days:
        await s.rig.store(
            breaker_repo.record_reading,
            ManagedReading(
                book="shadow",
                as_of=MONDAY - timedelta(days=back),
                managed=D(managed),
                reference_conid=None,
                reference_unit=None,
                is_close=True,
                recorded_at=EUROPE - timedelta(days=back),
            ),
        )


async def lost(s: ServiceRig, amount: int) -> None:
    """An idea bought four days ago and sold yesterday for ``amount`` less, of ideas that hold
    10,000, while the book's closes stood still."""
    shadow, early = ExecutionMode.SHADOW, EUROPE - timedelta(days=4)
    await s.rig.store(ideas_rig.capital, shadow, early.date(), "10000", early)
    wrong = await s.rig.store(ideas_rig.bought, mode=shadow, at=early, price="50", quantity="100")
    await s.rig.store(ideas_rig.closes_of, {early.date(): 50.0})
    after, price = EUROPE - timedelta(days=1), str(50 - D(amount) / 100)
    await s.rig.store(ideas_rig.sold, wrong, at=after, price=price, quantity="100")
    await closed_at(s, 100000, 3, 2, 1)


async def test_the_loss_brake_halves_a_new_entry(make: Any, shipped_settings: ObliskConfig) -> None:
    s = await started(make, shipped_settings)
    await idea(s)
    assert only(await surveyed(s)).size_base == D(1250)
    await lost(s, 1070)
    plan = await surveyed(s)
    assert plan.entries_blocked is None
    assert only(plan).action == "enter"
    # Half of an eighth of a tenth of what the loss left of the book.
    assert only(plan).size_base == (100000 - D(1070)) / 160
    assert "smaller entries now: the ideas fell 10.7%" in plan.render()


async def test_the_loss_brake_stops_new_entries(make: Any, shipped_settings: ObliskConfig) -> None:
    s = await started(make, shipped_settings)
    await idea(s)
    await lost(s, 2060)
    plan = await surveyed(s)
    assert "the loss brake is on (the ideas fell 20.6%" in str(plan.entries_blocked)
    assert (only(plan).action, codes(plan)) == ("wait", ["entries_blocked"])
    assert plan.entries_reduced is None


async def test_a_fall_of_the_market_alone_neither_halves_nor_stops_an_entry(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings)
    await idea(s)
    await lost(s, 0)
    # The book stands at 100,000: 20.6 % below a close of six weeks ago, inside both breakers.
    await closed_at(s, 126000, 40, 39)
    plan = await surveyed(s)
    assert (plan.entries_blocked, plan.entries_reduced) == (None, None)
    assert (only(plan).action, only(plan).size_base) == ("enter", D(1250))


async def test_an_idea_expires_when_its_window_ends_or_its_levels_pass_first(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings)
    await idea(s, enter_by=MONDAY)
    await idea(s, symbol="XEON")
    quote(s, XEON, "61")
    await seed_bars(s, XEON, 45.0)
    thesis_book = book(s)
    plan = await thesis_book.survey(ExecutionMode.SHADOW)
    assert [d.action for d in plan.decisions] == ["enter", "refuse"]
    assert plan.decisions[1].findings[0].code.value == "target_passed"
    del s.broker.quotes[SPPW]
    await thesis_book.apply(plan)  # approved, its entry not priced
    quote(s, SPPW, "39")
    plan = await thesis_book.survey(ExecutionMode.SHADOW)
    assert (only(plan).action, codes(plan)) == ("expire", ["invalidated"])
    await thesis_book.apply(plan)
    assert (await state(s)).state is ThesisState.EXPIRED
    await idea(s, enter_by=MONDAY)
    s.clock.wall.now = EUROPE + timedelta(days=1)
    plan = await thesis_book.survey(ExecutionMode.SHADOW)
    assert (only(plan).action, only(plan).reason) == (
        "expire",
        "its entry window ended without a fill",
    )


async def test_a_fall_the_off_hours_alarm_confirmed_keeps_its_ideas_waiting(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, alarmed(shipped_settings))
    await idea(s)
    assert only(await surveyed(s)).action == "enter"
    at = s.clock.now()
    await confirmed(s.rig.store, FCX, at, "FCX")
    other = await surveyed(s)
    assert only(other).action == "enter"  # another security's fall is not this idea's
    assert "no entry in it now: the market alarm holds buys of FCX" in other.render()
    await confirmed(s.rig.store, SPPW, at, "SPPW")
    plan = await surveyed(s)
    assert (only(plan).action, codes(plan), plan.entries_blocked) == (
        "wait",
        ["entries_blocked"],
        None,
    )
    await confirmed(s.rig.store, SPY, at, "S&P 500")
    assert "holds new buys" in str((await surveyed(s)).entries_blocked)


async def test_a_book_without_capital_or_an_unreadable_account_enters_nothing(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings, capital_share=D(0))
    await idea(s)
    plan = await surveyed(s)
    assert (plan.capital, codes(plan)) == (D(0), ["no_capital"])
    s.broker.nav = None
    blocked = await surveyed(s)
    assert blocked.blocked is not None
    assert "net liquidation value cannot be read" in blocked.blocked
    assert "nothing is decided" in blocked.render()
    s.broker.unavailable.add("ledger")
    assert (await surveyed(s)).blocked.startswith("the account cannot be read")  # type: ignore[union-attr]
    result = await s.service.jobs.cycle("test", MONDAY)
    assert result.theses is not None
    assert result.theses.blocked is not None


async def test_a_universe_instrument_nobody_describes_waits(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings)
    await idea(s)
    bare = book(s, directory=UniverseDirectory([]))
    bare._capital = s.service.jobs._capital.capital  # the book is still valued
    plan = await bare.survey(ExecutionMode.SHADOW)
    assert (only(plan).action, codes(plan)) == ("wait", ["not_described"])


# ── a share outside the universe file ──

TOYOTA, TOYOTA_CONID, TOYOTA_ISIN = "jp:toyota_motor", 13976, "JP3633400001"
EURJPY = 14321016
CURRENCY.update({TOYOTA_CONID: "JPY", EURJPY: "JPY"})
TENCENT, TENCENT_CONID = (
    ("700", "SEHK", "HKD", "CN", "communication", "TENCENT HOLDINGS"),
    152791428,
)
EURHKD, EURUSD = 12345770, 12087792
CURRENCY.update({TENCENT_CONID: "HKD", EURHKD: "HKD"})
HONG_KONG = datetime(2026, 10, 26, 2, 0, tzinfo=UTC)
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "ishares"


async def toyota(s: ServiceRig, **changes: Any) -> Thesis:
    parsed = parse_ishares(
        (FIXTURES / "ewj_us.csv").read_bytes(),
        fund="EWJ",
        url="u",
        downloaded_at=s.clock.now() - timedelta(hours=1),
        config=s.path.settings.collectors.candidates,
    )
    await s.rig.store(universe_repo.save_holdings, parsed.file, parsed.lines)
    levels = {"target": D(4000), "invalidation": D(2500)}
    return await idea(s, symbol=None, candidate=TOYOTA, isin=TOYOTA_ISIN, **{**levels, **changes})


async def test_a_stock_candidate_is_resolved_pinned_and_described_then_judged(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings)
    await toyota(s)
    s.broker.contracts[TOYOTA_CONID] = ("7203", "TSEJ", "JPY")
    thesis_book = book(s)
    plan = await thesis_book.survey(ExecutionMode.SHADOW)
    assert (only(plan).action, only(plan).reason) == (
        "resolve",
        "its stock candidate is not pinned yet",
    )
    assert s.path.directory.describe(TOYOTA_CONID) is None
    await thesis_book.apply(plan)
    pinned = (await state(s)).instrument
    assert (pinned.conid, pinned.listing_exchange, pinned.currency) == (TOYOTA_CONID, "TSEJ", "JPY")
    resolution = (await s.rig.store(universe_repo.candidate_resolutions))[TOYOTA]
    assert (resolution.pinned, resolution.pinned_for) == (True, "T1")
    described = s.path.directory.describe(TOYOTA_CONID)
    assert described is not None
    assert (described.asset_class, described.description) == (AssetClass.STOCK, "TOYOTA MOTOR")
    assert (await log(s))[-1] == "resolved: pinned to conid 13976 (7203 on TSEJ, JPY)"
    # The tax book knows the share by the ISIN its thesis carries.
    parts = build_capital(s.path.settings, s.path, now=s.clock.now)
    await parts.tax.engine()
    assert identity_of(TOYOTA_CONID, s.path.directory, parts.tax._facts) is not None
    # Judged like any other from the next cycle: a share is eligible; it waits for what is
    # not measured yet (a quote in yen, its liquidity) and for Tokyo to open.
    quote(s, TOYOTA_CONID, "3000")
    plan = await thesis_book.survey(ExecutionMode.SHADOW)
    assert only(plan).action == "wait"
    assert "ineligible" not in codes(plan)
    assert {"no_quote", "venue_not_tradable"} <= set(codes(plan))
    # A path opened afresh describes it from the store.
    fresh = UniverseDirectory.from_settings(s.path.settings)
    await describe_pinned(fresh, s.rig.worker)
    assert fresh.describe(TOYOTA_CONID) == described


async def test_a_companys_line_in_frankfurt_is_bought_as_the_line_of_its_share_at_home(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    """SK hynix at 1,400 euros in Frankfurt and a million won in Seoul, a thousand to the euro."""
    s = await started(make, shipped_settings)
    now = s.clock.now()
    seoul = ("000660", "KRX", "KRW", "KR", "technology", "SK HYNIX INC")
    await s.rig.store(hold, seoul, at=now - timedelta(hours=1))
    days = [MONDAY - timedelta(days=n) for n in range(1, 15)]
    bars = [
        StockBar(
            symbol=symbol, session=day, close=close, volume=LIQUID, change=None, known_at=now
        )
        for symbol, close in (("HY9H.F", 1400.0), ("000660.KS", 1_000_000.0))
        for day in days
        if day.weekday() < 5
    ]  # fmt: skip
    await s.rig.store(stocks_repo.save_bars, bars)
    friday = MONDAY - timedelta(days=3)
    await s.rig.store(repos.upsert_macro, [reading("EURKRW", 1000.0, on=friday)])
    frankfurt = 517397504
    s.broker.contracts[frankfurt] = ("HY9H", "FWB", "EUR")
    levels = {"target": D(1700), "invalidation": D(1250)}
    await idea(s, symbol=None, listing="HY9H.F", isin="US78392B1070", **levels)
    thesis_book = book(s)
    await thesis_book.apply(await thesis_book.survey(ExecutionMode.SHADOW))
    pinned = (await state(s)).instrument
    assert (pinned.conid, pinned.listing_exchange, pinned.currency) == (frankfurt, "FWB", "EUR")
    quote(s, frankfurt, "1400")
    plan = await thesis_book.survey(ExecutionMode.SHADOW)
    assert plan.home_shares == {frankfurt: "000660.KS"}
    assert plan.premiums[1].share is not None
    assert plan.premiums[1].share < 1
    assert "HY9H.F costs 40.0% more than 000660.KS at home" in plan.premiums[1].words
    # Its book is another than Xetra's, whose hours are never read from it.
    references = schedule_references(s.path.calendars, s.path.directory)
    assert references["XETR"][1] != "FWB"


async def test_a_candidate_that_does_not_resolve_is_refused(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings)
    await toyota(s)
    thesis_book = book(s)
    await thesis_book.apply(await thesis_book.survey(ExecutionMode.SHADOW))
    refused = await state(s)  # the search answers nothing for 7203
    assert refused.state is ThesisState.REFUSED
    assert (await log(s))[-1].startswith("state: unresolved: 7203 on TSEJ")
    assert s.path.directory.describe(TOYOTA_CONID) is None


async def test_a_candidate_that_left_the_holdings_or_ran_out_of_time_ends(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings)
    await toyota(s, enter_by=MONDAY)
    thesis_book = book(s)
    plan = await thesis_book.survey(ExecutionMode.SHADOW)
    monkey = pytest.MonkeyPatch()
    monkey.setattr(thesis_intake, "find_candidate", lambda *_a, **_k: None)
    await thesis_book.apply(plan)
    monkey.undo()
    assert (await log(s))[-1] == "state: unresolved: no stock candidate 'jp:toyota_motor' any more"
    await toyota(s, enter_by=MONDAY)
    s.clock.wall.now = EUROPE + timedelta(days=1)
    plan = await thesis_book.survey(ExecutionMode.SHADOW)
    assert (only(plan).action, only(plan).reason) == (
        "expire",
        "its entry window ended before it resolved",
    )


# ── on paper ──


def stock_orders(s: ServiceRig, conid: int) -> list[dict[str, Any]]:
    return [body for body in s.placed() if body["conid"] == conid]


async def test_a_failed_conversion_places_no_entry(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings, paper=True)
    s.clock.wall.now = NEW_YORK
    s.broker.cash["USD"] = (D(0), D("0.86"))  # the dollars must be bought first
    s.broker.reject_next = "the conversion is refused"
    await idea(s, symbol="FCX")
    plan = await cycle(s)
    fcx = next(d for d in plan.decisions if d.thesis.instrument.symbol == "FCX")
    assert fcx.action == "enter"
    assert stock_orders(s, FCX) == []  # no buy without its funding
    (entry,) = await thesis_intents(s)
    assert entry.state is IntentState.STAGED
    assert (await state(s)).state is ThesisState.APPROVED


def in_yen(s: ServiceRig) -> None:
    """The broker trades euros for yen, near 170."""
    s.broker.pairs[EURJPY] = ("EUR", "JPY")
    s.broker.rules_by_conid[EURJPY] = {
        "orderTypes": ["limit"],
        "incrementRules": [{"lowerEdge": 0.0, "increment": 0.005}],
    }
    s.broker.quote(EURJPY, bid="169.99", ask="170.01", last="170", sigma="8%")


async def test_a_share_in_tokyo_is_bought_by_the_lot_with_yen_converted_for_it(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings, paper=True)
    s.broker.settle_cash = True
    in_yen(s)
    s.broker.contracts[TOYOTA_CONID] = ("7203", "TSEJ", "JPY")
    yen_rate = reading("IRSTCI01JPM156N", 2.5, on=MONDAY)  # the euro's: the yen keeps its value
    await s.rig.store(repos.upsert_macro, [yen_rate])
    s.clock.wall.now = TOKYO
    await s.rig.reconciled()
    await toyota(s, target=D(1200), invalidation=D(800))
    await cycle(s)  # pinned
    quote(s, TOYOTA_CONID, "900")
    await seed_bars(s, TOYOTA_CONID, 900.0, volume=LIQUID)
    plan = await cycle(s)
    assert only(plan).action == "enter", plan.render()
    # 1,250 euros at 170 yen are 236 shares of 900 yen: two lots of a hundred.
    (buy,) = stock_orders(s, TOYOTA_CONID)
    assert (buy["side"], buy["quantity"]) == ("BUY", 200)
    assert only(plan).live.quantity % 100 == 0  # real money too would buy whole lots
    # What they cost at the limit, 180,000 yen less four cents a share, and the buffer of 100
    # euros in yen, for euros at no less than 169.66.
    (conversion,) = s.conversions()
    assert (conversion["conid"], conversion["side"]) == (EURJPY, "SELL")
    assert (conversion["price"], conversion["quantity"]) == (169.66, 1162)
    s.rig.clock.advance(1)
    s.fill_working()
    s.rig.clock.advance(1)
    await s.service.jobs.heartbeat()
    (stop,) = [o for o in s.broker.live() if o.conid == TOYOTA_CONID]
    assert (stop.side, stop.quantity, stop.aux_price) == ("SELL", D(200), D(800))
    found = await s.path.reconciler.run()
    assert found.findings == ()


async def test_a_share_in_hong_kong_waits_for_its_lot_then_is_bought_by_it(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings, paper=True)
    s.broker.settle_cash = True
    s.broker.pairs[EURHKD] = ("EUR", "HKD")
    s.broker.rules_by_conid[EURHKD] = s.broker.rules_by_conid[EURUSD]
    s.broker.quote(EURHKD, bid="8.499", ask="8.501", last="8.5", sigma="8%")
    s.broker.contracts[TENCENT_CONID] = ("700", "SEHK", "HKD")
    s.clock.wall.now = HONG_KONG
    policy = reading("BIS_CBPOL_HK", 2.5, on=MONDAY)  # the euro's: the currency keeps its value
    await s.rig.store(repos.upsert_macro, [policy])
    await s.rig.reconciled()
    earlier = s.clock.now() - timedelta(hours=1)
    await s.rig.store(lambda store: hold(store, TENCENT, at=earlier))
    await idea(s, symbol=None, candidate="CN:TENCENT HOLDINGS", isin="KYG875721634")
    await cycle(s)  # pinned
    quote(s, TENCENT_CONID, "45")
    await seed_bars(s, TENCENT_CONID, 45.0, volume=LIQUID, listed=("700", "SEHK", "HKD"))
    plan = await cycle(s)
    assert (only(plan).action, codes(plan)) == ("wait", ["lot_unknown"]), plan.render()
    assert stock_orders(s, TENCENT_CONID) == []
    stated = BoardLot(
        exchange="SEHK", ticker="700", lot=100, isin="KYG875721634", known_at=s.clock.now()
    )
    await s.rig.store(stocks_repo.save_board_lots, [stated])
    plan = await cycle(s)
    assert only(plan).action == "enter", plan.render()
    # 1,250 euros at 8.5 dollars are 236 shares of 45: two lots of a hundred.
    (buy,) = stock_orders(s, TENCENT_CONID)
    assert (buy["side"], buy["quantity"]) == ("BUY", 200)


async def test_an_entry_on_paper_is_funded_placed_and_protected_and_leaves_without_its_stop(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings, paper=True)
    s.broker.settle_cash = True
    await idea(s)
    await cycle(s)
    (buy,) = stock_orders(s, SPPW)
    assert (buy["side"], buy["quantity"]) == ("BUY", 27)
    s.fill_working()
    await s.service.jobs.heartbeat()  # the fill is followed: the holding and its stop
    assignment = await s.rig.store(repo.holding_assignment, SPPW)
    assert assignment is not None
    assert assignment.owner is Sleeve.SATELLITE
    (stop,) = [o for o in s.broker.live() if o.conid == SPPW and o.side == "SELL"]
    assert D(str(stop.aux_price)) == D(40)  # the stop rests at the invalidation
    plan = await cycle(s)
    held = next(d for d in plan.decisions if d.thesis.thesis_id == 1)
    assert (held.action, held.held) == ("hold", D(27))
    assert (await state(s)).state is ThesisState.ACTIVE
    # The stop is missing when the target is reached: the exit goes all the same.
    stop.status = "Cancelled"
    walked(s, SPPW, "60.5")
    plan = await cycle(s)
    assert (only(plan).action, only(plan).reason) == ("exit", "target")
    sells = [body for body in stock_orders(s, SPPW) if body["side"] == "SELL"]
    assert [(b["orderType"], b["quantity"]) for b in sells][-1] == ("LMT", 27), sells


async def test_an_exit_goes_on_while_the_book_cannot_be_valued_and_nothing_is_entered(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    """DECISIONS D219: another holding's units and fills disagree, so the book has no value now:
    no new idea is entered nor capital recorded, and an idea at its target still leaves."""
    s = await started(make, shipped_settings, paper=True)
    s.broker.settle_cash = True
    await idea(s)
    await cycle(s)
    s.fill_working()
    await s.service.jobs.heartbeat()
    await cycle(s)
    s.rig.clock.advance(1)
    await s.path.reconciler.accept(actor="test", reason="the test's own cash")
    (other, *_) = [
        a.conid
        for a in await s.rig.store(repo.holding_assignments)
        if a.owner is Sleeve.CORE and s.broker.positions[a.conid][0] > 0
    ]
    s.broker.positions[other] = (D(0), "EUR")  # gone, with no trade the bot knows
    walked(s, SPPW, "60.5")
    await idea(s, symbol="FCX")
    plan = await cycle(s)
    left, waits = plan.decisions
    assert (left.action, left.reason) == ("exit", "target")
    assert waits.action == "wait"
    assert "not of the same moment" in str(plan.entries_blocked)
    assert plan.capital is None
    assert [b["side"] for b in stock_orders(s, SPPW)][-1] == "SELL"
    assert stock_orders(s, FCX) == []


async def test_a_position_its_stop_sold_is_closed_for_the_stop(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings, paper=True)
    s.broker.settle_cash = True
    await idea(s)
    await cycle(s)
    s.fill_working()
    await s.service.jobs.heartbeat()
    await cycle(s)
    (stop,) = [o for o in s.broker.live() if o.conid == SPPW and o.side == "SELL"]
    quote(s, SPPW, "39.9")
    s.broker.fill(stop.order_id, price="39.9")
    await s.service.jobs.heartbeat()
    plan = await cycle(s)
    assert (only(plan).action, only(plan).reason) == ("close", "stop")
    (graded,) = await s.rig.store(thesis_repo.grades, as_of=MONDAY)
    assert (graded.exit_reason, graded.mode, graded.reached) == ("stop", ExecutionMode.PAPER, False)


async def test_a_position_bought_and_stopped_between_two_cycles_is_closed_and_graded(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    """No cycle saw it open: it is opened and closed in the same one, not left approved and
    bought again."""
    s = await started(make, shipped_settings, paper=True)
    s.broker.settle_cash = True
    await idea(s)
    await cycle(s)
    s.fill_working()
    await s.service.jobs.heartbeat()
    (stop,) = [o for o in s.broker.live() if o.conid == SPPW and o.side == "SELL"]
    quote(s, SPPW, "39.9")
    s.broker.fill(stop.order_id, price="39.9")
    await s.service.jobs.heartbeat()
    assert (await state(s)).state is ThesisState.APPROVED
    assert only(await cycle(s)).action == "close"
    closed = await state(s)
    assert (closed.state, closed.exit_reason) == (ThesisState.CLOSED, "stop")
    (graded,) = await s.rig.store(thesis_repo.grades, as_of=MONDAY)
    assert graded.exit_reason == "stop"
    assert (await cycle(s)).decisions == []


async def test_a_position_in_dollars_is_graded_and_repays_in_euros(
    make: Any, shipped_settings: ObliskConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ten of FCX from 45 to 61 dollars, a dollar being 0.80 euros the day it was bought and 0.86
    now: 160 dollars are 137.60 euros."""
    repaid: list[Decimal] = []

    async def noted(_options: Any, _decision: Any, gain: Decimal) -> None:
        repaid.append(gain)

    monkeypatch.setattr(ThesisOptions, "repay", noted)
    s = await small_account(make, shipped_settings, cap_base=100000)
    start, end = s.clock.now() - timedelta(days=5), s.clock.now() - timedelta(minutes=10)

    def traded(store: Store) -> None:
        held = ideas_rig.bought(
            store, mode=ExecutionMode.PAPER, at=start, price="45", quantity="10",
            conid=FCX, symbol="FCX", currency="USD",
        )  # fmt: skip
        ideas_rig.filled(
            store, thesis_id=held, mode=ExecutionMode.PAPER, side=OrderSide.SELL, at=end,
            price="61", conid=FCX,
        )  # fmt: skip
        rates = ((start, "0.80"), (end, "0.86"))
        fx_repo.record_rates(
            store, [fx_repo.FxRate("USD", at.date(), D(rate), "test", at) for at, rate in rates]
        )

    await s.rig.store(traded)
    await s.rig.heartbeat_reconciled()
    thesis_book = book(s)
    plan = await thesis_book.survey(ExecutionMode.PAPER)
    assert only(plan).action == "close", plan.render()
    await thesis_book.apply(plan)
    (graded,) = await s.rig.store(thesis_repo.grades, as_of=MONDAY)
    assert graded.payoff == pytest.approx(D(16) / D(45))
    assert graded.payoff_base == pytest.approx(D(61) * D("0.86") / (D(45) * D("0.80")) - 1)
    assert repaid == [D(16) * D(10) * D("0.86")]


def jumped(s: ServiceRig, conid: int) -> ShareDoubt:
    """Nobody knows yet whether the shares of ``conid`` changed."""
    return ShareDoubt(
        conid=conid,
        kind="jump",
        opened_at=s.clock.now(),
        session=MONDAY - timedelta(days=3),
        close=D(45),
        detail="it jumped and nothing says why",
    )


async def test_an_idea_on_a_share_in_doubt_waits_and_its_owner_is_told(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings)
    await idea(s)
    await s.rig.store(open_doubt, jumped(s, SPPW))
    thesis_book = book(s)
    plan = await thesis_book.survey(ExecutionMode.SHADOW)
    assert (only(plan).action, codes(plan)) == ("wait", ["entries_blocked"])
    assert await thesis_book.apply(plan) == []
    assert (await log(s))[-1] == "withheld: entries_blocked: it jumped and nothing says why"


@pytest.mark.parametrize("seen", [True, False], ids=["open", "filled since the last cycle"])
async def test_a_position_in_a_share_in_doubt_is_held_whatever_its_price(
    make: Any, shipped_settings: ObliskConfig, seen: bool
) -> None:
    """Its levels are of the old shares: the price of the new ones says nothing about them."""
    s = await small_account(make, shipped_settings, cap_base=100000)
    await held_idea(s, await idea(s), ExecutionMode.PAPER, seen=seen)
    walked(s, SPPW, "39")
    await s.rig.store(open_doubt, jumped(s, SPPW))
    kept = only(await book(s).survey(ExecutionMode.PAPER))
    assert (kept.action, kept.held) == ("hold", D(10)), kept
    assert kept.reason == "it jumped and nothing says why"


@pytest.mark.parametrize(
    "option",
    [
        {"expression": Expression.OPTION},
        {
            "expression": Expression.AUTO,
            "view": View.BEARISH,
            "target": D(30),
            "invalidation": D(50),
        },
    ],
    ids=["a rise held as an option alone", "a fall"],
)
async def test_an_idea_that_is_an_option_or_nothing_never_buys_the_share(
    make: Any, shipped_settings: ObliskConfig, option: dict[str, Any]
) -> None:
    """The intake refuses both where no option is collected; one stored before that is no buy."""
    s = await started(make, shipped_settings)
    stored = await idea(s)
    leave = {"at": EUROPE, "actor": "test", "detail": "test"}
    await s.rig.store(
        lambda store: thesis_repo.move(store, stored.thesis_id, ThesisState.WITHDRAWN, **leave)
    )
    other = Thesis.model_validate({**stored.model_dump(), **option, "thesis_id": 2})
    await s.rig.store(lambda store: thesis_repo.insert_thesis(store, other, actor="test"))
    thesis_book = book(s)
    plan = await thesis_book.survey(ExecutionMode.SHADOW)
    assert (only(plan).action, codes(plan)) == ("refuse", ["no_options"]), plan.render()
    assert await thesis_book.apply(plan) == []


async def test_a_thesis_of_another_mode_s_record_is_left_alone(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings)
    await idea(s)
    thesis_book = book(s)
    await thesis_book.apply(await thesis_book.survey(ExecutionMode.SHADOW))
    plan = await thesis_book.survey(ExecutionMode.PAPER)
    assert (only(plan).action, only(plan).reason) == (
        "hold",
        "it belongs to the shadow record, not this mode's",
    )
    live = await thesis_book.survey(ExecutionMode.LIVE)
    assert live.capital == D(0)  # the live share is the capital allocation rule's


# ── what the cycle and the digest say ──


async def test_a_venue_the_calendars_cannot_judge_withholds_the_entry(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings)
    await idea(s)

    class NoVenue:
        def venue_for_ibkr(self, code: str) -> str:
            raise CalendarError(f"IBKR exchange code {code!r} maps to no venue")

    plan = await book(s, calendars=NoVenue()).survey(ExecutionMode.SHADOW)
    assert codes(plan) == ["venue_not_tradable"]
    assert "its venue cannot be judged" in only(plan).reason


@pytest.mark.parametrize("fault", ["in doubt", "no value"])
async def test_a_book_without_ideas_records_no_capital_it_cannot_know(
    make: Any, shipped_settings: ObliskConfig, fault: str
) -> None:
    """The record of what it held is read later as its return: none is better than a wrong one."""
    s = await started(make, shipped_settings, paper=True)
    s.broker.positions[SPPW] = (D(10), "EUR")
    s.broker.marks[SPPW] = D(45)
    await s.rig.assign(SPPW, Sleeve.CORE)
    await s.rig.reconciled()
    thesis_book = book(s)
    assert (await thesis_book.survey(ExecutionMode.PAPER)).capital is not None
    if fault == "in doubt":
        await s.rig.store(open_doubt, jumped(s, SPPW))
    else:
        s.broker.nav = None
    assert (await thesis_book.survey(ExecutionMode.PAPER)).capital is None


async def test_the_cycle_s_thesis_step_says_what_it_did(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings)
    await idea(s)
    plan = await surveyed(s)
    assert jobs._judge_theses((plan, []), dry_run=True).status == "ok"
    unpriced = jobs._judge_theses((plan, []), dry_run=False)
    assert (unpriced.status, unpriced.reason) == (
        "degraded",
        "1 planned trade(s) could not be priced",
    )
    plan.blocked = "the kill switch drill"
    assert jobs._judge_theses((plan, []), dry_run=False).status == "skipped"
    plan.blocked = "the account cannot be read: down"
    assert jobs._judge_theses((plan, []), dry_run=False).status == "error"
    dry = await s.service.jobs.cycle("test", MONDAY, dry_run=True)
    assert dry.theses is not None
    assert dry.made == []
    assert (await state(s)).state is ThesisState.CANDIDATE  # a dry run writes nothing


async def test_the_digest_says_when_the_book_cannot_be_surveyed(
    make: Any, shipped_settings: ObliskConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = await started(make, shipped_settings)

    async def broken(_mode: ExecutionMode) -> ThesisPlan:
        raise ObliskError("the store is locked")

    monkeypatch.setattr(s.service.jobs._thesis, "survey", broken)
    await s.service.jobs.digest(MONDAY)
    body = s.notifier.digest()
    assert "Thesis book:\n  not surveyed" in body
    assert "record: no thesis has closed" in body
    assert "cannot read: the thesis book cannot be surveyed: the store is locked" in body


async def test_a_position_is_held_while_an_order_works_or_no_quote_judges_it(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings)
    await idea(s)
    await cycle(s)
    await work(s)
    thesis_book = book(s)
    # No quote: its levels are not judged, and it is held.
    del s.broker.quotes[SPPW]
    plan = await thesis_book.survey(ExecutionMode.SHADOW)
    assert (only(plan).action, plan.blocked) == ("hold", None)
    assert only(plan).reason == "it has no quote now, so its levels cannot be judged"
    assert plan.aged[0].startswith("SPPW has no quote now: valued at its last stored price, of ")
    assert plan.aged[0] in plan.render()
    quote(s, SPPW, "39")
    plan = await thesis_book.survey(ExecutionMode.SHADOW)
    assert only(plan).action == "exit"
    await thesis_book.apply(plan)
    plan = await thesis_book.survey(ExecutionMode.SHADOW)  # its exit works
    assert (only(plan).action, only(plan).reason) == ("hold", "an order still works on it")
    await work(s)
    # Sold out, but another order still works on the instrument: closed once it has ended.
    parts = build_capital(s.path.settings, s.path, now=s.clock.now)
    extra = await parts.maker.make(
        conid=SPPW, side=OrderSide.BUY, quantity=D(1), sleeve=Sleeve.SATELLITE,
        reason="thesis", mode=ExecutionMode.SHADOW, thesis_id="T1",
    )  # fmt: skip
    assert not isinstance(extra, str)
    plan = await thesis_book.survey(ExecutionMode.SHADOW)
    assert (only(plan).action, only(plan).reason) == ("hold", "an order still works on it")
    assert only(plan).held == D(0)


async def test_a_share_in_pence_is_priced_in_pounds_and_waits_outside_shadow(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    """Vodafone at 100 pence. Simulated, it is bought at a pound; of the broker nothing is asked
    until a round trip in pounds has confirmed the conversion (DECISIONS D250)."""
    s = await started(make, shipped_settings)
    vodafone = 140148322
    s.broker.rules_by_conid[vodafone] = s.broker.rules_answer | {
        "incrementRules": [{"lowerEdge": 0.0, "increment": 0.0005}],  # in pounds
        "priceMagnifier": 100,
    }
    s.broker.quote(vodafone, bid="99.98", ask="100.02", last="100")
    maker = build_capital(s.path.settings, s.path, now=s.clock.now).maker
    asked = {
        "conid": vodafone, "side": OrderSide.BUY, "quantity": D(10), "sleeve": Sleeve.SATELLITE,
        "reason": "thesis", "thesis_id": "T1",
    }  # fmt: skip
    waits = await maker.make(**asked, mode=ExecutionMode.PAPER)
    assert str(waits).startswith("it waits: IBKR quotes VOD in 1/100 of its GBP")
    made = await maker.make(**asked, mode=ExecutionMode.SHADOW)
    assert not isinstance(made, str)
    assert D("0.99") < made.terms.price.limit < D("1.01")


async def test_cash_that_cannot_be_valued_blocks_the_book(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings)
    await idea(s)
    s.broker.cash["GBP"] = (D(5), None)
    plan = await surveyed(s)
    assert plan.blocked == "the GBP cash cannot be valued in EUR"
    assert plan.decisions == []


# ── what real money would do (DECISIONS D216) ──


async def small_account(
    make: Any, settings: ObliskConfig, *, cap_base: int = 10000, **kw: Any
) -> ServiceRig:
    """A book of 1,000 (125 a normal idea) on paper, in New York, with the live share recorded."""
    s = await started(make, settings, cap_base=cap_base, paper=True, **kw)
    s.clock.wall.now = NEW_YORK
    share = AllocationEvent(EUROPE, THESIS_BOOK, D("0.10"), "allocation rule", "exploration")
    await s.rig.store(record_allocation, share)
    await seed_bars(s, FCX, 45.0, volume=LIQUID)
    await s.rig.heartbeat_reconciled()
    return s


async def test_paper_trades_an_idea_that_live_refuses_each_with_its_reason(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await small_account(make, shipped_settings)
    s.broker.cash["USD"] = (D(0), D("0.86"))
    await idea(s, symbol="FCX")
    thesis_book = book(s)
    live = await thesis_book.survey(ExecutionMode.LIVE)
    assert (only(live).action, codes(live)) == ("wait", ["round_trip_cost"])
    # Three shares at 45 dollars, 116 euros: 4.7 % of them, against a ceiling of 2 %.
    refusal = (
        "buying and selling 116.10 of FCX costs 4.74% of it, converting the money each way, "
        "above the ceiling of 2.00% (its spread is 0.09%: real-time quote)"
    )
    assert refusal in only(live).reason
    assert only(live).live is None  # the live account needs no note of itself
    paper = await thesis_book.survey(ExecutionMode.PAPER)
    assert only(paper).action == "enter"
    assert "the gate passed" in only(paper).reason
    assert f"with real money: refused, round_trip_cost: {refusal}" in paper.render()
    assert await s.rig.store(live_checks, ExecutionMode.PAPER, as_of=MONDAY) == []
    (made,) = await thesis_book.apply(paper)
    assert made.thesis_id == "T1"
    (check,) = await s.rig.store(live_checks, ExecutionMode.PAPER, as_of=MONDAY)
    assert (check.thesis_id, check.size_base, check.quantity) == (1, D(125), D(3))
    # With the dollars already held it would have opened: the conversions alone refuse it.
    assert (check.code, check.code_held) == ("round_trip_cost", None)
    assert check.cost is not None
    assert check.cost_held is not None
    assert check.cost > D("0.02") >= check.cost_held
    assert refusal in check.reason


async def quiet_share(make: Any, settings: ObliskConfig) -> ServiceRig:
    """An idea of 1,250 in a share that trades 4.5 million dollars a day: on the assumed spread
    its round trip is above the ceiling at any size."""
    s = await small_account(make, settings, cap_base=100000)
    await seed_bars(s, FCX, 45.0)
    await idea(s, symbol="FCX")
    return s


async def test_a_quiet_share_opens_with_real_money_on_the_spread_of_its_quote(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    """D224: the quote's 0.09 % in place of the 1 % a leg assumed for a share that trades little."""
    s = await quiet_share(make, shipped_settings)
    thesis_book = book(s)
    live = await thesis_book.survey(ExecutionMode.LIVE)
    assert only(live).action == "enter", live.render()
    paper = await thesis_book.survey(ExecutionMode.PAPER)
    assert "with real money: " in paper.render()
    assert "(its spread is 0.09%: real-time quote)" in paper.render()
    await thesis_book.apply(paper)
    (check,) = await s.rig.store(live_checks, ExecutionMode.PAPER, as_of=MONDAY)
    assert (check.code, check.spread_basis) == (None, "real-time quote")
    assert check.spread is not None
    assert check.spread == pytest.approx(D("0.04") / 45)


@pytest.mark.parametrize(
    ("row", "why"),
    [
        ({"availability": "ZB"}, "the quote is frozen"),
        ({"bid": "45.03"}, "crossed or locked"),
        ({"bid": "45.02"}, "crossed or locked"),
        ({"updated_ms": int((NEW_YORK - timedelta(minutes=5)).timestamp() * 1000)}, "is stale"),
    ],
)
async def test_a_quiet_share_whose_quote_cannot_be_trusted_is_refused_as_before(
    make: Any, shipped_settings: ObliskConfig, row: dict[str, Any], why: str
) -> None:
    s = await quiet_share(make, shipped_settings)
    s.broker.quote(FCX, **{"bid": "44.98", "ask": "45.02", "last": "45", "sigma": "15%", **row})
    plan = await book(s).survey(ExecutionMode.LIVE)
    assert (only(plan).action, codes(plan)) == ("wait", ["round_trip_cost"]), plan.render()
    assert "its spread is assumed: " in only(plan).reason
    assert why in only(plan).reason


async def test_a_wide_quote_refuses_a_share_the_assumption_would_let_through(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await quiet_share(make, shipped_settings)
    await seed_bars(s, FCX, 45.0, volume=LIQUID)
    s.broker.quote(FCX, bid="44.98", ask="45.02", last="45", sigma="15%", availability="ZB")
    assumed = await book(s).survey(ExecutionMode.LIVE)
    assert only(assumed).action == "enter", assumed.render()
    s.broker.quote(FCX, bid="44.50", ask="45.50", last="45", sigma="15%")
    wide = await book(s).survey(ExecutionMode.LIVE)
    assert codes(wide) == ["round_trip_cost"]
    assert "(its spread is 2.22%: real-time quote)" in only(wide).reason


async def test_a_currency_already_held_pays_no_conversion_until_it_is_spoken_for(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await small_account(make, shipped_settings)
    # 410 dollars less three shares at 45 leaves 236 euros, above the working balance of 100;
    # three more would leave 107 and a third idea's 0, so its leg would convert.
    s.broker.cash["USD"] = (D(20000), D("0.86"))  # the account's, of which 410 are the book's
    await s.rig.book_owns("410")
    for conid in (ALB, CCJ):
        quote(s, conid, "45")
        await seed_bars(s, conid, 45.0, volume=LIQUID)
    for symbol in ("FCX", "ALB", "CCJ"):
        await idea(s, symbol=symbol)
    plan = await book(s).survey(ExecutionMode.LIVE)
    found = {d.thesis.instrument.symbol: d for d in plan.decisions}
    assert {name: d.action for name, d in found.items()} == {
        "FCX": "enter",
        "ALB": "enter",
        "CCJ": "wait",
    }, plan.render()
    assert [f.code.value for f in found["CCJ"].findings] == ["round_trip_cost"]


async def test_what_an_idea_spends_of_a_currency_is_counted_in_that_currency(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    """375 dollars: the first idea takes 125 euros of them, 145 dollars. The second's three
    shares would leave 95, under the balance of 100 euros, and its conversion is too dear."""
    s = await small_account(make, shipped_settings)
    s.broker.cash["USD"] = (D(20000), D("0.86"))
    await s.rig.book_owns("375")
    quote(s, ALB, "45")
    await seed_bars(s, ALB, 45.0, volume=LIQUID)
    for symbol in ("FCX", "ALB"):
        await idea(s, symbol=symbol)
    plan = await book(s).survey(ExecutionMode.LIVE)
    assert [d.action for d in plan.decisions] == ["enter", "wait"], plan.render()
    assert [f.code.value for f in plan.decisions[1].findings] == ["round_trip_cost"]


async def test_dollars_that_would_leave_less_than_the_working_balance_pay_the_conversion(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    """245 less three shares at 45 leave 110 dollars, 94.60 euros: under the balance of 100."""
    s = await small_account(make, shipped_settings)
    s.broker.cash["USD"] = (D(20000), D("0.86"))
    await s.rig.book_owns("245")
    await idea(s, symbol="FCX")
    plan = await book(s).survey(ExecutionMode.LIVE)
    assert (only(plan).action, codes(plan)) == ("wait", ["round_trip_cost"]), plan.render()


async def test_dollars_an_open_buy_takes_are_not_free(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await small_account(make, shipped_settings)
    thesis_book = book(s)
    await idea(s, symbol="FCX")
    (made,) = await thesis_book.apply(await thesis_book.survey(ExecutionMode.PAPER))
    assert (made.terms.quantity, made.terms.price.limit > D(0)) == (D(3), True)
    cash = await thesis_book._capital.cash()
    _, buys = await thesis_book._cash.pending(ExecutionMode.PAPER)
    free = await thesis_book._cash.free_currency(ExecutionMode.PAPER, buys, cash)
    # The account's 20,000 dollars are not the book's, and neither are its 200,000 euros (D220).
    assert free["USD"] == -3 * made.terms.price.limit
    assert free["EUR"] == D(10000)
    await s.rig.book_owns("1000")
    free = await thesis_book._cash.free_currency(ExecutionMode.PAPER, buys, cash)
    assert free["USD"] == D(1000) - 3 * made.terms.price.limit
    # A buy the order path cannot describe takes nobody knows what: nothing is known to be free.
    terms = made.terms.model_copy(update={"conid": 999999991})
    unknown = made.model_copy(update={"terms": terms})
    assert await thesis_book._cash.free_currency(ExecutionMode.PAPER, [unknown], cash) == {}


async def test_the_live_account_refuses_an_idea_no_schedule_prices(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    priced = shipped_settings.costs.commissions
    costs = shipped_settings.costs.model_copy(
        update={"commissions": [c for c in priced if "XNYS" not in (c.venues or [])]}
    )
    s = await small_account(make, shipped_settings.model_copy(update={"costs": costs}))
    await idea(s, symbol="FCX")
    live = await book(s).survey(ExecutionMode.LIVE)
    assert (only(live).action, codes(live)) == ("wait", ["cost_unpriced"])
    assert "real money is not spent on an unknown cost" in only(live).reason
    paper = await book(s).survey(ExecutionMode.PAPER)
    assert only(paper).action == "enter"
    note = only(paper).live
    assert note.refusal.code.value == "cost_unpriced"
    await book(s).apply(paper)
    (check,) = await s.rig.store(live_checks, ExecutionMode.PAPER, as_of=MONDAY)
    assert (check.code, check.cost, check.cost_held) == ("cost_unpriced", None, None)


async def test_an_idea_too_small_for_real_money_says_so_and_not_its_cost(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await small_account(make, shipped_settings)
    # The record sent the book back: the live account gives it nothing.
    back = AllocationEvent(NEW_YORK, THESIS_BOOK, D("0.02"), "allocation rule", "stepped back")
    await s.rig.store(record_allocation, back)
    await idea(s, symbol="FCX")
    live = await book(s).survey(ExecutionMode.LIVE)
    assert codes(live) == ["too_small"]  # 25 of a book of 200: under one share, and the minimum
    paper = await book(s).survey(ExecutionMode.PAPER)
    assert (only(paper).action, only(paper).live.refusal.code.value) == ("enter", "too_small")
    await book(s).apply(paper)
    (check,) = await s.rig.store(live_checks, ExecutionMode.PAPER, as_of=MONDAY)
    assert (check.size_base, check.quantity, check.cost) == (D(25), D(0), None)


# ── H13's holdbacks on the live account ──


async def _hold_back(s: ServiceRig, group: str) -> None:
    look = H13Look(
        record="live",
        group=group,
        month="2027-06",
        look=1,
        months=6,
        closed=4,
        mean=-0.05,
        sd=0.01,
        t_up=None,
        t_down=-12.0,
        c_up=None,
        c_down=3.365,
        without_best=None,
        step=False,
        back=True,
        evaluable=True,
        series="[]",
        detail="below its boundary",
        at=EUROPE,
    )
    await s.rig.store(record_h13_look, look)


async def test_a_held_back_source_is_refused_and_a_held_back_conviction_sized_as_normal(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings)
    share = AllocationEvent(EUROPE, THESIS_BOOK, D("0.10"), "allocation rule", "exploration")
    await s.rig.store(record_allocation, share)
    await idea(s, conviction="max")
    thesis_book = book(s)
    before = only(await thesis_book.survey(ExecutionMode.LIVE))
    await _hold_back(s, "conviction:max")
    normal = only(await thesis_book.survey(ExecutionMode.LIVE))
    assert before.size_base is not None
    assert normal.size_base is not None
    assert normal.size_base == before.size_base / shipped_settings.thesis.conviction.max
    # In shadow nothing is held back: the holdbacks are the live account's.
    shadow = only(await thesis_book.survey(ExecutionMode.SHADOW))
    assert shadow.action == "enter"
    await _hold_back(s, "source:owner")
    refused = await thesis_book.survey(ExecutionMode.LIVE)
    assert only(refused).action == "refuse"
    assert codes(refused) == ["held_back"]
    assert "no longer traded on the account" in only(refused).reason


async def test_each_cycle_records_the_book_s_capital_for_h13_even_with_no_idea(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings)
    thesis_book = book(s)
    plan = await thesis_book.survey(ExecutionMode.SHADOW)
    assert plan.decisions == []
    assert plan.capital is not None
    assert plan.capital > D(0)
    await thesis_book.apply(plan)
    await thesis_book.apply(await thesis_book.survey(ExecutionMode.SHADOW))
    (kept,) = await s.rig.store(book_capital)
    assert (kept.mode, kept.on, kept.capital) == (ExecutionMode.SHADOW, MONDAY, plan.capital)
    # An account that cannot be read records nothing and blocks nothing while the book is idle.
    s.broker.unavailable.add("ledger")
    idle = await thesis_book.survey(ExecutionMode.SHADOW)
    assert (idle.capital, idle.blocked) == (None, None)


async def test_a_held_back_analyst_segment_is_refused_on_the_live_account(
    make: Any, shipped_settings: ObliskConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = await started(make, shipped_settings)
    share = AllocationEvent(EUROPE, THESIS_BOOK, D("0.10"), "allocation rule", "exploration")
    await s.rig.store(record_allocation, share)
    stored = await idea(s)
    monkeypatch.setattr(
        rebalance_thesis.analyst_repo, "thesis_segments", lambda _s: {stored.thesis_id: "m1-abc"}
    )
    await _hold_back(s, "analyst:m1-abc")
    refused = await book(s).survey(ExecutionMode.LIVE)
    assert only(refused).action == "refuse"
    assert "analyst segment is no longer traded" in only(refused).reason


# ── real money for the analyst's ideas (DECISIONS D232, D234) ──

MODEL = "gemini-3.5-flash-lite"


def passed_exam() -> list[ExamReading]:
    return [
        ExamReading(
            exam="H19",
            model_id=MODEL,
            reading="go_on",
            estimate=0.05,
            theta=0.03,
            read_on=MONDAY - timedelta(days=9),
        )
    ]


def unread_exams() -> list[ExamReading]:
    raise ObliskError("the registry is not a list")


async def analyst_idea(s: ServiceRig, *, weeks: int = 8, **changes: Any) -> Thesis:
    """An idea of the analyst waiting, whose model held another on paper for ``weeks``."""

    def on_paper(store: Store) -> None:
        start = NEW_YORK - timedelta(days=100)
        repo.record_mode_change(
            store,
            ModeChange(
                at=start,
                from_mode=ExecutionMode.SHADOW,
                to_mode=ExecutionMode.PAPER,
                direction="upgrade",
                actor="owner",
                reason="test",
            ),
        )
        if weeks:
            earlier = ideas_rig.bought(
                store, mode=ExecutionMode.PAPER, at=start, price="50", quantity="2"
            )
            ideas_rig.written_by(store, earlier, MODEL, start)
            end = start + timedelta(days=weeks * 7 - 1)
            ideas_rig.sold(store, earlier, at=end, price="60", quantity="2")

    await s.rig.store(on_paper)
    stored = await idea(s, source=ThesisSource.ANALYST, **{"symbol": "FCX", **changes})
    await s.rig.store(ideas_rig.written_by, stored.thesis_id, MODEL, EUROPE)
    return stored


async def test_real_money_buys_an_idea_of_the_analyst_once_the_three_conditions_are_met(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await small_account(make, shipped_settings, cap_base=100000)
    await analyst_idea(s)
    plan = await book(s, exams=passed_exam).survey(ExecutionMode.LIVE)
    assert only(plan).action == "enter", plan.render()


@pytest.mark.parametrize(
    ("exams", "weeks", "ceiling", "why"),
    [
        (list, 8, "0.01", "an exam its model passed (untested)"),
        (unread_exams, 8, "0.01", "an exam its model passed (untested)"),
        (passed_exam, 7, "0.01", "8 weeks of its ideas on paper (not met)"),
        (passed_exam, 0, "0.01", "8 weeks of its ideas on paper (untested)"),
        (
            passed_exam,
            8,
            "0.001",
            "a normal idea's round trip within 0.1% at the account's size (not met)",
        ),
    ],
)
async def test_an_idea_of_the_analyst_waits_for_the_condition_real_money_misses(
    make: Any,
    shipped_settings: ObliskConfig,
    exams: ExamSource,
    weeks: int,
    ceiling: str,
    why: str,
) -> None:
    s = await small_account(
        make, shipped_settings, cap_base=100000, analyst_max_round_trip_cost=D(ceiling)
    )
    await analyst_idea(s, weeks=weeks)
    thesis_book = book(s, exams=exams)
    plan = await thesis_book.survey(ExecutionMode.LIVE)
    assert (only(plan).action, codes(plan)) == ("wait", ["not_proven"]), plan.render()
    assert only(plan).reason.endswith(f"real money waits for {why}")
    assert only(plan).ledger  # its own checks passed: the idea ledger grades it all the same
    # Paper, where it earns them, asks for none.
    paper = await thesis_book.survey(ExecutionMode.PAPER)
    assert only(paper).action == "enter", paper.render()


async def test_an_idea_of_the_analyst_nobody_can_trace_to_a_model_waits(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await small_account(make, shipped_settings, cap_base=100000)
    await idea(s, symbol="FCX", source=ThesisSource.ANALYST)
    plan = await book(s, exams=passed_exam).survey(ExecutionMode.LIVE)
    assert codes(plan) == ["not_proven"]
    assert only(plan).reason.endswith("no recorded call of a model wrote it")


async def test_the_owner_s_ideas_ask_for_none_of_the_analyst_s_conditions(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await small_account(make, shipped_settings, cap_base=100000)
    await idea(s, symbol="FCX")
    plan = await book(s, exams=unread_exams).survey(ExecutionMode.LIVE)
    assert only(plan).action == "enter", plan.render()


class _Reserve:
    """The reserve's funding, which can always raise what is asked of it."""

    def __init__(self, pending: Decimal | int = 0, deferred: tuple[str, ...] = ()) -> None:
        self.asked: list[Decimal] = []
        self.pending = D(pending)
        self.deferred = deferred

    async def funding_pending(self, *_: Any) -> Decimal:
        return self.pending

    async def plan_funding(self, _mode: Any, _view: Any, need: Decimal, **_kw: Any) -> FundingPlan:
        self.asked.append(need)
        return FundingPlan(need, deferred=self.deferred)


async def test_the_reserve_sells_nothing_for_an_idea_real_money_may_not_buy(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    """The one sale a cycle is left for the owner's idea behind it."""
    s = await small_account(make, shipped_settings, cap_base=100000)
    s.broker.cash = {"EUR": (D(2000), None)}
    s.broker.nav = D(100000)
    await analyst_idea(s)
    await idea(s)
    reserve = _Reserve()
    plan = await book(s, exams=list, funding=reserve).survey(ExecutionMode.LIVE)
    first, second = plan.decisions
    assert [f.code.value for f in first.findings] == ["no_cash", "not_proven"], plan.render()
    assert (first.action, second.action) == ("wait", "fund"), plan.render()
    assert len(reserve.asked) == 1


async def test_a_funding_sale_that_must_wait_is_told_and_without_a_reserve_the_idea_waits(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await small_account(make, shipped_settings, cap_base=100000)
    s.broker.cash = {"EUR": (D(2000), None)}
    s.broker.nav = D(100000)
    await idea(s)
    alone = only(await book(s, funding=None).survey(ExecutionMode.PAPER))
    assert (alone.action, [f.code.value for f in alone.findings]) == ("wait", ["no_cash"])

    class Shut(_Reserve):
        async def sell(self, *_: Any) -> tuple[list[OrderIntent], list[str]]:
            return [], ["IWDA: XETR is not tradable now (closed)"]

    thesis_book = book(s, funding=Shut())
    plan = await thesis_book.survey(ExecutionMode.PAPER)
    assert only(plan).action == "fund", plan.render()
    assert await thesis_book.apply(plan) == []
    assert (await state(s)).state is ThesisState.APPROVED
    told = "withheld: funding sales wait: IWDA: XETR is not tradable now (closed)"
    assert (await log(s))[-1] == told


async def test_the_sales_already_working_pay_for_one_idea_and_the_next_raises_the_rest(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    """Their proceeds are counted once: twice, the second idea would wait for money nobody is
    raising; not at all, the reserve would sell for the first idea again."""
    s = await small_account(make, shipped_settings, cap_base=100000)
    s.broker.cash = {"EUR": (D(2000), None)}
    s.broker.nav = D(100000)
    quote(s, EXV1, "45")
    await seed_bars(s, EXV1, 45.0)
    await idea(s)
    await idea(s, symbol="EXV1")

    async def funded(reserve: _Reserve) -> tuple[list[str], list[Decimal]]:
        plan = await book(s, funding=reserve).survey(ExecutionMode.PAPER)
        return [d.action for d in plan.decisions], reserve.asked

    # Nothing works yet: the first is funded, and the second, as large, waits for its turn.
    actions, (need,) = await funded(_Reserve())
    assert (actions, need > 0) == (["fund", "wait"], True)
    # What works pays for the first to the cent, or with ten left over for the second.
    assert await funded(_Reserve(need)) == (["wait", "fund"], [need])
    assert await funded(_Reserve(need + 10)) == (["wait", "fund"], [need - 10])


async def test_a_funded_idea_says_what_it_will_buy_and_what_the_tax_rule_would_defer(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await small_account(make, shipped_settings, cap_base=100000)
    s.broker.cash = {"EUR": (D(2000), None)}
    s.broker.nav = D(100000)
    await idea(s)
    plain = only(await book(s, funding=_Reserve()).survey(ExecutionMode.PAPER))
    assert (plain.action, plain.quantity) == ("fund", D(27))  # 1,250 at 45
    assert "two-month" not in plain.reason
    deferring = _Reserve(deferred=("VAGT",))
    told = only(await book(s, funding=deferring).survey(ExecutionMode.PAPER))
    assert "the two-month rule would defer the loss on VAGT: real money would wait" in told.reason


async def test_dollars_the_book_keeps_pay_for_no_idea_in_euros(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    """Fifty dollars are 43 euros of its cash and stay as they are: the reserve raises as much."""
    s = await small_account(make, shipped_settings, cap_base=100000)
    s.broker.cash = {"EUR": (D(2000), None)}
    s.broker.nav = D(100000)
    await idea(s)
    without, beside = _Reserve(), _Reserve()
    await book(s, funding=without).survey(ExecutionMode.PAPER)
    s.broker.cash["USD"] = (D(50), D("0.86"))
    await s.rig.book_owns("50")
    await book(s, funding=beside).survey(ExecutionMode.PAPER)
    assert beside.asked == without.asked != []


async def test_the_reserve_raises_what_the_conversion_needs_beside_the_idea(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    """An idea in dollars: its size, the conversion's limit and the dollars' working balance."""
    s = await small_account(make, shipped_settings, cap_base=100000)
    s.broker.cash = {"EUR": (D(2000), None)}
    s.broker.nav = D(100000)
    await idea(s, symbol="FCX")
    reserve = _Reserve()
    plan = await book(s, funding=reserve).survey(ExecutionMode.LIVE)
    funded = only(plan)
    assert funded.action == "fund", plan.render()
    assert funded.size_base is not None
    currency = s.path.settings.execution.currency
    floor = D(100000) * s.path.settings.capital.budgets.cash_floor
    free = D(2000) - s.path.settings.execution.pretrade.cash_floor - floor - currency.buffer_base
    (need,) = reserve.asked
    assert need == funded.size_base * (1 + currency.limit_fraction) - free


async def test_an_idea_of_the_analyst_already_held_leaves_whatever_its_conditions(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await small_account(make, shipped_settings, cap_base=100000)
    await held_idea(s, await analyst_idea(s, symbol="SPPW"), ExecutionMode.LIVE)
    thesis_book = book(s, exams=unread_exams)
    kept = await thesis_book.survey(ExecutionMode.LIVE)
    assert (only(kept).action, only(kept).held) == ("hold", D(10)), kept.render()
    walked(s, SPPW, "60.5")
    leaves = await thesis_book.survey(ExecutionMode.LIVE)
    assert (only(leaves).action, only(leaves).reason) == ("exit", "target"), leaves.render()


# ── a stock on the SEC's listings (D195) ──

#: A US common stock the screen names: not in the universe file, no holdings-file line.
ACME_CIK, ACME_CONID, ACME_ISIN = 1234567, 765432, "US0378331005"


async def listed_acme(s: ServiceRig, close: str = "50") -> None:
    """ACME on the latest listings snapshot, found by IBKR's contract search, quoted, with bars."""
    known = s.clock.now() - timedelta(days=1)
    await s.rig.store(
        stocks_repo.save_snapshot,
        [
            StockListing(
                cik=ACME_CIK, ticker="ACME", name="ACME CORP", exchange="NYSE", venue="XNYS"
            )
        ],
        known_at=known,
        content_sha256="0" * 64,
    )
    # Incorporated in Delaware: a US issuer, whose shares carry no transaction tax.
    await s.rig.store(stocks_repo.save_company, ACME_CIK, 3571, known_at=known, incorporated="DE")
    s.broker.contracts[ACME_CONID] = ("ACME", "NYSE", "USD")
    CURRENCY[ACME_CONID] = "USD"
    quote(s, ACME_CONID, close)
    await seed_bars(s, ACME_CONID, float(close), listed=("ACME", "NYSE", "USD"))


def acme_draft(**changes: Any) -> ThesisDraft:
    """The analyst's draft naming ACME from the sheet's stock screen."""
    fields: dict[str, Any] = {
        "section": "stock",
        "symbol": "ACME",
        "view": "bullish",
        "expectation": "margins recover",
        "target": 70.0,
        "invalidation": 40.0,
        "horizon": HORIZON,
        "probability": 0.4,
        "facts": ["F1"],
    }
    answer = DraftAnswer.model_validate({**fields, **changes})
    return Proposal(1, "{}", (), answer, None).thesis_draft()


async def acme_idea(s: ServiceRig) -> Thesis:
    intake = ThesisIntake(s.path.settings, worker=s.rig.worker, now=s.clock.now)
    stored = await intake.submit(acme_draft(), actor="analyst")
    assert not isinstance(stored, list), stored
    return stored


async def test_a_screen_stock_goes_from_an_analyst_draft_to_a_shadow_fill_and_an_exit(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings)
    s.clock.wall.now = NEW_YORK
    await listed_acme(s)
    stored = await acme_idea(s)
    instrument = stored.instrument
    assert (instrument.symbol, instrument.candidate_key, instrument.isin) == (
        "ACME",
        f"sec:{ACME_CIK}",
        None,
    )
    assert (instrument.country, instrument.sector) == ("US", "SIC Manufacturing")
    assert (stored.source, stored.expression.value) == (ThesisSource.ANALYST, "shares")
    # Cycle one pins it by the contract search; cycle two enters it, in shadow without an ISIN.
    plan = await cycle(s)
    assert only(plan).action == "resolve", plan.render()
    pinned = (await state(s)).instrument
    assert (pinned.conid, pinned.listing_exchange, pinned.currency) == (ACME_CONID, "NYSE", "USD")
    plan = await cycle(s)
    assert only(plan).action == "enter", plan.render()
    await work(s)
    assert s.broker.placements == []  # shadow: nothing reached the broker
    plan = await cycle(s)
    assert only(plan).action == "hold", plan.render()
    walked(s, ACME_CONID, "70.5")
    plan = await cycle(s)
    assert (only(plan).action, only(plan).reason) == ("exit", "target")
    await work(s)
    plan = await cycle(s)
    assert (only(plan).action, only(plan).reason) == ("close", "target")
    (graded,) = await s.rig.store(thesis_repo.grades, as_of=MONDAY)
    assert graded.reached


async def test_a_screen_stock_on_paper_waits_for_its_isin_then_enters(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings, paper=True)
    s.clock.wall.now = NEW_YORK
    await listed_acme(s)
    await acme_idea(s)
    await cycle(s)  # pinned
    plan = await cycle(s)
    assert (only(plan).action, codes(plan)) == ("wait", ["no_isin"]), plan.render()
    assert stock_orders(s, ACME_CONID) == []
    assert (await state(s)).state is ThesisState.CANDIDATE
    intake = ThesisIntake(s.path.settings, worker=s.rig.worker, now=s.clock.now)
    refused = await intake.give_isin(1, "US0378331006", actor="owner")  # a bad check digit
    assert isinstance(refused, str)
    given = await intake.give_isin(1, ACME_ISIN, actor="owner")
    assert not isinstance(given, str), given
    assert given.instrument.isin == ACME_ISIN
    plan = await cycle(s)
    assert only(plan).action == "enter", plan.render()
    (buy,) = stock_orders(s, ACME_CONID)
    assert buy["side"] == "BUY"
    # Once the idea is no longer a candidate its ISIN is fixed.
    again = await intake.give_isin(1, ACME_ISIN, actor="owner")
    assert isinstance(again, str)


async def filed(s: ServiceRig, ticker: str, currency: str, **isins: int) -> None:
    """What the funds' reports of the quarter before state for ``ticker``."""
    await s.rig.store(
        stocks_repo.save_filed_isins,
        IsinDataSet(
            data_set="2026q3", ended_on=date(2026, 9, 30), known_at=EUROPE - timedelta(days=5)
        ),
        [
            FiledIsin(ticker=ticker, currency=currency, isin=isin, filers=filers)
            for isin, filers in isins.items()
        ],
    )


async def test_a_screen_stock_on_paper_finds_its_isin_and_enters_in_the_same_cycle(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings, paper=True)
    s.clock.wall.now = NEW_YORK
    await listed_acme(s)
    await filed(s, "ACME", "USD", **{ACME_ISIN: 12})
    await acme_idea(s)
    await cycle(s)  # pinned
    # The broker answers another contract for it: the idea waits, and says what was asked.
    s.broker.isins[ACME_ISIN] = (FCX,)
    s.broker.contracts[FCX] = ("FCX", "NYSE", "USD")
    plan = await cycle(s)
    assert (only(plan).action, codes(plan)) == ("wait", ["no_isin"]), plan.render()
    assert f"does not answer conid {ACME_CONID} ({ACME_ISIN}: {FCX})" in only(plan).reason
    assert "obliskiq idea isin T1" in only(plan).reason
    assert (await state(s)).instrument.isin is None
    assert stock_orders(s, ACME_CONID) == []
    # It answers the share's own: found, kept with who states it, and bought at once.
    s.broker.isins[ACME_ISIN] = (ACME_CONID,)
    plan = await cycle(s)
    assert only(plan).action == "enter", plan.render()
    (buy,) = stock_orders(s, ACME_CONID)
    assert buy["side"] == "BUY"
    bought = (await state(s)).instrument
    assert bought.isin == ACME_ISIN
    assert bought.isin_source == "12 filers in the funds' reports to the SEC (2026q3)"


async def test_the_isin_given_while_the_plan_was_made_is_the_one_kept(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings, paper=True)
    s.clock.wall.now = NEW_YORK
    await listed_acme(s)
    await filed(s, "ACME", "USD", **{"US5949181045": 12})
    s.broker.isins["US5949181045"] = (ACME_CONID,)
    await acme_idea(s)
    await cycle(s)  # pinned
    rebalancer = book(s)
    plan = await rebalancer.survey(ExecutionMode.PAPER)
    assert only(plan).action == "enter", plan.render()
    intake = ThesisIntake(s.path.settings, worker=s.rig.worker, now=s.clock.now)
    assert not isinstance(await intake.give_isin(1, ACME_ISIN, actor="owner"), str)
    await rebalancer.apply(plan)
    kept = (await state(s)).instrument
    assert (kept.isin, kept.isin_source) == (ACME_ISIN, "given by hand")


async def test_real_money_checks_again_an_isin_paper_took_from_the_reports_alone(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    """IBKR's search may read no ISIN: paper goes on with the only one stated, real money does not,
    not even for an idea that already carries it."""
    s = await started(make, shipped_settings, paper=True)
    s.clock.wall.now = NEW_YORK
    await listed_acme(s)
    await filed(s, "ACME", "USD", **{ACME_ISIN: 12})
    s.broker.isins.clear()
    await acme_idea(s)
    await cycle(s)  # pinned
    thesis_book = book(s)
    before = await state(s)
    found = (await thesis_book.survey(ExecutionMode.PAPER)).isins[1]
    assert isinstance(found, FoundIsin)
    await s.rig.worker.run(
        thesis_repo.give_isin,
        1,
        found.isin,
        source=found.source,
        at=NEW_YORK,
        actor="thesis book",
        seen=before.instrument,
    )
    assert not (await state(s)).instrument.isin_checked
    plan = await thesis_book.survey(ExecutionMode.PAPER)
    assert (plan.isins, "no_isin" in codes(plan)) == ({}, False), plan.render()
    live = await thesis_book.survey(ExecutionMode.LIVE)
    assert "no_isin" in codes(live), live.render()
    assert f"reads no ISIN, so none checks {ACME_ISIN}" in only(live).reason
    # Once the search answers the share by it, real money takes it as checked.
    s.broker.isins[ACME_ISIN] = (ACME_CONID,)
    live = await thesis_book.survey(ExecutionMode.LIVE)
    assert "no_isin" not in codes(live), live.render()
    assert live.isins[1] == FoundIsin(
        ACME_ISIN, "12 filers in the funds' reports to the SEC (2026q3)"
    )


async def test_an_entry_planned_without_an_isin_is_not_made(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    """Whatever the plan says, no share reaches the broker without the number its lots need."""
    s = await started(make, shipped_settings, paper=True)
    s.clock.wall.now = NEW_YORK
    await listed_acme(s)
    await filed(s, "ACME", "USD", **{ACME_ISIN: 12})
    s.broker.isins[ACME_ISIN] = (ACME_CONID,)
    await acme_idea(s)
    await cycle(s)  # pinned
    rebalancer = book(s)
    plan = await rebalancer.survey(ExecutionMode.PAPER)
    plan.isins = {}
    assert await rebalancer.apply(plan) == []
    assert (await state(s)).state is ThesisState.CANDIDATE
    assert (await log(s))[-1].startswith("withheld: no_isin: ACME reaches no broker")


async def test_a_share_of_the_screen_in_tokyo_finds_its_isin_and_is_bought(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings, paper=True)
    s.broker.settle_cash = True
    in_yen(s)
    s.broker.contracts[TOYOTA_CONID] = ("7203", "TSEJ", "JPY")
    s.broker.isins[TOYOTA_ISIN] = (TOYOTA_CONID,)
    yen_rate = reading("IRSTCI01JPM156N", 2.5, on=MONDAY)  # the euro's: the yen keeps its value
    await s.rig.store(repos.upsert_macro, [yen_rate])
    s.clock.wall.now = TOKYO
    await s.rig.reconciled()
    earlier = s.clock.now() - timedelta(hours=1)
    share = ("7203", "TSEJ", "JPY", "JP", "consumer_cyclical", "TOYOTA MOTOR CORP")
    await s.rig.store(lambda store: hold(store, share, at=earlier))
    await filed(s, "7203", "JPY", **{TOYOTA_ISIN: 300})
    intake = ThesisIntake(s.path.settings, worker=s.rig.worker, now=s.clock.now)
    stored = await intake.submit(
        acme_draft(symbol="7203.T", target=1200.0, invalidation=800.0), actor="analyst"
    )
    assert not isinstance(stored, list), stored
    assert (stored.instrument.candidate_key, stored.instrument.isin) == ("abroad:7203.T", None)
    await cycle(s)  # pinned
    quote(s, TOYOTA_CONID, "900")
    await seed_bars(s, TOYOTA_CONID, 900.0, volume=LIQUID)
    plan = await cycle(s)
    assert only(plan).action == "enter", plan.render()
    (buy,) = stock_orders(s, TOYOTA_CONID)
    assert (buy["side"], buy["quantity"]) == ("BUY", 200)
    bought = (await state(s)).instrument
    assert bought.isin == TOYOTA_ISIN
    assert bought.isin_source == "300 filers in the funds' reports to the SEC (2026q3)"


# ── the funding sale (D195) ──


async def test_an_approved_thesis_without_free_cash_is_funded_by_the_reserve_then_entered(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    # A book of 80,000, so no order of the reserve's is above the per-order cap.
    s = await started(make, shipped_settings, capital_share=D(1), cap_base=80000)
    # The reserve deploys the cash while no thesis is open.
    plan = await cycle(s)
    assert plan.decisions == []
    await work(s, 60)
    await idea(s, conviction=Conviction.HIGH)
    plan = await cycle(s)
    funded = only(plan)
    assert funded.action == "fund", plan.render()
    assert funded.funding is not None
    assert funded.funding.raised >= funded.funding.need
    assert (await state(s)).state is ThesisState.APPROVED
    (check,) = await s.rig.store(live_checks, ExecutionMode.SHADOW, as_of=MONDAY)
    assert check.thesis_id == 1  # an idea the reserve funds is checked as one entered is
    sales = [
        i
        for i in await s.rig.store(repo.intents_in_states, list(IntentState))
        if i.intent.reason == "funding"
    ]
    assert sales
    assert {(i.intent.side, i.intent.sleeve) for i in sales} == {(OrderSide.SELL, Sleeve.CORE)}
    told = (await log(s))[-1]
    assert told.startswith("order: the reserve's funding sale: intent ")
    assert all(str(sale.intent.intent_id) in told for sale in sales)
    await work(s, 60)

    async def core_buys() -> int:
        every = await s.rig.store(repo.intents_in_states, list(IntentState))
        return sum(
            1 for i in every if i.intent.sleeve is Sleeve.CORE and i.intent.side is OrderSide.BUY
        )

    before = await core_buys()
    plan = await cycle(s)
    assert only(plan).action == "enter", plan.render()
    # What the thesis took left the reserve's budget: the reserve does not buy it back.
    assert await core_buys() == before


async def test_the_currencies_left_in_the_account_hold_back_none_of_the_simulated_book(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings, capital_share=D(1), cap_base=80000)
    await cycle(s)
    await work(s, 60)
    await idea(s, conviction=Conviction.HIGH)
    thesis_book = book(s)
    alone = only(await thesis_book.survey(ExecutionMode.SHADOW)).funding
    assert alone is not None
    # Six currencies a test of the order path left: the account's, which the book never bought.
    left = ("AUD", "CAD", "CHF", "GBP", "ILS", "SEK")
    s.broker.cash |= {currency: (D(5000), D("0.5")) for currency in left}
    cash = await thesis_book._capital.cash()
    free = await thesis_book._cash.free_currency(ExecutionMode.SHADOW, [], cash)
    assert {free[currency] for currency in left} == {D(0)}
    beside = only(await thesis_book.survey(ExecutionMode.SHADOW)).funding
    assert beside is not None
    assert (beside.need, beside.raised) == (alone.need, alone.raised)


async def test_the_reserve_funds_one_thesis_a_cycle_and_counts_its_working_sales(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await started(make, shipped_settings, capital_share=D(1), cap_base=80000)
    quote(s, EXV1, "45")
    await seed_bars(s, EXV1, 45.0)
    await cycle(s)
    await work(s, 60)
    await idea(s, conviction=Conviction.HIGH)
    await idea(s, symbol="EXV1", conviction=Conviction.HIGH)
    plan = await cycle(s)
    first, second = plan.decisions
    assert first.action == "fund", plan.render()
    assert second.action == "wait", plan.render()
    assert "the reserve funds one thesis a cycle" in second.reason
    # The next cycle, its sales still working, counts their proceeds for the first idea.
    plan = await cycle(s)
    waiting = next(d for d in plan.decisions if d.thesis.thesis_id == first.thesis.thesis_id)
    assert [f.code.value for f in waiting.findings] == ["funding"], plan.render()
    assert "the reserve's funding sale still works" in waiting.reason
