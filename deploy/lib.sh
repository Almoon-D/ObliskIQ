# Shared by deploy/backup.sh, deploy/restore.sh and deploy/update.sh: where things are on the
# machine, the owner's alert, and how an archive is made and put back.
#
# Every location and command can be overridden from the environment, which is how the tests run
# these scripts against stub docker, systemctl, rclone and curl.
#
# SPDX-License-Identifier: AGPL-3.0-or-later

OBLISK_ETC=${OBLISK_ETC:-/etc/obliskiq}
OBLISK_DATA=${OBLISK_DATA:-/var/lib/obliskiq}
OBLISK_BACKUP_DIR=${OBLISK_BACKUP_DIR:-/var/backups/obliskiq}
OBLISK_BACKUP_KEEP=${OBLISK_BACKUP_KEEP:-14}
OBLISK_UID=${OBLISK_UID:-10001}
DOCKER=${DOCKER:-docker}
SYSTEMCTL=${SYSTEMCTL:-systemctl}
RCLONE=${RCLONE:-rclone}
CURL=${CURL:-curl}
SQLITE3=${SQLITE3:-sqlite3}
ZSTD=${ZSTD:-zstd}
STAT=${STAT:-stat}
MOUNT=${MOUNT:-mount}
UMOUNT=${UMOUNT:-umount}

#: The store every archive must hold; the databases a backup copies online; the small state files
#: it copies as they are.
STORE=obliskiq.db
DATABASES=("$STORE" research.db)
STATE_FILES=(settings-audit.jsonl settings-applied.json alert-state.json KILL_SWITCH \
    FORCED_SHADOW PAUSED telegram-state.json manual-incidents.yaml board.json \
    owner-messages.jsonl)
UNITS=(obliskiq.service obliskiq-cockpit.service)

log() { echo "obliskiq-deploy: $*" >&2; }

# One variable from the machine's environment file, without sourcing it.
env_value() {
    local file="$OBLISK_ETC/obliskiq.env"
    [ -r "$file" ] || return 0
    sed -n "s/^$1=//p" "$file" | tail -n 1
}

# alert <record> <told>: tell the owner. The journal always gets the record, in English and with
# every detail; Telegram gets the few Spanish words of <told>, when its token and chat are set.
# Never fails.
alert() {
    local record=$1 told=$2 token chat
    log "ALERT: $record"
    command -v logger >/dev/null 2>&1 && logger -t obliskiq-deploy "ALERT: $record" || true
    token=$(env_value TELEGRAM_BOT_TOKEN)
    chat=$(env_value TELEGRAM_CHAT_ID)
    if [ -n "$token" ] && [ -n "$chat" ]; then
        "$CURL" -fsS -m 10 -o /dev/null \
            --data-urlencode "chat_id=$chat" \
            --data-urlencode "text=$told" \
            "https://api.telegram.org/bot$token/sendMessage" || log "the Telegram alert failed"
    fi
    return 0
}

# no_backup <work directory> <record>: an archive that could not be made leaves nothing behind and
# is never passed off as one.
no_backup() {
    rm -rf "$1"
    alert "the backup failed: $2" \
        "🚨 No se ha podido hacer la copia de seguridad. Pregúntale a Claude."
}

# Make an archive of the store and the state: each database copied online with SQLite's backup,
# checked with integrity_check, then everything compressed with zstd. Prints the archive's path.
# Every step is checked by hand: bash ignores `set -e` in a function called before `||` or in `if`.
make_archive() {
    local stamp work archive db name result
    stamp=$(date -u +%Y%m%dT%H%M%SZ)
    # On disk: Debian keeps /tmp in memory, and the store is hundreds of megabytes.
    work=$(mktemp -d -p "${TMPDIR:-/var/tmp}") || { no_backup "" "no working directory"; return 1; }
    mkdir -p "$OBLISK_BACKUP_DIR" "$work/data" "$work/owner" \
        || { no_backup "$work" "$OBLISK_BACKUP_DIR could not be made"; return 1; }
    if [ ! -f "$OBLISK_DATA/$STORE" ]; then
        no_backup "$work" "there is no $OBLISK_DATA/$STORE"
        return 1
    fi
    for db in "${DATABASES[@]}"; do
        [ -f "$OBLISK_DATA/$db" ] || continue
        # A copy that was never written would pass the check: SQLite reads a missing file as empty.
        if ! "$SQLITE3" "$OBLISK_DATA/$db" ".backup '$work/data/$db'" || [ ! -s "$work/data/$db" ]; then
            no_backup "$work" "$db could not be copied"
            return 1
        fi
        result=$("$SQLITE3" "$work/data/$db" "PRAGMA integrity_check;")
        if [ "$result" != "ok" ]; then
            rm -rf "$work"
            alert "the backup of $db failed its integrity check: $result" \
                "🚨 La copia de seguridad ha salido dañada y no se ha guardado. Pregúntale a Claude."
            return 1
        fi
    done
    for name in "${STATE_FILES[@]}"; do
        [ -e "$OBLISK_DATA/$name" ] || continue
        cp -p "$OBLISK_DATA/$name" "$work/data/" \
            || { no_backup "$work" "$name could not be copied"; return 1; }
    done
    if [ -f "$OBLISK_ETC/owner/owner.yaml" ]; then
        cp -p "$OBLISK_ETC/owner/owner.yaml" "$work/owner/" \
            || { no_backup "$work" "owner.yaml could not be copied"; return 1; }
    fi
    archive="$OBLISK_BACKUP_DIR/obliskiq-$stamp.tar.zst"
    if ! tar -C "$work" -cf - data owner | "$ZSTD" -q -T0 -o "$archive.partial" \
        || ! chmod 600 "$archive.partial" || ! mv "$archive.partial" "$archive"; then
        rm -f "$archive.partial"
        no_backup "$work" "$archive could not be written"
        return 1
    fi
    rm -rf "$work"
    echo "$archive"
}

# on_another_disk <folder>: it exists, and not on the disk that holds the store.
on_another_disk() {
    local there
    there=$("$STAT" -c %d "$1" 2>/dev/null) && [ "$there" != "$("$STAT" -c %d "$OBLISK_DATA")" ]
}

# prune <directory>: keep its newest OBLISK_BACKUP_KEEP archives.
prune() {
    local archives
    mapfile -t archives < <(ls -1t "$1"/obliskiq-*.tar.zst 2>/dev/null)
    if [ "${#archives[@]}" -gt "$OBLISK_BACKUP_KEEP" ]; then
        rm -f -- "${archives[@]:$OBLISK_BACKUP_KEEP}"
    fi
}

# Put an archive back: its databases (checked first) and state files replace the data
# directory's, and its owner settings the machine's. The services must be stopped. Nothing is
# touched unless the whole archive unpacks, holds the store and its databases are sound.
restore_archive() {
    local archive=$1 work db result name
    work=$(mktemp -d -p "${TMPDIR:-/var/tmp}") || return 1
    if ! "$ZSTD" -q -d -c "$archive" | tar -C "$work" -xf - || [ ! -s "$work/data/$STORE" ]; then
        rm -rf "$work"
        alert "the archive $archive is incomplete: nothing was restored" \
            "🚨 Esa copia de seguridad está incompleta: no se ha recuperado nada. Pregúntale a Claude."
        return 1
    fi
    for db in "${DATABASES[@]}"; do
        [ -f "$work/data/$db" ] || continue
        result=$("$SQLITE3" "$work/data/$db" "PRAGMA integrity_check;")
        if [ "$result" != "ok" ]; then
            rm -rf "$work"
            alert "the archive $archive holds a damaged $db: nothing was restored" \
                "🚨 Esa copia de seguridad está dañada: no se ha recuperado nada. Pregúntale a Claude."
            return 1
        fi
    done
    if ! put_back "$work"; then
        rm -rf "$work"
        alert "the archive $archive was restored only in part" \
            "🚨 La copia de seguridad se ha recuperado solo a medias. Pregúntale a Claude hoy mismo."
        return 1
    fi
    rm -rf "$work"
    chown -R "$OBLISK_UID:$OBLISK_UID" "$OBLISK_DATA" "$OBLISK_ETC/owner" 2>/dev/null || true
}

# put_back <unpacked archive>: the second half of restore_archive, which replaces the files. Each
# is written beside the old one first, so a full disk never leaves half a database in its place.
put_back() {
    local work=$1 db name
    for db in "${DATABASES[@]}"; do
        [ -f "$work/data/$db" ] || continue
        cp -p "$work/data/$db" "$OBLISK_DATA/$db.new" || return 1
        rm -f "$OBLISK_DATA/$db-wal" "$OBLISK_DATA/$db-shm" || return 1
        mv "$OBLISK_DATA/$db.new" "$OBLISK_DATA/$db" || return 1
    done
    for name in "${STATE_FILES[@]}"; do
        if [ -e "$work/data/$name" ]; then
            cp -p "$work/data/$name" "$OBLISK_DATA/$name" || return 1
        else
            rm -f "$OBLISK_DATA/$name" || return 1
        fi
    done
    [ -f "$work/owner/owner.yaml" ] || return 0
    mkdir -p "$OBLISK_ETC/owner" && cp -p "$work/owner/owner.yaml" "$OBLISK_ETC/owner/owner.yaml"
}
