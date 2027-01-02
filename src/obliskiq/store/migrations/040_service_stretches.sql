-- 040_service_stretches — the stretches the service was at its post, and how each ended
-- (MASTER_PLAN §5.19, DECISIONS D257): what tells a machine that was off from a bot that fell.
--
-- Forward-only. Conventions as in 001_core (stamps 'YYYY-MM-DDTHH:MM:SSZ').
-- SPDX-License-Identifier: AGPL-3.0-or-later

-- One row a stretch. began_at is its start and seen_at its last heartbeat (or the moment it was
-- asked to stop); boot is the machine's own id of the boot it ran in. cause is how it ended, and
-- NULL while it runs: 'stopped' (asked to, or an outside service failed it), 'off' (the machine
-- went off under it), 'asleep' (the machine slept and woke), 'died' (it ended unasked with the
-- machine on, or nothing shows otherwise), 'hung' (no heartbeat for
-- runtime.silent_after_minutes of a machine that was on).
CREATE TABLE service_stretches (
    stretch_id INTEGER PRIMARY KEY AUTOINCREMENT,
    began_at   TEXT    NOT NULL CHECK (began_at GLOB
                   '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    seen_at    TEXT    NOT NULL CHECK (seen_at GLOB
                   '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    version    TEXT    NOT NULL CHECK (trim(version) <> ''),
    boot       TEXT    NOT NULL CHECK (trim(boot) <> ''),
    cause      TEXT    CHECK (cause IS NULL OR
                   cause IN ('stopped', 'off', 'asleep', 'died', 'hung')),
    detail     TEXT    CHECK (detail IS NULL OR trim(detail) <> ''),
    CHECK ((cause IS NULL) = (detail IS NULL))
);

-- One process runs the service (the service lock), so at most one stretch is open.
CREATE UNIQUE INDEX ux_service_stretches_open ON service_stretches ((1)) WHERE cause IS NULL;

CREATE TRIGGER service_stretches_began_fixed
BEFORE UPDATE OF stretch_id, began_at, version, boot ON service_stretches
BEGIN SELECT RAISE(ABORT, 'a stretch keeps its start'); END;
CREATE TRIGGER service_stretches_ended_once BEFORE UPDATE ON service_stretches
WHEN OLD.cause IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'a stretch that ended does not change'); END;
CREATE TRIGGER service_stretches_no_delete BEFORE DELETE ON service_stretches
BEGIN SELECT RAISE(ABORT, 'service_stretches keeps every stretch'); END;
