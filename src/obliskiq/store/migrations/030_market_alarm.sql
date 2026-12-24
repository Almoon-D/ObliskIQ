-- 030_market_alarm — the off-hours alarm (MASTER_PLAN §5.11, DECISIONS D225): what its last look
-- read of each holding and index, and every sharp fall it confirmed.
--
-- Forward-only. Conventions as in 001_core (stamps 'YYYY-MM-DDTHH:MM:SSZ', dates 'YYYY-MM-DD') and
-- 002_orders (exact decimals as text).
-- SPDX-License-Identifier: AGPL-3.0-or-later

-- The last look, one row per security watched; each look replaces them all.
CREATE TABLE market_alarm_readings (
    conid        INTEGER PRIMARY KEY CHECK (conid > 0),
    -- What the owner reads: a holding's symbol, an index's name.
    name         TEXT    NOT NULL CHECK (trim(name) <> ''),
    kind         TEXT    NOT NULL CHECK (kind IN ('index', 'holding')),
    read_at      TEXT    NOT NULL CHECK (read_at GLOB
                     '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    -- 'blind': the venue trades and no price can be relied on. It is neither calm nor a fall.
    status       TEXT    NOT NULL CHECK (status IN ('calm', 'falling', 'blind', 'closed')),
    detail       TEXT    NOT NULL CHECK (trim(detail) <> ''),
    -- The session whose close the price is measured against, and the close that ends a pause.
    session      TEXT    CHECK (session IS NULL OR session GLOB
                     '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    until        TEXT    CHECK (until IS NULL OR until GLOB
                     '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    -- When a fall was first proven, while no price has disproved it, and the least it was when
    -- last proven.
    suspected_at TEXT    CHECK (suspected_at IS NULL OR suspected_at GLOB
                     '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    fall         TEXT,
    blind_since  TEXT    CHECK (blind_since IS NULL OR blind_since GLOB
                     '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    -- The last quote seen and the look that first saw it.
    bid          TEXT,
    ask          TEXT,
    last         TEXT,
    moved_at     TEXT    CHECK (moved_at IS NULL OR moved_at GLOB
                     '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    CHECK (status <> 'falling' OR (suspected_at IS NOT NULL AND session IS NOT NULL
                                   AND until IS NOT NULL)),
    CHECK ((suspected_at IS NULL) = (fall IS NULL)),
    CHECK ((status = 'blind') = (blind_since IS NOT NULL))
);

-- A sharp fall from the close of a session: confirmed, it holds buys until 'until' or until the
-- owner releases it; one the owner released before its second look is recorded released. One a
-- security and session, so a released fall does not come back.
CREATE TABLE market_alarm_falls (
    conid          INTEGER NOT NULL CHECK (conid > 0),
    session        TEXT    NOT NULL CHECK (session GLOB
                       '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    name           TEXT    NOT NULL CHECK (trim(name) <> ''),
    kind           TEXT    NOT NULL CHECK (kind IN ('index', 'holding')),
    at             TEXT    NOT NULL CHECK (at GLOB
                       '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    until          TEXT    NOT NULL CHECK (until GLOB
                       '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    fall           TEXT    NOT NULL,
    detail         TEXT    NOT NULL CHECK (trim(detail) <> ''),
    told_at        TEXT    CHECK (told_at IS NULL OR told_at GLOB
                       '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    released_at    TEXT    CHECK (released_at IS NULL OR released_at GLOB
                       '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    released_by    TEXT    CHECK (released_by IS NULL OR trim(released_by) <> ''),
    release_reason TEXT    CHECK (release_reason IS NULL OR trim(release_reason) <> ''),
    PRIMARY KEY (conid, session),
    CHECK (until > at),
    CHECK ((released_at IS NULL) = (released_by IS NULL)
           AND (released_at IS NULL) = (release_reason IS NULL))
) WITHOUT ROWID;

CREATE TRIGGER market_alarm_falls_no_delete BEFORE DELETE ON market_alarm_falls
BEGIN SELECT RAISE(ABORT, 'market_alarm_falls keeps every fall'); END;
CREATE TRIGGER market_alarm_falls_fixed
BEFORE UPDATE OF conid, session, name, kind, at, until, fall, detail ON market_alarm_falls
BEGIN SELECT RAISE(ABORT, 'a recorded fall does not change'); END;
CREATE TRIGGER market_alarm_falls_released_once
BEFORE UPDATE OF released_at, released_by, release_reason ON market_alarm_falls
WHEN OLD.released_at IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'a released fall stays released'); END;
