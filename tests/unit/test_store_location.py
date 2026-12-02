"""Where the store, the env file and the broker keys may live (``store/location.py``).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import io
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest

from obliskiq.cli import app
from obliskiq.cli.app import EXIT_INVALID, _location_refusal
from obliskiq.env import Environment
from obliskiq.store.location import (
    filesystem_of,
    location_problems,
    parse_mounts,
    read_mounts,
    synced_folder,
)

MOUNTS = (
    "none / ext4 rw,relatime 0 0\n"
    "C:\\134 /mnt/c 9p rw,noatime,aname=drvfs 0 0\n"
    "server:/x /srv/share nfs4 rw 0 0\n"
    "/dev/sdb1 /srv/share/local\\040disk ext4 rw 0 0\n"
    "short\n"
)


def test_mounts_are_parsed_with_their_escapes():
    mounts = parse_mounts(MOUNTS)
    assert (PurePosixPath("/mnt/c"), "9p") in mounts
    assert (PurePosixPath("/srv/share/local disk"), "ext4") in mounts
    assert len(mounts) == 4  # the short line is skipped


def test_the_deepest_mount_decides_the_filesystem():
    mounts = parse_mounts(MOUNTS)
    assert filesystem_of(Path("/mnt/c/Users/me/data"), mounts) == "9p"
    assert filesystem_of(Path("/mnt/c"), mounts) == "9p"
    assert filesystem_of(Path("/srv/share/x"), mounts) == "nfs4"
    assert filesystem_of(Path("/srv/share/local disk/db"), mounts) == "ext4"
    assert filesystem_of(Path("/home/me/data"), mounts) == "ext4"
    assert filesystem_of(Path("/home/me"), ()) is None


@pytest.mark.parametrize(
    ("path", "found"),
    [
        ("/mnt/c/Users/me/OneDrive/ObliskIQ/.env", "OneDrive"),
        ("/mnt/c/Users/me/OneDrive - Personal/x", "OneDrive - Personal"),
        ("/home/me/dropbox/data", "dropbox"),
        ("/Users/me/Google Drive/data", "Google Drive"),
        ("/home/me/OneDriveBackup/data", None),
        ("/home/me/ObliskIQ/data", None),
    ],
)
def test_a_synced_folder_is_named_by_any_component(path, found):
    names = ("OneDrive", "Dropbox", "Google Drive")
    assert synced_folder(Path(path), names) == found


def test_each_unsafe_place_is_reported_once(shipped_settings, tmp_path):
    places = {
        "the data directory": Path("/mnt/c/Users/me/OneDrive/ObliskIQ/data"),
        "the env file": Path("/mnt/c/Users/me/ObliskIQ/.env"),
        "the signing key": tmp_path / "key.pem",
    }
    problems = location_problems(places, shipped_settings.store, mounts=parse_mounts(MOUNTS))
    assert [(p.what, "synced" in p.reason, "9p" in p.reason) for p in problems] == [
        ("the data directory", True, False),
        ("the env file", False, True),
    ]
    assert problems[0].line().startswith("the data directory (/mnt/c/Users/me/OneDrive/")


def test_no_mounts_file_checks_the_names_only(tmp_path):
    assert read_mounts(tmp_path / "missing") == ()
    source = tmp_path / "mounts"
    source.write_text(MOUNTS, encoding="utf-8")
    assert len(read_mounts(source)) == 4


def _loaded(settings, profile: str, data_dir: Path) -> SimpleNamespace:
    env = Environment.model_validate({"OBLISK_IBKR_PROFILE": profile, "OBLISK_DATA_DIR": data_dir})
    return SimpleNamespace(env=env, config=SimpleNamespace(settings=settings))


def test_profile_live_refuses_a_synced_data_directory(shipped_settings, monkeypatch):
    monkeypatch.setattr(app, "read_mounts", lambda: ())
    out = io.StringIO()
    loaded = _loaded(shipped_settings, "live", Path("/home/me/OneDrive/data"))
    assert _location_refusal(loaded, out) == EXIT_INVALID  # type: ignore[arg-type]
    assert out.getvalue().startswith("refused: the data directory")


def test_profile_paper_warns_and_goes_on(shipped_settings, monkeypatch):
    monkeypatch.setattr(app, "read_mounts", lambda: parse_mounts(MOUNTS))
    out = io.StringIO()
    loaded = _loaded(shipped_settings, "paper", Path("/mnt/c/obliskiq"))
    assert _location_refusal(loaded, out) is None  # type: ignore[arg-type]
    text = out.getvalue()
    assert text.startswith("warning: the data directory")
    assert "under profile live this refuses to start" in text


def test_a_safe_place_says_nothing(shipped_settings, monkeypatch, tmp_path):
    monkeypatch.setattr(app, "read_mounts", lambda: ())
    out = io.StringIO()
    loaded = _loaded(shipped_settings, "live", tmp_path)
    assert _location_refusal(loaded, out) is None  # type: ignore[arg-type]
    assert out.getvalue() == ""
