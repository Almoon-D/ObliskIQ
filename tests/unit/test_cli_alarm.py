"""``obliskiq alarm status`` and ``obliskiq alarm resume``, in-process over the store.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import io
import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from alarm_rig import SPY

from obliskiq.cli.app import EXIT_OK, run
from obliskiq.config import load_config
from obliskiq.store import market_alarm as repo
from obliskiq.store import open_store
from obliskiq.store.market_alarm import CALM, HOLDING, INDEX, AlarmReading, MarketFall


@pytest.fixture(autouse=True)
def _restore_root_logging() -> Iterator[None]:
    yield
    logging.getLogger().handlers.clear()


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config_dir: Path) -> Path:
    path = tmp_path / "data"
    path.mkdir()
    monkeypatch.setenv("OBLISK_DATA_DIR", str(path))
    monkeypatch.setenv("OBLISK_CONFIG_DIR", str(config_dir))
    return path


@pytest.fixture
def turned_on(config_dir: Path) -> None:
    """The setting as the owner turns it on: one line of ``config/owner.yaml``."""
    owner = config_dir / "owner.yaml"
    before = owner.read_text(encoding="utf-8") if owner.exists() else ""
    owner.write_text(f"{before}\nmarket_alarm: {{enabled: true}}\n", encoding="utf-8")


def _run(*argv: str) -> str:
    out, err = io.StringIO(), io.StringIO()
    assert run(["alarm", *argv], env_file=None, stdout=out, stderr=err) == EXIT_OK, err.getvalue()
    return out.getvalue()


def _fell(config_dir: Path, data_dir: Path) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    looked: Any = AlarmReading(SPY, "S&P 500", INDEX, now, CALM, "its bid of 100 is no sharp fall")
    falls = [
        MarketFall(conid, name, kind, now.date(), now, now + timedelta(hours=3), Decimal("0.08"),
                   f"{name} fell 8.0%")
        for conid, name, kind in ((SPY, "S&P 500", INDEX), (7, "NVDA", HOLDING))
    ]  # fmt: skip
    with open_store(load_config(config_dir).settings, data_dir) as store:
        repo.save_look(store, [looked], falls)


def test_status_of_an_alarm_that_is_off(data_dir: Path) -> None:
    out = _run("status")
    assert "the off-hours alarm is OFF: it watches and holds nothing" in out
    assert "it has not looked yet" in out


def test_status_shows_the_last_look_and_what_is_held(
    data_dir: Path, config_dir: Path, turned_on: None
) -> None:
    assert "it holds nothing now" in _run("status")
    _fell(config_dir, data_dir)
    out = _run("status")
    assert "the off-hours alarm is on" in out
    assert "the market alarm holds new buys until" in out
    assert "holds buys of NVDA" in out
    assert "S&P 500 (index) calm: its bid of 100 is no sharp fall" in out


def test_resume_ends_every_hold_only_when_confirmed(
    data_dir: Path, config_dir: Path, turned_on: None
) -> None:
    _fell(config_dir, data_dir)
    out = _run("resume", "--reason", "it was a split")
    assert "holds buys of NVDA" in out
    assert "nothing was recorded" in out
    assert "holds new buys" in _run("status")
    out = _run("resume", "--reason", "it was a split", "--confirm")
    assert "no longer holds buys for" in out
    assert "S&P 500" in out
    assert "it holds nothing now" in _run("status")
    assert "nothing to end" in _run("resume", "--reason", "again", "--confirm")
    with open_store(load_config(config_dir).settings, data_dir) as store:
        kept = store.execute(
            "SELECT DISTINCT released_by, release_reason FROM market_alarm_falls"
        ).fetchall()
    assert [tuple(row) for row in kept] == [("owner (command line)", "it was a split")]
