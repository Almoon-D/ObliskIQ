-- 039_tax_entries — what the tax record counts beside the account's trades (MASTER_PLAN §5.16,
-- DECISIONS D249): what the account held before them, and the income its cash showed.
--
-- Forward-only. Conventions as in 001_core (stamps 'YYYY-MM-DDTHH:MM:SSZ', dates 'YYYY-MM-DD') and
-- 002_orders (exact decimals as text).
-- SPDX-License-Identifier: AGPL-3.0-or-later

-- Units of a security, or an amount of a foreign currency, the account held before the first trade
-- the record takes, as the owner entered them: quantity as the account shows it on entered_at, cost
-- in the base currency with what buying it cost. security is a conid or CCY: and a currency. An
-- entry never changes; a wrong one is cancelled, once, and entered again.
CREATE TABLE tax_openings (
    opening_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    security     TEXT    NOT NULL CHECK (trim(security) <> ''),
    acquired_on  TEXT    NOT NULL CHECK (acquired_on GLOB
                     '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    quantity     TEXT    NOT NULL CHECK (CAST(quantity AS REAL) > 0),
    cost         TEXT    NOT NULL CHECK (trim(cost) <> '' AND CAST(cost AS REAL) >= 0),
    entered_at   TEXT    NOT NULL CHECK (entered_at GLOB
                     '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    entered_by   TEXT    NOT NULL CHECK (trim(entered_by) <> ''),
    note         TEXT    NOT NULL CHECK (trim(note) <> ''),
    cancelled_at TEXT    CHECK (cancelled_at IS NULL OR cancelled_at GLOB
                     '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z')
);

CREATE TRIGGER tax_openings_identity_fixed BEFORE UPDATE OF opening_id, security, acquired_on,
    quantity, cost, entered_at, entered_by, note ON tax_openings
BEGIN SELECT RAISE(ABORT, 'an opening lot never changes; cancel it and enter another'); END;
CREATE TRIGGER tax_openings_cancelled_once BEFORE UPDATE OF cancelled_at ON tax_openings
WHEN OLD.cancelled_at IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'an opening lot is cancelled once'); END;
CREATE TRIGGER tax_openings_no_delete BEFORE DELETE ON tax_openings
BEGIN SELECT RAISE(ABORT, 'tax_openings keeps every entry'); END;

-- What the owner said of a dividend or of interest beyond the amount the cash showed: the day it was
-- paid, the income before tax and what its source kept. In the flow's currency. Append-only.
CREATE TABLE flow_income (
    flow_id        INTEGER PRIMARY KEY REFERENCES cash_flows (flow_id),
    received_on    TEXT    NOT NULL CHECK (received_on GLOB
                       '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    gross          TEXT    NOT NULL CHECK (CAST(gross AS REAL) > 0),
    withheld       TEXT    NOT NULL CHECK (trim(withheld) <> '' AND CAST(withheld AS REAL) >= 0),
    source_country TEXT    CHECK (source_country IS NULL OR source_country GLOB '[A-Z][A-Z]')
);

CREATE TRIGGER flow_income_no_update BEFORE UPDATE ON flow_income
BEGIN SELECT RAISE(ABORT, 'flow_income is append-only'); END;
CREATE TRIGGER flow_income_no_delete BEFORE DELETE ON flow_income
BEGIN SELECT RAISE(ABORT, 'flow_income is append-only'); END;

-- The entries the saved record was worked out with, and what became of each: an opening lot
-- ('opening') or a cash flow ('flow'). Income is in the base currency; credited is the part of the
-- tax withheld the record counts toward the foreign-tax credit. Replaced whole with the record, as
-- tax_fills is.
CREATE TABLE tax_entries (
    entry          TEXT    NOT NULL CHECK (entry IN ('opening', 'flow')),
    entry_id       INTEGER NOT NULL CHECK (entry_id > 0),
    outcome        TEXT    NOT NULL CHECK (outcome IN ('applied', 'incomplete', 'outside')),
    detail         TEXT    NOT NULL CHECK (trim(detail) <> ''),
    received_on    TEXT    CHECK (received_on IS NULL OR received_on GLOB
                       '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    gross          TEXT    CHECK (gross IS NULL OR trim(gross) <> ''),
    withheld       TEXT    CHECK (withheld IS NULL OR trim(withheld) <> ''),
    credited       TEXT    CHECK (credited IS NULL OR trim(credited) <> ''),
    source_country TEXT    CHECK (source_country IS NULL OR source_country GLOB '[A-Z][A-Z]'),
    taken_at       TEXT    NOT NULL CHECK (taken_at GLOB
                       '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    PRIMARY KEY (entry, entry_id),
    CHECK ((gross IS NULL) = (received_on IS NULL)),
    CHECK ((gross IS NULL) = (withheld IS NULL)),
    CHECK ((gross IS NULL) = (credited IS NULL)),
    CHECK (gross IS NULL OR (entry = 'flow' AND outcome = 'applied'))
) WITHOUT ROWID;
