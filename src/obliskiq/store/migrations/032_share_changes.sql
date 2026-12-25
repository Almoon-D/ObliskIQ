-- 032_share_changes — splits and reverse splits (MASTER_PLAN §5.15, DECISIONS D232): each change of
-- a security's shares the bot learned of, and the shares it leaves alone until it knows.
--
-- Forward-only. Conventions as in 001_core (stamps 'YYYY-MM-DDTHH:MM:SSZ', dates 'YYYY-MM-DD') and
-- 002_orders (exact decimals as text).
-- SPDX-License-Identifier: AGPL-3.0-or-later

-- new_shares for every old_shares. No fill, level or order is edited for it: what was written
-- before the change is read on the new shares (domain/share_change.py). Append-only.
CREATE TABLE share_changes (
    change_id    INTEGER PRIMARY KEY,
    conid        INTEGER NOT NULL CHECK (conid > 0),
    new_shares   INTEGER NOT NULL CHECK (new_shares > 0),
    old_shares   INTEGER NOT NULL CHECK (old_shares > 0),
    -- The last session traded on the old shares, and the end of that day in its venue.
    last_session TEXT    NOT NULL CHECK (last_session GLOB
                     '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    effective_at TEXT    NOT NULL CHECK (effective_at GLOB
                     '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    -- When the stored bars went on the new shares: levels and stops written before are on the old.
    recorded_at  TEXT    NOT NULL CHECK (recorded_at GLOB
                     '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    -- The last old session's close, on the new shares.
    price_after  TEXT    NOT NULL CHECK (CAST(price_after AS REAL) > 0),
    recorded_by  TEXT    NOT NULL CHECK (trim(recorded_by) <> ''),
    detail       TEXT    NOT NULL CHECK (trim(detail) <> ''),
    CHECK (new_shares <> old_shares)
);

CREATE INDEX ix_share_changes_conid ON share_changes (conid, effective_at);

CREATE TRIGGER share_changes_no_update BEFORE UPDATE ON share_changes
BEGIN SELECT RAISE(ABORT, 'share_changes is append-only'); END;
CREATE TRIGGER share_changes_no_delete BEFORE DELETE ON share_changes
BEGIN SELECT RAISE(ABORT, 'share_changes is append-only'); END;

-- A share left alone until it is known whether its shares changed: 'jump', its price jumped between
-- two sessions (it ends by itself); 'unexplained', IBKR restated its history by a figure that is no
-- split (the owner says what it was). One open a security.
CREATE TABLE share_doubts (
    doubt_id  INTEGER PRIMARY KEY,
    conid     INTEGER NOT NULL CHECK (conid > 0),
    kind      TEXT    NOT NULL CHECK (kind IN ('jump', 'unexplained')),
    opened_at TEXT    NOT NULL CHECK (opened_at GLOB
                  '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    -- The newest close held before it, on the old shares.
    session   TEXT    NOT NULL CHECK (session GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    close     TEXT    NOT NULL CHECK (CAST(close AS REAL) > 0),
    detail    TEXT    NOT NULL CHECK (trim(detail) <> ''),
    closed_at TEXT    CHECK (closed_at IS NULL OR closed_at GLOB
                  '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    outcome   TEXT    CHECK (outcome IS NULL OR trim(outcome) <> ''),
    CHECK ((closed_at IS NULL) = (outcome IS NULL))
);

CREATE UNIQUE INDEX ux_share_doubts_open ON share_doubts (conid) WHERE closed_at IS NULL;

CREATE TRIGGER share_doubts_no_delete BEFORE DELETE ON share_doubts
BEGIN SELECT RAISE(ABORT, 'share_doubts keeps every doubt'); END;
CREATE TRIGGER share_doubts_closed_once BEFORE UPDATE ON share_doubts
WHEN OLD.closed_at IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'a closed doubt stays closed'); END;

-- The changes the tax lots have taken (008_capital's tax_fills, for a change of shares).
CREATE TABLE tax_share_changes (
    change_id INTEGER PRIMARY KEY REFERENCES share_changes (change_id),
    taken_at  TEXT    NOT NULL CHECK (taken_at GLOB
                  '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z')
);
