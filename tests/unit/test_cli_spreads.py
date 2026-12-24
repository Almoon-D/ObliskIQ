"""``obliskiq capital spreads``: what each instrument's quote shows, as the cost gate reads it, over
a session faked at its reader (DECISIONS D224).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import asyncio
import io
import logging
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from obliskiq.calendars.service import Calendars
from obliskiq.cli import collect as collect_cli
from obliskiq.cli import spreads as spreads_cli
from obliskiq.cli.app import EXIT_INVALID, EXIT_NO_CREDENTIALS, EXIT_OK, run
from obliskiq.config import ObliskConfig
from obliskiq.domain.enums import MarketDataStatus
from obliskiq.domain.orders import QuoteEvidence
from obliskiq.errors import ObliskError
from obliskiq.execution.account import QuoteRead
from obliskiq.execution.instruments import UniverseDirectory

D = Decimal
SPPW, FCX, ALB = 355720826, 7089, 4347
#: Monday 26 October 2026, 10:00 UTC: Xetra trades, New York does not.
NOW = datetime(2026, 10, 26, 10, 0, tzinfo=UTC)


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


def command(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    status = run(["capital", "spreads", *argv], env_file=None, stdout=out, stderr=out)
    return status, out.getvalue()


class Reader:
    """Every instrument quoted 0.2 % wide, except one that cannot be read."""

    async def quote(self, conid: int, *, option: bool) -> QuoteRead:
        assert not option
        if conid == ALB:
            raise ObliskError("no answer")
        evidence = QuoteEvidence(
            conid=conid,
            status=MarketDataStatus.REALTIME,
            delay_seconds=0,
            observed_at=NOW,
            bid=D("49.95"),
            ask=D("50.05"),
        )
        return QuoteRead(evidence, sigma=None, halted=False)


@pytest.fixture
def session(
    data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    shipped_settings: ObliskConfig,
    calendars: Calendars,
) -> None:
    path = SimpleNamespace(
        reader=Reader(),
        directory=UniverseDirectory.from_settings(shipped_settings),
        calendars=calendars,
    )

    def with_path(loaded: Any, read: Any) -> Any:
        return asyncio.run(read(path))

    monkeypatch.setattr("obliskiq.cli.app._broker_refusal", lambda _env, _out: None)
    monkeypatch.setattr(collect_cli, "_with_collection_path", with_path)
    monkeypatch.setattr(spreads_cli, "utc_now", lambda: NOW)


@pytest.mark.usefixtures("session")
def test_it_shows_each_spread_or_why_the_assumption_stands() -> None:
    status, said = command("sppw", "FCX", "ALB")
    assert status == EXIT_OK, said
    lines = said.splitlines()
    assert lines[0] == "  ALB (NYSE): it could not be read: no answer"
    assert lines[1].startswith("  FCX (NYSE): its spread is assumed: its quote was read while XNYS")
    assert lines[2] == "  SPPW (IBIS2): its spread is 0.20%: real-time quote"
    assert lines[3].startswith("1 of 3 show a spread the cost gate uses")


@pytest.mark.usefixtures("session")
def test_it_reads_every_tradable_instrument_when_none_is_named(
    shipped_settings: ObliskConfig,
) -> None:
    status, said = command()
    known = UniverseDirectory.from_settings(shipped_settings).instruments()
    assert status == EXIT_OK
    assert len(said.splitlines()) == len(known) + 1


@pytest.mark.usefixtures("session")
def test_a_symbol_nobody_describes_is_named_and_nothing_is_read() -> None:
    status, said = command("SPPW", "NOPE")
    assert status == EXIT_INVALID
    assert "spreads stopped: not a tradable instrument of the universe: NOPE" in said


def test_it_needs_credentials(data_dir: Path) -> None:
    status, _ = command()
    assert status == EXIT_NO_CREDENTIALS
