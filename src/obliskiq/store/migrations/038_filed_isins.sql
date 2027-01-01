-- The ISINs the funds state to the SEC in their Form N-PORT reports, one data set a quarter
-- (DECISIONS D248): for a ticker and the currency it is held in, each ISIN and how many
-- registrants state it. A data set is kept whole or not at all, and never changed.

CREATE TABLE isin_data_sets (
    data_set  TEXT PRIMARY KEY CHECK (data_set GLOB '[0-9][0-9][0-9][0-9]q[1-4]'),
    ended_on  TEXT NOT NULL CHECK (ended_on GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    known_at  TEXT NOT NULL CHECK (known_at GLOB
                  '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z')
) WITHOUT ROWID;

CREATE TABLE filed_isins (
    data_set  TEXT    NOT NULL REFERENCES isin_data_sets (data_set),
    ticker    TEXT    NOT NULL CHECK (trim(ticker) <> ''),
    currency  TEXT    NOT NULL CHECK (currency GLOB '[A-Z][A-Z][A-Z]'),
    isin      TEXT    NOT NULL CHECK (length(isin) = 12),
    filers    INTEGER NOT NULL CHECK (filers > 0),
    PRIMARY KEY (data_set, ticker, currency, isin)
) WITHOUT ROWID;

CREATE TRIGGER isin_data_sets_no_update BEFORE UPDATE ON isin_data_sets
BEGIN SELECT RAISE(ABORT, 'isin_data_sets is append-only'); END;
CREATE TRIGGER isin_data_sets_no_delete BEFORE DELETE ON isin_data_sets
BEGIN SELECT RAISE(ABORT, 'isin_data_sets is append-only'); END;
CREATE TRIGGER filed_isins_no_update BEFORE UPDATE ON filed_isins
BEGIN SELECT RAISE(ABORT, 'filed_isins is append-only'); END;
CREATE TRIGGER filed_isins_no_delete BEFORE DELETE ON filed_isins
BEGIN SELECT RAISE(ABORT, 'filed_isins is append-only'); END;

-- Who stated a thesis's ISIN, beside it: the tax lots are kept by that number (D161). NULL where
-- it came with the instrument (the universe file, an exchange's own list) or before this.
ALTER TABLE theses ADD COLUMN isin_source TEXT
    CHECK (isin_source IS NULL OR trim(isin_source) <> '');

CREATE TRIGGER theses_isin_source_fixed BEFORE UPDATE OF isin_source ON theses
WHEN OLD.state <> 'candidate'
BEGIN
    SELECT RAISE(ABORT, 'an approved thesis''s text and triggers never change');
END;
