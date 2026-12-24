-- 028_tax_own_trades — a fill the tax book leaves out because it is not the bot's (on a paper
-- account; MASTER_PLAN §5.16, DECISIONS D222), and the whole record worked out again.
--
-- Forward-only. SQLite cannot change a CHECK in place, so tax_fills is rebuilt with one more
-- outcome and its rows copied (as 012 rebuilt measurements). Conventions as in 001_core (stamps
-- 'YYYY-MM-DDTHH:MM:SSZ').
-- SPDX-License-Identifier: AGPL-3.0-or-later

-- As 008_capital, with 'outside': a trade that is not the book's, taken and counted for nothing.
CREATE TABLE tax_fills_new (
    execution_id TEXT    PRIMARY KEY REFERENCES fills (execution_id),
    outcome      TEXT    NOT NULL CHECK (outcome IN ('applied', 'held', 'incomplete', 'outside')),
    detail       TEXT    NOT NULL CHECK (trim(detail) <> ''),
    taken_at     TEXT    NOT NULL CHECK (taken_at GLOB
                     '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z')
) WITHOUT ROWID;

INSERT INTO tax_fills_new (execution_id, outcome, detail, taken_at)
    SELECT execution_id, outcome, detail, taken_at FROM tax_fills;

DROP TABLE tax_fills;
ALTER TABLE tax_fills_new RENAME TO tax_fills;

-- Each time the record was worked out again from every fill. tax_realisations keeps the results of
-- before: those up to realisations_through no longer count. Append-only.
CREATE TABLE tax_rebuilds (
    rebuild_id           INTEGER PRIMARY KEY AUTOINCREMENT,
    at                   TEXT    NOT NULL CHECK (at GLOB
                             '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    actor                TEXT    NOT NULL CHECK (trim(actor) <> ''),
    reason               TEXT    NOT NULL CHECK (trim(reason) <> ''),
    realisations_through INTEGER NOT NULL CHECK (realisations_through >= 0)
);

CREATE TRIGGER tax_rebuilds_no_update BEFORE UPDATE ON tax_rebuilds
BEGIN SELECT RAISE(ABORT, 'tax_rebuilds is append-only'); END;
CREATE TRIGGER tax_rebuilds_no_delete BEFORE DELETE ON tax_rebuilds
BEGIN SELECT RAISE(ABORT, 'tax_rebuilds is append-only'); END;
