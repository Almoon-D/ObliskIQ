"""A split of a share the bot holds, through the whole service: ten new shares for one, and one
for ten, in the simulated book and at the broker. Read on the old shares it is a crash of nine
tenths, or a target reached in a night; neither may sell, trip a brake or leave a stop behind.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import asyncio
import io
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from service_rig import CURRENCY, EMIM, IBGM, ServiceRig
from thesis_rig import draft

from obliskiq.cli import splits as splits_cli
from obliskiq.cli.app import EXIT_INVALID, EXIT_OK, run
from obliskiq.config import ObliskConfig
from obliskiq.decision.share_guard import ShareGuard
from obliskiq.decision.thesis_intake import ThesisIntake
from obliskiq.domain.enums import AssetClass, InstrumentRole
from obliskiq.domain.instrument import Instrument
from obliskiq.domain.market import Bar
from obliskiq.domain.orders import ExecutionMode, IntentRole, IntentState, ReconcileStatus
from obliskiq.domain.thesis import Thesis, ThesisState
from obliskiq.store import open_database, repos
from obliskiq.store import orders as repo
from obliskiq.store import share_changes as change_repo
from obliskiq.store import theses as thesis_repo

D = Decimal
#: SPPW on Xetra (config/universe.yaml).
SPPW = 355720826
CURRENCY[SPPW] = "EUR"
#: Monday 26 October 2026, 10:00 on Xetra, and the Friday whose close is the last held.
MONDAY = datetime(2026, 10, 26, 9, 0, tzinfo=UTC)
FRIDAY = date(2026, 10, 23)
CLOSES = [45.0] * 25


def quote(s: ServiceRig, last: str) -> None:
    price = D(last)
    spread = price / 2000
    s.broker.quote(SPPW, bid=str(price - spread), ask=str(price + spread), last=last, sigma="15%")


async def store_bars(s: ServiceRig, closes: list[float], last: date) -> None:
    """Closes ending on ``last``, held by the store and served by IBKR."""
    s.broker.bars(SPPW, closes, last=last)  # type: ignore[attr-defined]
    rows = s.broker.history[SPPW]  # type: ignore[attr-defined]
    await s.rig.store(
        repos.upsert_bars,
        [
            Bar(conid=SPPW, session_date=day, open=o, high=h, low=low, close=c,
                volume=10_000_000, source="t")
            for day, o, h, low, c, _ in rows
        ],
    )  # fmt: skip


async def holding(make: Any, shipped_settings: ObliskConfig, *, paper: bool = False) -> ServiceRig:
    """An idea on SPPW bought at about 45, with its target at 60 and its invalidation at 40."""
    book = shipped_settings.thesis.model_copy(update={"capital_share": D("0.10")})
    capital = shipped_settings.capital.model_copy(update={"cap_base": D(100000)})
    settings = shipped_settings.model_copy(update={"thesis": book, "capital": capital})
    s: ServiceRig = await make(settings=settings, paper=paper)
    s.clock.wall.now = MONDAY
    s.broker.trade_clock, s.broker.settle_cash = s.clock.now, True
    for conid in (SPPW, EMIM, IBGM):  # what trades in euros settles in them
        s.broker.hold(conid, "0", "EUR")
    await s.rig.reconciled()
    s.broker.cash = {"EUR": (D(200000), None), "USD": (D(20000), D("0.86"))}
    s.broker.nav = D(250000)
    declared = s.path.settings.universe.pinned(SPPW)
    assert declared is not None
    await s.rig.store(
        repos.upsert_instrument,
        Instrument(
            conid=SPPW,
            symbol=declared.symbol,
            listing_exchange=declared.listing_exchange,
            currency=declared.currency,
            asset_class=AssetClass.ETF,
            domicile=None,
            ucits=None,
            kid_status=None,
            share_class=None,
            lot_size=None,
            option_exchange=None,
            history_exchange=None,
            roles=frozenset({InstrumentRole.DATA}),
            superseded_by=None,
            created_at=MONDAY - timedelta(days=90),
            superseded_at=None,
        ),
    )
    await store_bars(s, CLOSES, FRIDAY)
    quote(s, "45")
    intake = ThesisIntake(s.path.settings, worker=s.rig.worker, now=s.clock.now)
    stored = await intake.submit(
        draft(symbol="SPPW", target=D(60), invalidation=D(40)), actor="test"
    )
    assert not isinstance(stored, list), stored
    assert (await decide(s)).action == "enter"
    if paper:
        await work(s, 10)
        s.clock.wall.now += timedelta(seconds=30)
        s.fill_working()
    await work(s)
    assert (await decide(s)).action == "hold"
    return s


async def work(s: ServiceRig, minutes: int = 30) -> None:
    """Heartbeats for ``minutes``."""
    for _ in range(minutes // 5):
        s.clock.wall.now += timedelta(minutes=5, seconds=1)
        await s.service.jobs.heartbeat()


async def decide(s: ServiceRig) -> Any:
    """A decision cycle, and what it decided on the idea."""
    result = await s.service.jobs.cycle("test", s.clock.now().date())
    assert result.theses is not None
    (decision,) = result.theses.decisions
    return decision


async def idea(s: ServiceRig) -> Thesis:
    found = await s.rig.store(thesis_repo.get_thesis, 1)
    assert found is not None
    return found  # type: ignore[no-any-return]


async def exits(s: ServiceRig) -> list[Any]:
    every = await s.rig.store(repo.intents_in_states, list(IntentState))
    return [i.intent for i in every if i.intent.conid == SPPW and i.intent.role is IntentRole.EXIT]


async def tuesday(s: ServiceRig, factor: Decimal, *, restated: bool) -> None:
    """The next morning: Monday closed at 45 on the old shares, and the price opens at ``factor``
    of it; ``restated``: IBKR serves the closes on the new shares already."""
    await store_bars(s, [*CLOSES, 45.0], MONDAY.date())
    s.clock.wall.now = MONDAY + timedelta(days=1)
    quote(s, str(45 * factor))
    if restated:
        restate(s, factor)


def restate(s: ServiceRig, factor: Decimal) -> None:
    closes = [close * float(factor) for close in (*CLOSES, 45.0)]
    s.broker.bars(SPPW, closes, last=MONDAY.date())  # type: ignore[attr-defined]


async def test_ten_for_one_sells_nothing_and_the_idea_goes_on(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await holding(make, shipped_settings)
    bought = (await decide(s)).held
    await tuesday(s, D("0.1"), restated=False)

    # IBKR has not restated its closes: 4.5 beside a close of 45, and a stop at 40.
    await work(s, 10)
    held = await decide(s)
    assert held.action == "hold"
    assert "may have split" in held.reason
    assert await exits(s) == []
    (told,) = s.notifier.heard("ObliskIQ alert: shares.doubt")
    assert told is not None
    assert told.subject.endswith("Un precio ha dado un salto y puede ser un split")
    assert "SPPW" in told.body

    # It does: the holding, the levels and the stop are on the new shares.
    restate(s, D("0.1"))
    await work(s, 10)
    held = await decide(s)
    assert (held.action, held.held) == ("hold", bought * 10)
    now = await idea(s)
    assert (now.state, now.target, now.invalidation) == (ThesisState.ACTIVE, D(6), D(4))
    assert await exits(s) == []
    (told,) = s.notifier.heard("ObliskIQ alert: shares.split")
    assert told is not None
    assert "10 acciones por cada 1 de antes" in told.body
    assert (await s.path.modes.current()) is ExecutionMode.SHADOW
    assert s.notifier.alerts("breaker.hard_tripped") == []
    assert s.notifier.alerts("breaker.frozen") == []

    # A real fall below the invalidation, on the new shares, still sells: all of them.
    s.broker.day_bar(SPPW, s.clock.now().date(), low=3.9, high=4.5)  # type: ignore[attr-defined]
    quote(s, "3.95")
    sold = await decide(s)
    assert (sold.action, sold.reason, sold.quantity) == ("exit", "invalidation", bought * 10)
    await work(s)
    assert (await decide(s)).action == "close"
    (graded,) = await s.rig.store(thesis_repo.grades, as_of=s.clock.now().date())
    # The loss is the fall from 4.5 to 3.95, about an eighth, not nine tenths.
    assert D("-0.2") < graded.payoff < D(0)


async def test_one_for_ten_is_no_target_reached(make: Any, shipped_settings: ObliskConfig) -> None:
    s = await holding(make, shipped_settings)
    bought = (await decide(s)).held
    await tuesday(s, D(10), restated=False)
    await work(s, 10)
    assert (await decide(s)).action == "hold"
    assert await exits(s) == []
    restate(s, D(10))
    await work(s, 10)
    held = await decide(s)
    assert held.action == "hold"
    assert held.held == bought // 10  # the fraction is paid in cash
    now = await idea(s)
    assert (now.target, now.invalidation) == (D(600), D(400))
    assert await exits(s) == []
    (told,) = s.notifier.heard("ObliskIQ alert: shares.split")
    assert told is not None
    assert told.subject.endswith("Una acción se ha agrupado (split inverso)")


def stops(s: ServiceRig) -> list[Any]:
    return [
        o
        for o in s.broker.live()
        if o.conid == SPPW and o.side == "SELL" and o.order_type == "STOP_LIMIT"
    ]


async def test_at_the_broker_the_stop_follows_the_new_shares(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await holding(make, shipped_settings, paper=True)
    (old,) = stops(s)
    bought = s.broker.positions[SPPW][0]
    assert (old.quantity, old.aux_price) == (bought, D(40))
    await tuesday(s, D("0.1"), restated=False)
    # IBKR cancels a resting stop at the split and hands over the new shares.
    old.status = "Cancelled"
    s.broker.positions[SPPW] = (bought * 10, "EUR")
    await work(s, 10)
    assert stops(s) == []  # none on the old shares: at 40 it would sell at once
    assert await exits(s) == []

    restate(s, D("0.1"))
    await work(s, 10)
    (new,) = stops(s)
    assert (new.quantity, new.aux_price) == (bought * 10, D(4))
    latest = await s.rig.store(repo.latest_reconciliation)
    assert latest is not None
    assert latest.status is ReconcileStatus.GREEN
    held = await decide(s)
    assert (held.action, held.held) == ("hold", bought * 10)


async def test_a_stop_ibkr_kept_on_the_old_shares_is_replaced(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    s = await holding(make, shipped_settings, paper=True)
    (old,) = stops(s)
    bought = s.broker.positions[SPPW][0]
    await tuesday(s, D("0.1"), restated=True)
    s.broker.positions[SPPW] = (bought * 10, "EUR")
    await work(s, 10)
    assert old.status == "Cancelled"
    (new,) = stops(s)
    assert (new.quantity, new.aux_price) == (bought * 10, D(4))
    assert await exits(s) == []


async def test_a_guard_that_fails_stops_neither_the_heartbeat_nor_the_cycle(
    make: Any, shipped_settings: ObliskConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = await holding(make, shipped_settings)

    async def fails(_: ShareGuard) -> None:
        raise OSError("no quotes")

    monkeypatch.setattr(ShareGuard, "look", fails)
    await work(s, 5)
    assert (await decide(s)).action == "hold"
    assert s.service.jobs.last_heartbeat == s.clock.now()


def commands(
    s: ServiceRig, settings: ObliskConfig, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> Callable[..., Awaitable[tuple[int, str]]]:
    """``obliskiq splits …`` over the service's own store."""
    config = settings.store
    monkeypatch.setenv("OBLISK_DATA_DIR", str(data_dir))
    monkeypatch.setattr(
        splits_cli,
        "open_store",
        lambda _settings, _dir: open_database(
            s.rig.db_path, busy_timeout_ms=config.busy_timeout_ms, synchronous=config.synchronous
        ),
    )

    async def command(*argv: str) -> tuple[int, str]:
        out = io.StringIO()
        status = await asyncio.to_thread(
            run, ["splits", *argv], env_file=None, stdout=out, stderr=out
        )
        return status, out.getvalue()

    return command


async def test_the_owner_settles_what_the_bot_cannot_tell(
    make: Any, shipped_settings: ObliskConfig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    s = await holding(make, shipped_settings)
    command = commands(s, shipped_settings, monkeypatch, tmp_path)
    assert await command("list") == (EXIT_OK, "no split recorded and no share left alone\n")
    status, said = await command("settle", str(SPPW), "8:7", "--confirm")
    assert status == EXIT_INVALID
    assert "nothing waits for the owner's word" in said
    status, said = await command("settle", "999999", "8:7", "--confirm")
    assert (status, "nothing says where conid 999999 trades" in said) == (EXIT_INVALID, True)

    # A figure of no split the bot knows: it asks, and holds.
    await tuesday(s, D("0.63"), restated=True)
    await work(s, 10)
    assert (await decide(s)).action == "hold"
    (told,) = s.notifier.heard("ObliskIQ alert: shares.doubt")
    assert told is not None
    assert told.subject.endswith("IBKR ha rehecho los precios pasados de un valor")
    status, said = await command("list")
    assert "is left alone (waits for you)" in said
    status, said = await command("settle", str(SPPW), "8:5")
    assert "nothing was recorded" in said
    assert "no split the bot knows" in said
    status, said = await command("settle", str(SPPW), "8:5", "--confirm")
    assert (status, "8 new for 5 old" in said) == (EXIT_OK, True)
    status, said = await command("list")
    assert "8 new for 5 old, after the session of 2026-10-26" in said
    assert "left alone" not in said
    assert (await idea(s)).invalidation == D(25)
    assert (await decide(s)).action == "hold"

    assert await s.rig.store(change_repo.open_doubts) == {}
    with pytest.raises(SystemExit):
        await command("settle", str(SPPW), "8-5")


async def test_the_owner_says_the_shares_are_the_same(
    make: Any, shipped_settings: ObliskConfig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """IBKR restated the history by a figure of no split, for something that changed no share: the
    idea keeps its levels, and the figure asks nothing again."""
    s = await holding(make, shipped_settings)
    command = commands(s, shipped_settings, monkeypatch, tmp_path)
    await tuesday(s, D("0.93"), restated=True)
    await work(s, 10)
    assert "is left alone (waits for you)" in (await command("list"))[1]
    status, said = await command("settle", str(SPPW), "same", "--confirm")
    assert (status, "the same shares as before" in said) == (EXIT_OK, True)
    await work(s, 30)
    assert await command("list") == (EXIT_OK, "no split recorded and no share left alone\n")
    now = await idea(s)
    assert (now.target, now.invalidation) == (D(60), D(40))
    assert (await decide(s)).action == "hold"
