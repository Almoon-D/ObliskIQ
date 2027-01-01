"""The live account's ladder on a real store (DECISIONS D246): started from a paper account's,
up to live-small, stood down by the store's own failure, and back.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from core_rig import eurusd

from obliskiq.calendars.service import Calendars
from obliskiq.config import ObliskConfig
from obliskiq.domain.orders import ExecutionMode, ReconcileRun, ReconcileStatus
from obliskiq.errors import ModeChangeRefusedError
from obliskiq.execution.modes import Modes, PromotionCheck, forced_shadow_on
from obliskiq.scoreboard.service import Scoreboard
from obliskiq.store import Store, open_database, repos
from obliskiq.store import live_store as live_repo
from obliskiq.store import orders as order_repo
from obliskiq.store import runs as run_repo
from obliskiq.store import session_events as session_repo
from obliskiq.store.live_store import EvidenceItem, LiveStart, PaperEvidence
from obliskiq.store.session_events import SessionEvent
from obliskiq.store.worker import StoreWorker

STARTED = datetime(2026, 9, 25, 16, tzinfo=UTC)  # a Friday
SMALL, SHADOW = ExecutionMode.LIVE_SMALL, ExecutionMode.SHADOW


class Clock:
    def __init__(self, at: datetime) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


def a_clean_day(store: Store, day: date, *, status: str = "ok") -> None:
    at = datetime(day.year, day.month, day.day, 8, tzinfo=UTC)
    run = f"{day.isoformat()}-{status}"
    run_repo.begin_run(
        store, run_id=run, command="cycle:eu", session_date=day, started_at=at, steps=()
    )
    run_repo.finish_run(
        store, run_id=run, finished_at=at, status=status, steps_completed=0, exit_code=0, detail={}
    )
    order_repo.record_reconciliation(
        store, ReconcileRun(at=at, status=ReconcileStatus.GREEN, findings=())
    )
    session_repo.record_session_event(store, SessionEvent(at, "reauthenticated", "the daily reset"))


async def test_from_the_paper_record_to_real_money_down_and_back(
    store: Store,
    shipped_settings: ObliskConfig,
    calendars: Calendars,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capital = shipped_settings.capital.model_copy(update={"cap_base": Decimal(20000)})
    settings = shipped_settings.model_copy(update={"capital": capital})
    target = tmp_path / "live.db"
    passed = PaperEvidence(STARTED, "1", (EvidenceItem("8 weeks of paper", True, "9 weeks"),), {})
    repos.upsert_macro(store, [eurusd(STARTED.date(), 1.10)])
    live_repo.start(
        store,
        target,
        started=LiveStart(STARTED, "owner", "1"),
        evidence=passed,
        busy_timeout_ms=1000,
        synchronous="NORMAL",
    )
    worker = StoreWorker(lambda: open_database(target, busy_timeout_ms=1000, synchronous="NORMAL"))
    clock = Clock(datetime(2026, 9, 28, 20, tzinfo=UTC))
    board = Scoreboard(settings, worker, root=None, calendars=calendars, tax=None, now=clock)
    modes = Modes(worker, settings, profile="live", data_dir=tmp_path, now=clock)

    async def ask(level: ExecutionMode = SMALL) -> PromotionCheck:
        verdict = await board.verdict(await modes.current())
        assert verdict is not None
        assert verdict.target is level
        return PromotionCheck(level, verdict.passed, verdict.summary())

    try:
        # A week of sessions in shadow on the live account.
        for n in range(5):
            check = await ask()
            assert not check.passed
            clock.at = (
                datetime(2026, 9, 28 + n, 20, tzinfo=UTC)
                if n < 3
                else datetime(2026, 10, n - 2, 20, tzinfo=UTC)
            )
            await worker.run(a_clean_day, clock.at.date())
        check = await ask()
        assert check.passed, check.summary
        await modes.upgrade(SMALL, actor="owner", reason="my order", promotion=check)

        # Monday: cycles fail, and the store cannot even record the stand-down.
        clock.at = datetime(2026, 10, 5, 14, tzinfo=UTC)
        await worker.run(a_clean_day, clock.at.date(), status="error")

        def broken(*_: object) -> None:
            raise OSError("disk full")

        with monkeypatch.context() as failing:
            failing.setattr(order_repo, "record_mode_change", broken)
            stood = await modes.stand_down(actor="service", reason="3 cycles failed")
        assert stood.by_file
        assert await modes.current() is SHADOW
        assert forced_shadow_on(tmp_path)

        # The next heartbeat records it; that day is not enough, whoever asks.
        clock.at += timedelta(minutes=5)
        assert await modes.record_forced(actor="service") is not None
        check = await ask()
        assert not check.passed
        with pytest.raises(ModeChangeRefusedError):
            await modes.upgrade(SMALL, actor="owner", reason="now", promotion=check)

        # One clean day later the owner may go back, and the file is gone.
        clock.at = datetime(2026, 10, 6, 20, tzinfo=UTC)
        await worker.run(a_clean_day, clock.at.date())
        check = await ask()
        assert check.passed, check.summary
        await modes.upgrade(SMALL, actor="owner", reason="mended", promotion=check)
        assert await modes.current() is SMALL
        assert not forced_shadow_on(tmp_path)
    finally:
        await worker.aclose()
