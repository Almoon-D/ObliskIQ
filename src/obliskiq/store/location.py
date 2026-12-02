"""Where the store, the env file and the broker keys may live.

Two kinds of place are unsafe for them (``store.unsafe_locations``):

* **A folder a cloud service syncs** (OneDrive, Dropbox, Google Drive, iCloud…). Every secret in
  the env file and every key file is uploaded and kept in the service's version history, and the
  sync client rewrites the database and its write-ahead log while SQLite holds them open.
* **A network or Windows-drive filesystem** (``9p`` is how WSL2 mounts ``C:``; CIFS, NFS, sshfs).
  SQLite's write-ahead log needs shared memory and locks that such filesystems do not honour, and
  the service lock is an ``flock`` that they may ignore: two processes could both run the
  executor.

The filesystem is read from ``/proc/mounts`` (Linux, WSL2 included); where that file does not
exist only the folder names are checked. Profile ``live`` refuses to start with any problem;
profile ``paper`` prints each one and goes on.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from ..config.schema import StoreConfig

#: Where Linux lists its mounts: device, mount point, type, options, dump, pass.
PROC_MOUNTS = Path("/proc/mounts")

#: The octal escapes ``/proc/mounts`` uses in a mount point (``\040`` is a space).
_OCTAL_ESCAPE = re.compile(r"\\([0-7]{3})")

#: The fields of a ``/proc/mounts`` line this module reads: mount point and type.
_MOUNT_FIELDS = 3


@dataclass(frozen=True, slots=True)
class LocationProblem:
    """One file or directory in an unsafe place, and why."""

    what: str
    path: Path
    reason: str

    def line(self) -> str:
        return f"{self.what} ({self.path}) {self.reason}"


def _unescape(field: str) -> str:
    return _OCTAL_ESCAPE.sub(lambda match: chr(int(match.group(1), 8)), field)


def parse_mounts(text: str) -> tuple[tuple[PurePosixPath, str], ...]:
    """Each mount point and its filesystem type, from ``/proc/mounts``' text."""
    mounts: list[tuple[PurePosixPath, str]] = []
    for row in text.splitlines():
        fields = row.split()
        if len(fields) < _MOUNT_FIELDS:
            continue
        mounts.append((PurePosixPath(_unescape(fields[1])), fields[2]))
    return tuple(mounts)


def filesystem_of(path: Path, mounts: Iterable[tuple[PurePosixPath, str]]) -> str | None:
    """The filesystem type of the mount that holds ``path``: the longest mount point above it."""
    target = PurePosixPath(path.as_posix())
    best: tuple[int, str] | None = None
    for point, kind in mounts:
        if target == point or point in target.parents:
            depth = len(point.parts)
            if best is None or depth >= best[0]:
                best = (depth, kind)
    return None if best is None else best[1]


def synced_folder(path: Path, names: Iterable[str]) -> str | None:
    """The first component of ``path`` that names a synced folder, as written in the path."""
    wanted = [name.casefold() for name in names]
    for part in path.parts:
        folded = part.casefold()
        if any(folded == name or folded.startswith(f"{name} ") for name in wanted):
            return part
    return None


def read_mounts(source: Path = PROC_MOUNTS) -> tuple[tuple[PurePosixPath, str], ...]:
    """The mounts of this machine; none where ``/proc/mounts`` cannot be read."""
    try:
        return parse_mounts(source.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return ()


def location_problems(
    places: Mapping[str, Path],
    store: StoreConfig,
    *,
    mounts: Iterable[tuple[PurePosixPath, str]],
) -> tuple[LocationProblem, ...]:
    """Every place in ``places`` (a description → its path) that is synced or on an unsafe
    filesystem, by ``store.unsafe_locations``."""
    unsafe_types = frozenset(store.unsafe_locations.filesystem_types)
    names = store.unsafe_locations.synced_folder_names
    mount_list = tuple(mounts)
    problems: list[LocationProblem] = []
    for what, raw in places.items():
        path = raw.expanduser().resolve(strict=False)
        folder = synced_folder(path, names)
        if folder is not None:
            problems.append(
                LocationProblem(what, path, f"is inside {folder!r}, a folder synced to the cloud")
            )
            continue
        kind = filesystem_of(path, mount_list)
        if kind is not None and kind in unsafe_types:
            problems.append(
                LocationProblem(
                    what,
                    path,
                    f"is on a {kind} filesystem (a network or Windows drive), where the "
                    "database and the service lock are not safe",
                )
            )
    return tuple(problems)
