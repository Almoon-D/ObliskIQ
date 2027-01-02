"""``deploy/update.sh``, ``backup.sh`` and ``restore.sh`` against stub docker, systemctl, rclone and
curl: an update that is healthy stays, one that is not (or that loses the kill switch's state) is
rolled back to the previous tag with the store restored and the owner alerted; a backup is checked,
compressed, pushed off the machine or to another disk and pruned; a step that fails leaves no
archive and alerts; a restore puts the store back whole or touches nothing.

The stubs keep their state in files: which tags start unhealthy, the kill switch the running
container reports, and every call made. ``sqlite3`` and ``zstd`` are stand-ins over Python's own
``sqlite3`` and ``compression.zstd``, so the tests need neither binary on the machine.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import os
import sqlite3
import stat
import subprocess
import sys
from compression import zstd
from contextlib import closing
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"

DOCKER = r"""#!/usr/bin/env bash
# docker: pull, exec and run, answering from the stub's state files.
echo "docker $*" >> "$STUB/calls"
tag=$(sed -n 's/^OBLISK_IMAGE_TAG=//p' "$OBLISK_ETC/image.env")
case "$1" in
  pull) [ -e "$STUB/pull_fails" ] && exit 1; exit 0 ;;
  exec)
    shift 2
    case "$*" in
      "obliskiq health --since"*) grep -qx "$tag" "$STUB/bad_tags" 2>/dev/null && exit 1; exit 0 ;;
      "obliskiq status") exit 0 ;;
      "obliskiq kill status")
        [ -e "$STUB/down" ] && exit 1
        if [ -e "$STUB/kill_after" ] && [ "$tag" != "$(cat "$STUB/first_tag")" ]; then
          cat "$STUB/kill_after"
        else
          cat "$STUB/kill"
        fi
        exit 0 ;;
    esac ;;
  run) [ -e "$STUB/run_fails" ] && exit 1; cat "$STUB/kill"; exit 0 ;;
esac
exit 0
"""

SYSTEMCTL = r"""#!/usr/bin/env bash
# systemctl: a start of a new tag runs that tag's "migration" on the store.
echo "systemctl $*" >> "$STUB/calls"
tag=$(sed -n 's/^OBLISK_IMAGE_TAG=//p' "$OBLISK_ETC/image.env")
if [ "$1" = start ] && [ "$tag" != "$(cat "$STUB/first_tag")" ]; then
  "$SQLITE3" "$OBLISK_DATA/obliskiq.db" "CREATE TABLE IF NOT EXISTS migrated_by_new (x);"
  [ -e "$STUB/start_fails" ] && exit 1
  # The updater is signalled while the new version is coming up.
  [ -e "$STUB/hangup_on_start" ] && kill -HUP "$PPID"
fi
[ "$1" = start ] && [ -e "$STUB/nothing_starts" ] && exit 1
[ "$1" = stop ] && [ -e "$STUB/stop_fails" ] && exit 1
exit 0
"""

RECORDER = r"""#!/usr/bin/env bash
echo "$(basename "$0") $*" >> "$STUB/calls"
[ -e "$STUB/$(basename "$0")_fails" ] && exit 1
exit 0
"""

RCLONE = r"""#!/usr/bin/env bash
# rclone copy FILE TARGET: recorded, and really copied when the target is a folder.
echo "rclone $*" >> "$STUB/calls"
[ -e "$STUB/rclone_fails" ] && exit 1
case "$3" in /*) cp "$2" "$3/" ;; esac
"""

STAT = r"""#!/usr/bin/env bash
# stat -c %d PATH: the USB stick's folder is on another disk only while it is mounted.
path=${!#}
[ -e "$path" ] || exit 1
[ "$path" = "$STUB/usb" ] && [ -e "$STUB/mounted" ] && { echo 99; exit 0; }
echo 1
"""

MOUNT = r"""#!/usr/bin/env bash
# mount and umount of the USB stick, which can be mounted only while it is plugged in.
name=$(basename "$0")
echo "$name $*" >> "$STUB/calls"
[ -e "$STUB/${name}_fails" ] && exit 1
if [ "$name" = umount ]; then rm "$STUB/mounted"; exit; fi
[ -e "$STUB/plugged" ] && touch "$STUB/mounted"
"""

SQLITE3 = r"""#!{python}
# sqlite3 stand-in: `.backup 'dest'`, PRAGMA integrity_check and plain SQL.
import os, sqlite3, sys
db, command = sys.argv[1], sys.argv[2]
if command.startswith(".backup") and os.path.exists(os.path.join(os.environ["STUB"], "no_copy")):
    sys.exit("Error: cannot open the destination")
if command.startswith(".backup") and os.path.exists(os.path.join(os.environ["STUB"], "no_file")):
    sys.exit(0)
if os.path.exists(os.path.join(os.environ["STUB"], "corrupt")) and "integrity" in command:
    print("*** in database main *** page 3 is never used")
    sys.exit(0)
connection = sqlite3.connect(db)
if command.startswith(".backup"):
    target = sqlite3.connect(command.split(None, 1)[1].strip("'"))
    connection.backup(target)
    target.close()
else:
    for row in connection.execute(command):
        print("|".join(str(value) for value in row))
    connection.commit()
connection.close()
"""

ZSTD = r"""#!{python}
# zstd stand-in: `-q -T0 -o FILE` compresses stdin; `-q -d -c FILE` decompresses to stdout.
import os, sys
from compression import zstd
args = sys.argv[1:]
if os.path.exists(os.path.join(os.environ["STUB"], "disk_full")) and "-o" in args:
    open(args[args.index("-o") + 1], "wb").write(b"half")
    sys.exit("zstd: error 70 : No space left on device")
if "-d" in args:
    sys.stdout.buffer.write(zstd.decompress(open(args[-1], "rb").read()))
else:
    open(args[args.index("-o") + 1], "wb").write(zstd.compress(sys.stdin.buffer.read()))
"""


def _write(path: Path, text: str, *, executable: bool = False) -> None:
    path.write_text(text, encoding="utf-8")
    if executable:
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class Machine:
    """A machine's directories and the stubs, with the release 0.27.0 running."""

    def __init__(self, root: Path) -> None:
        self.etc = root / "etc"
        self.data = root / "data"
        self.backups = root / "backups"
        self.stub = root / "stub"
        self.bin = root / "bin"
        self.work = root / "work"
        for folder in (self.etc / "owner", self.data, self.stub, self.bin, self.work):
            folder.mkdir(parents=True)
        _write(
            self.etc / "image.env",
            "OBLISK_IMAGE=ghcr.io/almoon-d/obliskiq\nOBLISK_IMAGE_TAG=0.27.0\n",
        )
        _write(
            self.etc / "obliskiq.env",
            "TELEGRAM_BOT_TOKEN=1:t\nTELEGRAM_CHAT_ID=42\nOBLISK_BACKUP_REMOTE=b2:obliskiq\n",
        )
        _write(self.etc / "owner" / "owner.yaml", "core:\n  variant: D50\n")
        _write(self.stub / "first_tag", "0.27.0")
        _write(self.stub / "kill", "kill switch OFF\n")
        _write(self.stub / "calls", "")
        _write(self.data / "PAUSED", '{"actor": "owner"}\n')
        with closing(sqlite3.connect(self.data / "obliskiq.db")) as db:
            db.execute("CREATE TABLE book (conid INTEGER)")
            db.execute("INSERT INTO book VALUES (163606916)")
            db.commit()
        python = sys.executable
        _write(self.bin / "docker", DOCKER, executable=True)
        _write(self.bin / "systemctl", SYSTEMCTL, executable=True)
        _write(self.bin / "rclone", RCLONE, executable=True)
        _write(self.bin / "stat", STAT, executable=True)
        _write(self.bin / "mount", MOUNT, executable=True)
        _write(self.bin / "umount", MOUNT, executable=True)
        _write(self.bin / "curl", RECORDER, executable=True)
        _write(self.bin / "logger", RECORDER, executable=True)
        _write(self.bin / "sqlite3", SQLITE3.replace("{python}", python), executable=True)
        _write(self.bin / "zstd", ZSTD.replace("{python}", python), executable=True)

    def env(self) -> dict[str, str]:
        return {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "STUB": str(self.stub),
            "OBLISK_ETC": str(self.etc),
            "OBLISK_DATA": str(self.data),
            "OBLISK_BACKUP_DIR": str(self.backups),
            "OBLISK_UID": str(os.getuid()),
            "OBLISK_UPDATE_TIMEOUT": "1",
            "OBLISK_UPDATE_POLL": "0",
            "SQLITE3": str(self.bin / "sqlite3"),
            "ZSTD": str(self.bin / "zstd"),
            "HOME": str(self.stub),
            "TMPDIR": str(self.work),
        }

    def usb(self, state: str) -> Path:
        """A USB stick's mount point as the backup's target: ``absent``, ``plugged`` in or
        ``mounted`` already."""
        folder = self.stub / "usb"
        folder.mkdir()
        _write(self.stub / state, "")
        _write(
            self.etc / "obliskiq.env",
            f"TELEGRAM_BOT_TOKEN=1:t\nTELEGRAM_CHAT_ID=42\nOBLISK_BACKUP_REMOTE={folder}\n",
        )
        return folder

    def run(self, script: str, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(DEPLOY / script), *args],
            env=self.env(),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def tag(self) -> str:
        text = (self.etc / "image.env").read_text(encoding="utf-8")
        return text.split("OBLISK_IMAGE_TAG=")[1].strip()

    def calls(self) -> list[str]:
        return (self.stub / "calls").read_text(encoding="utf-8").splitlines()

    def alert(self) -> tuple[str, str]:
        """The one alert the machine raised: its record in the journal, and what Telegram got."""
        (record,) = [c for c in self.calls() if c.startswith("logger")]
        (sent,) = [c for c in self.calls() if c.startswith("curl")]
        return record, sent.split(" text=")[1].split(" https://")[0]

    def tables(self) -> set[str]:
        with closing(sqlite3.connect(self.data / "obliskiq.db")) as db:
            return {row[0] for row in db.execute("SELECT name FROM sqlite_master")}


@pytest.fixture
def machine(tmp_path: Path) -> Machine:
    return Machine(tmp_path)


# ── update.sh ──


def test_a_healthy_update_stays(machine: Machine) -> None:
    done = machine.run("update.sh", "v0.28.0")
    assert done.returncode == 0, done.stderr
    assert machine.tag() == "0.28.0"
    calls = machine.calls()
    assert calls[0] == "docker pull ghcr.io/almoon-d/obliskiq:0.28.0"
    assert "systemctl stop obliskiq.service obliskiq-cockpit.service" in calls
    assert "systemctl start obliskiq.service obliskiq-cockpit.service" in calls
    assert any(c.startswith("docker exec obliskiq obliskiq health --since") for c in calls)
    assert len(list(machine.backups.glob("obliskiq-*.tar.zst"))) == 1
    assert "migrated_by_new" in machine.tables()
    assert not any(c.startswith("curl") for c in calls)
    assert not any(c.startswith("rclone") for c in calls)  # the update's backup stays local


def test_an_unhealthy_update_is_rolled_back_with_the_store_restored(machine: Machine) -> None:
    _write(machine.stub / "bad_tags", "0.28.0\n")
    done = machine.run("update.sh", "0.28.0")
    assert done.returncode == 1
    assert machine.tag() == "0.27.0"
    assert machine.tables() == {"book"}  # the new version's migration is undone
    calls = machine.calls()
    assert calls.count("systemctl stop obliskiq.service obliskiq-cockpit.service") == 2
    assert calls.count("systemctl start obliskiq.service obliskiq-cockpit.service") == 2
    alert, told = machine.alert()
    assert "update to 0.28.0 failed (no fresh, healthy heartbeat within 1 s)" in alert
    assert "rolled back to 0.27.0" in alert
    assert told == (
        "⚠️ La versión 0.28.0 no ha funcionado. El bot ha vuelto a la 0.27.0 y está en marcha."
    )
    assert (machine.data / "PAUSED").exists()


def test_a_new_version_that_does_not_start_is_rolled_back(machine: Machine) -> None:
    """A unit that fails to start must not leave the machine on the new tag with nothing running
    and nobody told (docs/AUDIT.md, 3)."""
    _write(machine.stub / "start_fails", "")
    done = machine.run("update.sh", "0.28.0")
    assert done.returncode == 1
    assert machine.tag() == "0.27.0"
    assert machine.tables() == {"book"}
    calls = machine.calls()
    assert [c for c in calls if c.startswith("systemctl")][-1].startswith("systemctl start ")
    alert, told = machine.alert()
    assert "update to 0.28.0 failed (the units did not start)" in alert
    assert "rolled back to 0.27.0, which started" in alert
    assert told.startswith("⚠️ La versión 0.28.0 no ha funcionado.")


def test_a_rollback_that_cannot_start_the_bot_says_it_is_stopped(machine: Machine) -> None:
    _write(machine.stub / "bad_tags", "0.28.0\n")
    _write(machine.stub / "nothing_starts", "")
    done = machine.run("update.sh", "0.28.0")
    assert done.returncode == 1
    alert, told = machine.alert()
    assert "rolled back to 0.27.0, which could NOT be started" in alert
    assert told.startswith("🚨 La versión 0.28.0 no ha funcionado y el bot está PARADO.")


def test_units_that_do_not_stop_leave_the_previous_version_running(machine: Machine) -> None:
    _write(machine.stub / "stop_fails", "")
    done = machine.run("update.sh", "0.28.0")
    assert done.returncode == 1
    assert machine.tag() == "0.27.0"
    assert machine.tables() == {"book"}
    calls = machine.calls()
    assert [c for c in calls if c.startswith("systemctl")][-1].startswith("systemctl start ")
    alert, told = machine.alert()
    assert "update to 0.28.0 failed (the units did not stop)" in alert
    assert "está en marcha" in told


def test_an_interrupted_update_is_rolled_back(machine: Machine) -> None:
    """A closed terminal while the new version comes up: the updater is the only thing that would
    have judged its health, so it goes back and says so."""
    _write(machine.stub / "hangup_on_start", "")
    done = machine.run("update.sh", "0.28.0")
    assert done.returncode == 1
    assert machine.tag() == "0.27.0"
    assert machine.tables() == {"book"}
    alert, told = machine.alert()
    assert "interrupted before the new version proved healthy" in alert
    assert "rolled back to 0.27.0" in alert
    assert "está en marcha" in told


def test_an_update_that_loses_the_kill_switch_is_rolled_back(machine: Machine) -> None:
    _write(machine.stub / "kill", "kill switch ON\n")
    _write(machine.stub / "kill_after", "kill switch OFF\n")
    done = machine.run("update.sh", "0.28.0")
    assert done.returncode == 1
    assert machine.tag() == "0.27.0"
    alert, told = machine.alert()
    assert "the kill switch was 'kill switch ON' and is 'kill switch OFF'" in alert
    assert "está en marcha" in told


def test_the_kill_switch_is_read_from_a_stopped_service_too(machine: Machine) -> None:
    _write(machine.stub / "down", "")
    _write(machine.stub / "bad_tags", "0.28.0\n")
    done = machine.run("update.sh", "0.28.0")
    assert done.returncode == 1
    assert any(
        c.startswith("docker run --rm") and c.endswith("kill status") for c in machine.calls()
    )


def test_a_kill_switch_that_cannot_be_read_refuses_the_update(machine: Machine) -> None:
    _write(machine.stub / "down", "")
    _write(machine.stub / "run_fails", "")
    done = machine.run("update.sh", "0.28.0")
    assert done.returncode == 1
    assert machine.tag() == "0.27.0"
    assert not any(c.startswith("systemctl") for c in machine.calls())
    assert any("kill switch's state cannot be read" in c for c in machine.calls())


def test_a_tag_that_cannot_be_pulled_changes_nothing(machine: Machine) -> None:
    _write(machine.stub / "pull_fails", "")
    done = machine.run("update.sh", "0.28.0")
    assert done.returncode == 1
    assert machine.tag() == "0.27.0"
    assert not any(c.startswith("systemctl") for c in machine.calls())
    alert, told = machine.alert()
    assert "could not be pulled; still on 0.27.0" in alert
    assert told == "⚠️ No se ha podido descargar la versión 0.28.0. El bot sigue con la 0.27.0."


def test_a_failed_backup_refuses_the_update(machine: Machine) -> None:
    _write(machine.stub / "corrupt", "")
    done = machine.run("update.sh", "0.28.0")
    assert done.returncode == 1
    assert machine.tag() == "0.27.0"
    assert not any(c.startswith("systemctl") for c in machine.calls())


def test_the_running_tag_is_not_updated_again(machine: Machine) -> None:
    done = machine.run("update.sh", "0.27.0")
    assert done.returncode == 0
    assert "already on 0.27.0" in done.stderr
    assert machine.calls() == []


def test_an_update_needs_an_installed_machine(machine: Machine) -> None:
    (machine.etc / "image.env").unlink()
    assert machine.run("update.sh", "0.28.0").returncode == 2
    _write(machine.etc / "image.env", "nothing\n")
    assert machine.run("update.sh", "0.28.0").returncode == 2


# ── backup.sh and restore.sh ──


def test_a_backup_is_checked_compressed_pushed_and_pruned(machine: Machine) -> None:
    machine.backups.mkdir()
    for n in range(16):
        old = machine.backups / f"obliskiq-2026010{n:02d}T000000Z.tar.zst"
        old.write_bytes(b"")
        os.utime(old, (n, n))
    done = machine.run("backup.sh")
    assert done.returncode == 0, done.stderr
    archive = Path(done.stdout.strip())
    assert archive.exists()
    assert stat.S_IMODE(archive.stat().st_mode) == 0o600
    assert f"rclone copy {archive} b2:obliskiq" in machine.calls()
    assert len(list(machine.backups.glob("obliskiq-*.tar.zst"))) == 14


def test_a_backup_without_an_off_machine_target_alerts(machine: Machine) -> None:
    _write(machine.etc / "obliskiq.env", "TELEGRAM_BOT_TOKEN=1:t\nTELEGRAM_CHAT_ID=42\n")
    done = machine.run("backup.sh")
    assert done.returncode == 1
    alert, told = machine.alert()
    assert "OBLISK_BACKUP_REMOTE is not set" in alert
    assert told.startswith("⚠️ La copia de seguridad solo está en el servidor")


def test_a_push_that_fails_alerts(machine: Machine) -> None:
    _write(machine.stub / "rclone_fails", "")
    done = machine.run("backup.sh")
    assert done.returncode == 1
    alert, told = machine.alert()
    assert "could not be pushed" in alert
    assert "no se ha podido guardar fuera del servidor" in told


def test_a_damaged_copy_is_never_kept_as_a_backup(machine: Machine) -> None:
    _write(machine.stub / "corrupt", "")
    done = machine.run("backup.sh")
    assert done.returncode == 1
    assert list(machine.backups.glob("*.tar.zst")) == []
    assert any("failed its integrity check" in c for c in machine.calls())


@pytest.mark.parametrize(
    ("broken", "said"),
    [
        ("no_copy", "obliskiq.db could not be copied"),
        ("no_file", "obliskiq.db could not be copied"),
        ("disk_full", "could not be written"),
    ],
)
def test_a_backup_whose_step_fails_keeps_nothing_and_alerts(
    machine: Machine, broken: str, said: str
) -> None:
    """A copy that was never written passes integrity_check, because SQLite reads a missing file
    as an empty database: each step answers for itself."""
    _write(machine.stub / broken, "")
    done = machine.run("backup.sh")
    assert done.returncode == 1
    assert done.stdout == ""
    assert list(machine.backups.iterdir()) == []
    assert list(machine.work.iterdir()) == []
    assert not any(c.startswith("rclone") for c in machine.calls())
    alert, told = machine.alert()
    assert said in alert
    assert told.startswith("🚨 No se ha podido hacer la copia de seguridad.")


def test_a_backup_without_a_store_is_refused(machine: Machine) -> None:
    (machine.data / "obliskiq.db").unlink()
    done = machine.run("backup.sh")
    assert done.returncode == 1
    assert list(machine.backups.glob("*.tar.zst")) == []
    alert, _ = machine.alert()
    assert "there is no" in alert


@pytest.mark.parametrize("broken", ["no_copy", "no_file", "disk_full"])
def test_an_update_never_starts_on_a_backup_that_failed(machine: Machine, broken: str) -> None:
    """A rollback would put that archive in the store's place."""
    _write(machine.stub / broken, "")
    done = machine.run("update.sh", "0.28.0")
    assert done.returncode == 1
    assert machine.tag() == "0.27.0"
    assert machine.tables() == {"book"}
    assert not any(c.startswith("systemctl") for c in machine.calls())


@pytest.mark.parametrize("state", ["plugged", "mounted"])
def test_a_backup_goes_to_another_disk_and_is_pruned_there(machine: Machine, state: str) -> None:
    """A disk the script mounted is released; one that was mounted already is left as it was."""
    usb = machine.usb(state)
    _write(usb / "fotos.zip", "the owner's own file")
    for n in range(16):
        old = usb / f"obliskiq-2026010{n:02d}T000000Z.tar.zst"
        old.write_bytes(b"")
        os.utime(old, (n, n))
    done = machine.run("backup.sh")
    assert done.returncode == 0, done.stderr
    archive = Path(done.stdout.strip())
    assert (usb / archive.name).read_bytes() == archive.read_bytes()
    assert len(list(usb.glob("obliskiq-*.tar.zst"))) == 14
    assert (usb / "fotos.zip").exists()
    calls = machine.calls()
    assert not any(c.startswith("logger") for c in calls)
    assert (f"mount {usb}" in calls) == (f"umount {usb}" in calls) == (state == "plugged")


@pytest.mark.parametrize("folder_left", [True, False])
def test_a_folder_whose_disk_is_not_there_is_no_second_copy(
    machine: Machine, folder_left: bool
) -> None:
    """Only the newest copies stay here: months without the stick must not fill the disk."""
    usb = machine.usb("absent")
    machine.backups.mkdir()
    for n in range(16):
        old = machine.backups / f"obliskiq-2026010{n:02d}T000000Z.tar.zst"
        old.write_bytes(b"")
        os.utime(old, (n, n))
    if not folder_left:
        usb.rmdir()
    done = machine.run("backup.sh")
    assert done.returncode == 1
    kept = sorted(machine.backups.glob("*.tar.zst"))
    assert len(kept) == 14
    assert kept[-1].stat().st_size > 0  # tonight's
    assert not any(c.startswith("rclone") for c in machine.calls())
    alert, told = machine.alert()
    assert "is not on another one" in alert
    assert told.endswith("Mira si el USB está enchufado.")


@pytest.mark.parametrize("broken", ["rclone_fails", "umount_fails"])
def test_a_disk_that_does_not_take_the_copy_alerts(machine: Machine, broken: str) -> None:
    """A disk that cannot be released may not have written what it was given."""
    usb = machine.usb("plugged")
    _write(machine.stub / broken, "")
    done = machine.run("backup.sh")
    assert done.returncode == 1
    assert f"umount {usb}" in machine.calls()
    alert, _ = machine.alert()
    assert "could not be pushed" in alert


def test_an_alert_without_telegram_goes_to_the_journal_only(machine: Machine) -> None:
    (machine.etc / "obliskiq.env").unlink()
    done = machine.run("backup.sh")
    assert done.returncode == 1
    assert not any(c.startswith("curl") for c in machine.calls())
    assert any(c.startswith("logger") for c in machine.calls())


def test_a_restore_puts_the_store_and_the_settings_back(machine: Machine) -> None:
    archive = Path(machine.run("backup.sh", "--local-only").stdout.strip())
    with closing(sqlite3.connect(machine.data / "obliskiq.db")) as db:
        db.execute("DELETE FROM book")
        db.commit()
    (machine.data / "PAUSED").unlink()
    _write(machine.data / "KILL_SWITCH", "{}")
    _write(machine.etc / "owner" / "owner.yaml", "core:\n  variant: A\n")
    done = machine.run("restore.sh", str(archive))
    assert done.returncode == 0, done.stderr
    with closing(sqlite3.connect(machine.data / "obliskiq.db")) as db:
        assert db.execute("SELECT conid FROM book").fetchall() == [(163606916,)]
    assert (machine.data / "PAUSED").exists()
    assert not (machine.data / "KILL_SWITCH").exists()
    assert "D50" in (machine.etc / "owner" / "owner.yaml").read_text(encoding="utf-8")
    assert machine.calls()[-1] == "systemctl start obliskiq.service obliskiq-cockpit.service"


def test_a_damaged_archive_is_not_restored(machine: Machine) -> None:
    archive = Path(machine.run("backup.sh", "--local-only").stdout.strip())
    _write(machine.stub / "corrupt", "")
    done = machine.run("restore.sh", str(archive))
    assert done.returncode == 1
    assert any("holds a damaged obliskiq.db" in c for c in machine.calls())
    assert machine.calls()[-1].startswith("systemctl start")


def test_an_incomplete_archive_is_not_restored(machine: Machine) -> None:
    archive = Path(machine.run("backup.sh", "--local-only").stdout.strip())
    archive.write_bytes(archive.read_bytes()[:-20])
    before = (machine.data / "obliskiq.db").read_bytes()
    done = machine.run("restore.sh", str(archive))
    assert done.returncode == 1
    assert (machine.data / "obliskiq.db").read_bytes() == before
    assert (machine.data / "PAUSED").exists()
    assert list(machine.work.iterdir()) == []
    _, told = machine.alert()
    assert told.startswith("🚨 Esa copia de seguridad está incompleta: no se ha recuperado nada.")


def test_an_archive_without_a_store_is_not_restored(machine: Machine) -> None:
    (machine.work / "empty" / "data").mkdir(parents=True)
    archive = machine.stub / "empty.tar.zst"
    tar = subprocess.run(
        ["tar", "-C", str(machine.work / "empty"), "-cf", "-", "data"],
        capture_output=True,
        check=True,
    )
    archive.write_bytes(zstd.compress(tar.stdout))
    done = machine.run("restore.sh", str(archive))
    assert done.returncode == 1
    assert machine.tables() == {"book"}


def test_a_restore_that_cannot_finish_alerts(machine: Machine) -> None:
    archive = Path(machine.run("backup.sh", "--local-only").stdout.strip())
    (machine.data / "obliskiq.db.new").mkdir()
    (machine.data / "obliskiq.db.new" / "obliskiq.db").mkdir()  # cp cannot write over a folder
    done = machine.run("restore.sh", str(archive))
    assert done.returncode == 1
    assert machine.tables() == {"book"}
    _, told = machine.alert()
    assert "solo a medias" in told


def test_a_restore_needs_an_archive(machine: Machine) -> None:
    assert machine.run("restore.sh", str(machine.backups / "absent.tar.zst")).returncode == 2


# ── the units ──


def test_the_units_run_the_image_the_update_writes() -> None:
    for unit in ("obliskiq.service", "obliskiq-cockpit.service"):
        text = (DEPLOY / "systemd" / unit).read_text(encoding="utf-8")
        assert "EnvironmentFile=/etc/obliskiq/image.env" in text
        assert "${OBLISK_IMAGE}:${OBLISK_IMAGE_TAG}" in text
        assert "--env-file /etc/obliskiq/obliskiq.env" in text
        assert "--log-driver journald" in text
    cockpit = (DEPLOY / "systemd" / "obliskiq-cockpit.service").read_text(encoding="utf-8")
    assert "cockpit serve" in cockpit
    assert "--network host" in cockpit
    timer = (DEPLOY / "systemd" / "obliskiq-backup.timer").read_text(encoding="utf-8")
    assert "Persistent=true" in timer
    update = (DEPLOY / "update.sh").read_text(encoding="utf-8")
    assert "CONTAINER=obliskiq\n" in update


def test_the_machine_env_template_names_only_known_variables(repo_root: Path) -> None:
    known = {
        line.split("=", 1)[0]
        for line in (repo_root / ".env.example").read_text(encoding="utf-8").splitlines()
        if "=" in line and not line.startswith("#")
    }
    names = {
        line.split("=", 1)[0]
        for line in (DEPLOY / "obliskiq.env.example").read_text(encoding="utf-8").splitlines()
        if "=" in line and not line.startswith("#")
    }
    assert names - known == {"OBLISK_BACKUP_REMOTE"}
    assert all(
        not line.split("=", 1)[1] or line.startswith("OBLISK_IBKR_")
        for line in (DEPLOY / "obliskiq.env.example").read_text(encoding="utf-8").splitlines()
        if "=" in line and not line.startswith("#")
    )
