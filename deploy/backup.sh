#!/usr/bin/env bash
# The nightly backup (obliskiq-backup.timer): an online copy of each database (SQLite's backup,
# so the running service is never stopped), checked with integrity_check, the state files and the
# owner's settings beside them, compressed with zstd, pushed off the machine with rclone to
# OBLISK_BACKUP_REMOTE (any rclone remote: an S3 bucket, B2, Google Drive, SFTP; or another disk's
# mount point, such as a USB stick's /mnt/obliskiq-backup), and the newest OBLISK_BACKUP_KEEP
# archives kept here and on that disk. A failure alerts the owner and exits non-zero.
#
#   backup.sh              back up and push off the machine's own disk
#   backup.sh --local-only back up here only (deploy/update.sh uses it before an update)
#
# SPDX-License-Identifier: AGPL-3.0-or-later
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=deploy/lib.sh
. "$HERE/lib.sh"

local_only=false
if [ "${1:-}" = "--local-only" ]; then
    local_only=true
fi

archive=$(make_archive) || exit 1
log "backed up to $archive"
# Before the copy elsewhere: nights without a stick must not fill this disk.
prune "$OBLISK_BACKUP_DIR"

if ! $local_only; then
    remote=${OBLISK_BACKUP_REMOTE:-$(env_value OBLISK_BACKUP_REMOTE)}
    if [ -z "$remote" ]; then
        alert "the backup $archive stayed on the machine: OBLISK_BACKUP_REMOTE is not set" \
            "⚠️ La copia de seguridad solo está en el servidor: falta decirle dónde guardar otra fuera."
        exit 1
    fi
    # A folder is mounted for the copy and released after it, so a stick can be pulled out and put
    # back at any hour. One whose disk is not there is a folder on the store's own disk: no copy.
    mounted=false
    if [ "${remote#/}" != "$remote" ] && ! on_another_disk "$remote"; then
        "$MOUNT" "$remote" && mounted=true
        if ! on_another_disk "$remote"; then
            alert "the backup $archive stayed on the store's disk: $remote is not on another one" \
                "⚠️ La copia de seguridad está hecha, pero no en el disco aparte. Mira si el USB está \
enchufado."
            exit 1
        fi
    fi
    pushed=true
    "$RCLONE" copy "$archive" "$remote" || pushed=false
    # A cloud remote keeps its own (an rclone lifecycle rule).
    if $pushed && [ "${remote#/}" != "$remote" ]; then prune "$remote"; fi
    if $mounted; then "$UMOUNT" "$remote" || pushed=false; fi
    if ! $pushed; then
        alert "the backup $archive could not be pushed to $remote" \
            "⚠️ La copia de seguridad está hecha, pero no se ha podido guardar fuera del servidor."
        exit 1
    fi
    log "pushed to $remote"
fi

echo "$archive"
