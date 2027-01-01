"""The order path a command opens: refused before any credential is read when the profile or
transport says so, started through the account guard, and closed with its store.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
import respx
from fake_broker import ACCOUNT, FakeBroker
from order_rig import terms

from obliskiq.domain.orders import ExecutionMode, IntentRole, Sleeve
from obliskiq.env import Environment
from obliskiq.errors import ExecutionError
from obliskiq.execution.instruments import UniverseDirectory
from obliskiq.execution.intents import new_intent
from obliskiq.execution.runtime import calendar_venues, open_order_path
from obliskiq.ibkr.errors import AccountGuardError
from obliskiq.jurisdiction import load_profile
from obliskiq.store import open_store
from obliskiq.store import orders as repo
from obliskiq.util.timeutil import utc_now


def environment(monkeypatch: pytest.MonkeyPatch, **values: str) -> Environment:
    defaults = {
        "OBLISK_IBKR_PROFILE": "paper",
        "OBLISK_IBKR_ACCOUNT_ID": ACCOUNT,
        "OBLISK_IBKR_TRANSPORT": "gateway",
        "OBLISK_IBKR_GATEWAY_USERNAME": "paper-user",
        "OBLISK_IBKR_GATEWAY_PASSWORD": "paper-pass",
    }
    for name, value in {**defaults, **values}.items():
        if value:
            monkeypatch.setenv(name, value)
        else:
            monkeypatch.delenv(name, raising=False)
    return Environment(_env_file=None)


def test_the_calendars_cover_the_directorys_venues(shipped_settings: Any) -> None:
    directory = UniverseDirectory.from_settings(shipped_settings)
    venues = calendar_venues(shipped_settings, directory)
    assert {"XAMS", "XETR", "XLON", "XNYS"} <= set(venues)  # the skeleton's and the test's
    assert set(venues) <= set(shipped_settings.venues)
    assert list(venues) == sorted(venues)


async def test_the_order_path_opens_over_the_broker_and_closes(
    monkeypatch: pytest.MonkeyPatch,
    shipped_settings: Any,
    fake_transport: Any,
    tmp_path: Path,
    repo_root: Path,
) -> None:
    env = environment(monkeypatch)
    profile = load_profile(repo_root / "config", "es")
    with respx.mock(assert_all_called=False) as router:
        FakeBroker(router)
        async with open_order_path(
            env, shipped_settings, profile, data_dir=tmp_path, transport=fake_transport
        ) as path:
            assert await path.modes.current() is ExecutionMode.SHADOW
            assert path.directory.describe(7089) is not None
            report = await path.flattener.flatten(actor="test")
            assert report.ok
            assert report.lines == ()
    assert fake_transport.closed == 1
    assert (tmp_path / shipped_settings.paths.database).exists()


@pytest.mark.parametrize(
    ("values", "error", "words"),
    [
        ({"OBLISK_IBKR_PROFILE": ""}, ExecutionError, "OBLISK_IBKR_PROFILE is unset"),
        ({"OBLISK_IBKR_PROFILE": "live"}, ExecutionError, "paper"),
        ({"OBLISK_IBKR_ACCOUNT_ID": "U1234567"}, AccountGuardError, "paper account"),
    ],
    ids=["no_profile", "gateway_live", "live_account_under_paper"],
)
async def test_the_order_path_refuses_before_reading_a_credential(
    monkeypatch: pytest.MonkeyPatch,
    shipped_settings: Any,
    tmp_path: Path,
    repo_root: Path,
    values: dict[str, str],
    error: type[Exception],
    words: str,
) -> None:
    env = environment(monkeypatch, **values)
    profile = load_profile(repo_root / "config", "es")
    with pytest.raises(error, match=words):
        async with open_order_path(env, shipped_settings, profile, data_dir=tmp_path):
            pass  # pragma: no cover - refused before it opens


async def test_the_live_account_is_not_opened_on_a_store_of_the_paper_account(
    monkeypatch: pytest.MonkeyPatch,
    shipped_settings: Any,
    fake_transport: Any,
    tmp_path: Path,
    repo_root: Path,
) -> None:
    """DECISIONS D243: refused before anything is asked of IBKR."""
    made = new_intent(
        shipped_settings,
        sleeve=Sleeve.CORE,
        role=IntentRole.ENTRY,
        terms=terms(),
        reason="entry",
        mode=ExecutionMode.PAPER,
        approval_required=False,
        created_at=utc_now(),
        expires_at=utc_now() + timedelta(hours=1),
    )
    with open_store(shipped_settings, tmp_path) as store:
        repo.insert_intent(store, made, coid=str(made.intent_id), at=made.created_at)
    env = environment(monkeypatch, OBLISK_IBKR_PROFILE="live", OBLISK_IBKR_ACCOUNT_ID="U_LIVE_TEST")
    profile = load_profile(repo_root / "config", "es")
    with pytest.raises(ExecutionError, match="paper_store: this store holds 1 orders"):
        async with open_order_path(
            env, shipped_settings, profile, data_dir=tmp_path, transport=fake_transport
        ):
            pass  # pragma: no cover - refused before it opens
    assert fake_transport.closed == 0


@pytest.mark.parametrize(
    ("values", "started", "words"),
    [
        (
            {"OBLISK_IBKR_PROFILE": "live", "OBLISK_IBKR_ACCOUNT_ID": "U_LIVE_TEST"},
            False,
            "not_a_live_store",
        ),
        ({}, True, "live_store: this store was started for the live account"),
    ],
    ids=["live_on_any_store", "paper_on_the_live_store"],
)
async def test_each_account_is_opened_on_its_own_store_only(
    monkeypatch: pytest.MonkeyPatch,
    shipped_settings: Any,
    fake_transport: Any,
    tmp_path: Path,
    repo_root: Path,
    values: dict[str, str],
    started: bool,
    words: str,
) -> None:
    """DECISIONS D246: refused before anything is asked of IBKR."""
    if started:
        with open_store(shipped_settings, tmp_path) as store:
            store.execute(
                "INSERT INTO live_store (singleton, started_at, started_by, version) "
                "VALUES (1, '2027-01-04T18:00:00Z', 'owner', '1')"
            )
    env = environment(monkeypatch, **values)
    profile = load_profile(repo_root / "config", "es")
    with pytest.raises(ExecutionError, match=words):
        async with open_order_path(
            env, shipped_settings, profile, data_dir=tmp_path, transport=fake_transport
        ):
            pass  # pragma: no cover - refused before it opens
    assert fake_transport.closed == 0


async def test_the_order_path_builds_the_transport_the_environment_selects(
    monkeypatch: pytest.MonkeyPatch,
    shipped_settings: Any,
    fake_transport: Any,
    tmp_path: Path,
    repo_root: Path,
) -> None:
    from obliskiq.execution import runtime

    built: list[Path] = []

    def build(env: Any, settings: Any, *, data_dir: Path, login_driver: Any) -> Any:
        built.append(data_dir)
        return fake_transport

    monkeypatch.setattr(runtime, "build_transport", build)
    env = environment(monkeypatch)
    profile = load_profile(repo_root / "config", "es")
    with respx.mock(assert_all_called=False) as router:
        FakeBroker(router)
        async with open_order_path(env, shipped_settings, profile, data_dir=tmp_path):
            pass
    assert built == [tmp_path]


@pytest.mark.parametrize("cross_check", [False, True])
async def test_only_the_service_checks_its_calendars_against_ibkrs_schedule(
    monkeypatch: pytest.MonkeyPatch,
    shipped_settings: Any,
    fake_transport: Any,
    tmp_path: Path,
    repo_root: Path,
    cross_check: bool,
) -> None:
    profile = load_profile(repo_root / "config", "es")
    with respx.mock(assert_all_called=False) as router:
        FakeBroker(router)
        async with open_order_path(
            environment(monkeypatch),
            shipped_settings,
            profile,
            data_dir=tmp_path,
            transport=fake_transport,
            **({"cross_check": True} if cross_check else {}),
        ) as path:
            checks = path.calendars._sources
            assert checks == (() if path.schedule is None else (path.schedule,))
            assert len(checks) == cross_check
            if path.schedule is not None:  # a weekday the venue trades, and one it never does
                trades = path.schedule._is_trading_weekday
                assert trades("XNYS", date(2027, 1, 4))
                assert not trades("XNYS", date(2027, 1, 3))
