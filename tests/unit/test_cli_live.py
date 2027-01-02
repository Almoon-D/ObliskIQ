"""``obliskiq live start`` and ``obliskiq live evidence``, run in-process (DECISIONS D246).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import io
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from ideas_rig import bought, written_by

from obliskiq.cli.app import EXIT_INVALID, EXIT_OK, run
from obliskiq.config import ObliskConfig
from obliskiq.domain.orders import ExecutionMode, ModeChange
from obliskiq.domain.thesis import ThesisState
from obliskiq.store import open_research_store, open_store
from obliskiq.store import orders as order_repo
from obliskiq.store import theses as thesis_repo
from obliskiq.store.live_store import latest_evidence, live_start, rows_in

MODEL = "gemini-x"


@pytest.fixture(autouse=True)
def _restore_root_logging():
    yield
    logging.getLogger().handlers.clear()


@pytest.fixture
def data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shipped_settings: ObliskConfig, repo_root: Path
) -> Path:
    """A paper account's directory: ten days in paper, an idea of the analyst's held for four."""
    path = tmp_path / "paper"
    monkeypatch.setenv("OBLISK_DATA_DIR", str(path))
    monkeypatch.setenv("OBLISK_CONFIG_DIR", str(repo_root / "config"))
    monkeypatch.setenv("OBLISK_IBKR_PROFILE", "paper")
    now = datetime.now(UTC)
    with open_store(shipped_settings, path) as store:
        order_repo.record_mode_change(
            store,
            ModeChange(
                at=now - timedelta(days=10),
                from_mode=ExecutionMode.SHADOW,
                to_mode=ExecutionMode.PAPER,
                direction="upgrade",
                actor="owner",
                reason="r",
            ),
        )
        at = now - timedelta(days=3)
        written_by(
            store,
            bought(store, mode=ExecutionMode.PAPER, at=at, price="50", quantity="2"),
            MODEL,
            at,
        )
    return path


def _run(*argv: str) -> tuple[int, str]:
    out, err = io.StringIO(), io.StringIO()
    status = run(list(argv), env_file=None, stdout=out, stderr=err)
    return status, out.getvalue() + err.getvalue()


def test_without_confirm_the_start_only_says_what_it_would_do(
    data_dir: Path, tmp_path: Path
) -> None:
    status, out = _run("live", "start", "--to", str(tmp_path / "live"))
    assert status == EXIT_OK
    assert "  orders and fills: 3 rows\n" in out  # the intent, its first event and its fill
    assert "ideas open in the paper account, ended in the live account's store: 1 (T1)" in out
    assert "(NOT enough for real money yet)" in out
    assert "[NOT MET] 40 clean trading days of paper: 0 of 40, 0 clean since" in out
    assert f"the ideas of {MODEL}: held on paper on 4 days" in out
    assert "nothing was created" in out
    assert not (tmp_path / "live").exists()


def test_the_start_builds_the_store_and_a_later_reading_goes_into_it(
    data_dir: Path, tmp_path: Path, shipped_settings: ObliskConfig
) -> None:
    open_research_store(shipped_settings, data_dir).close()
    (data_dir / shipped_settings.paths.manual_incidents).write_text("[]\n", encoding="utf-8")
    target = tmp_path / "live"
    status, out = _run("live", "start", "--to", str(target), "--confirm")
    assert status == EXIT_OK, out
    assert "1 ideas ended" in out
    assert "copied research.db" in out
    assert "copied manual-incidents.yaml" in out
    assert f"OBLISK_DATA_DIR={target.resolve()} and OBLISK_IBKR_PROFILE=live" in out
    with open_store(shipped_settings, target) as live:
        assert live_start(live) is not None
        assert rows_in(live, ["fills", "intents", "mode_audit"]) == 0
        first = latest_evidence(live)
    assert first is not None
    assert len(first.idea_days[MODEL]) == 4
    with open_store(shipped_settings, data_dir) as paper:
        (kept,) = thesis_repo.theses(paper, as_of=datetime.now(UTC).date())
        assert kept.state is ThesisState.ACTIVE

    status, out = _run("live", "evidence", "--to", str(target))
    assert status == EXIT_OK, out
    assert "recorded in" in out
    with open_store(shipped_settings, target) as live:
        assert rows_in(live, ["paper_evidence"]) == 2

    status, out = _run("live", "start", "--to", str(target), "--confirm")
    assert status == EXIT_INVALID
    assert "exists already" in out


def test_the_next_step_towards_real_money_is_told_by_the_gate(
    data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    status, out = _run("promotion", "status")
    assert status == EXIT_OK
    assert "real money has a store of its own: obliskiq live start" in out
    _run("live", "start", "--to", str(tmp_path / "live"), "--confirm")
    monkeypatch.setenv("OBLISK_DATA_DIR", str(tmp_path / "live"))
    monkeypatch.setenv("OBLISK_IBKR_PROFILE", "live")
    status, out = _run("promotion", "status")
    assert status == EXIT_OK
    assert "execution mode shadow; live-small: not met" in out
    assert "[NOT MET] paper: 40 clean trading days of paper" in out
    asked = "5 clean trading days in a row of shadow on the live account"
    assert f"[NOT MET] {asked}: 0 of 5 in a row" in out
    assert "obliskiq mode set <level>" in out
    status, out = _run("mode", "set", "live-small", "--reason", "too soon")
    assert status == EXIT_INVALID
    assert "promotion_gate_not_passed" in out


def test_it_is_refused_from_the_wrong_place(
    data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for action in ("start", "evidence"):
        status, out = _run("live", action, "--to", str(data_dir))
        assert status == EXIT_INVALID
        assert "is the paper account's own directory" in out
    status, out = _run("live", "evidence", "--to", str(tmp_path / "nothing"))
    assert status == EXIT_INVALID
    assert "holds no store" in out
    # A directory whose store is another paper account's is no live account's store.
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "obliskiq.db").touch()
    status, out = _run("live", "evidence", "--to", str(tmp_path / "other"))
    assert status == EXIT_INVALID
    assert "was never started" in out
    monkeypatch.setenv("OBLISK_IBKR_PROFILE", "live")
    status, out = _run("live", "start", "--to", str(tmp_path / "live"), "--confirm")
    assert status == EXIT_INVALID
    assert "run it with the paper account's settings" in out
    assert not (tmp_path / "live").exists()
