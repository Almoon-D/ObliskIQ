-- 036_ended_and_grades — a grade in the base currency, and a position that ended worth nothing
-- (MASTER_PLAN §5.5, §5.15, DECISIONS DXXX); whose gain repaid the options' penalty (§5.6); when the store
-- learned of each fill (§5.12).
--
-- Forward-only. SQLite cannot change a CHECK in place, so thesis_grades is rebuilt with every row
-- copied (as 028 rebuilt tax_fills). Conventions as in 001_core (stamps 'YYYY-MM-DDTHH:MM:SSZ') and
-- 002_orders (exact decimals as text).
-- SPDX-License-Identifier: AGPL-3.0-or-later

-- As 013_theses and 016_thesis_options, but an exit may be at nothing (an option that expired
-- worthless), and payoff_base is the payoff in the base currency, each fill at the rate of its day:
-- NULL where a day had no rate, and for a grade written before this.
CREATE TABLE thesis_grades_new (
    thesis_id     INTEGER PRIMARY KEY REFERENCES theses (thesis_id),
    graded_at     TEXT    NOT NULL CHECK (graded_at GLOB
                      '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    mode          TEXT    NOT NULL CHECK (mode IN ('shadow', 'paper', 'live-small', 'live')),
    source        TEXT    NOT NULL CHECK (source IN ('owner', 'analyst')),
    conviction    TEXT    NOT NULL CHECK (conviction IN ('normal', 'high', 'max')),
    exit_reason   TEXT    NOT NULL CHECK (trim(exit_reason) <> ''),
    quantity      TEXT    NOT NULL CHECK (CAST(quantity AS REAL) > 0),
    entry_price   TEXT    NOT NULL CHECK (CAST(entry_price AS REAL) > 0),
    exit_price    TEXT    NOT NULL CHECK (trim(exit_price) <> '' AND CAST(exit_price AS REAL) >= 0),
    reached       INTEGER NOT NULL CHECK (reached IN (0, 1)),
    payoff        TEXT    NOT NULL CHECK (trim(payoff) <> ''),
    stated_payoff TEXT    NOT NULL CHECK (trim(stated_payoff) <> ''),
    days_held     INTEGER NOT NULL CHECK (days_held >= 0),
    horizon_days  INTEGER NOT NULL CHECK (horizon_days >= 0),
    held_as       TEXT    NOT NULL DEFAULT 'shares' CHECK (held_as IN ('shares', 'option')),
    payoff_base   TEXT    CHECK (payoff_base IS NULL OR trim(payoff_base) <> '')
);

INSERT INTO thesis_grades_new (thesis_id, graded_at, mode, source, conviction, exit_reason,
        quantity, entry_price, exit_price, reached, payoff, stated_payoff, days_held, horizon_days,
        held_as)
    SELECT thesis_id, graded_at, mode, source, conviction, exit_reason, quantity, entry_price,
        exit_price, reached, payoff, stated_payoff, days_held, horizon_days, held_as
    FROM thesis_grades;

DROP TABLE thesis_grades;
ALTER TABLE thesis_grades_new RENAME TO thesis_grades;

CREATE TRIGGER thesis_grades_no_update BEFORE UPDATE ON thesis_grades
BEGIN
    SELECT RAISE(ABORT, 'a grade is written once');
END;

CREATE TRIGGER thesis_grades_no_delete BEFORE DELETE ON thesis_grades
BEGIN
    SELECT RAISE(ABORT, 'a grade is never deleted');
END;

-- The thesis whose gain repaid the penalty: each book (shadow, paper, live) answers for its own
-- losses with its own gains. The other events name their position, which its thesis holds. NULL in
-- an event written before this, which counts in every book as it did.
ALTER TABLE option_ledger ADD COLUMN thesis_id INTEGER REFERENCES theses (thesis_id);

-- When the store learned of a fill, which IBKR may list minutes after it was made: NULL for one
-- recorded before this, or by a writer that does not say.
ALTER TABLE fills ADD COLUMN recorded_at TEXT CHECK (recorded_at IS NULL OR recorded_at GLOB
    '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z');
