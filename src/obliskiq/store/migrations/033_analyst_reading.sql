-- 033_analyst_reading — whether a model that reads a company's filing on a special situation picks
-- the winners (H20, research/preregistrations/analyst-reads-events.md; DECISIONS D235). In the
-- replay's own store file (llm.replay.store_file), its record 'replay': never pooled with the
-- forward one, and read by no other registration's grading. The events of each part of the exam,
-- fixed together before any of its calls, with the facts as they stood and the text shown; the
-- memory questions; each event asked of the model, once or a second time; and each reading, made
-- once. The memory answers are in ranking_probes, under this exam's id.
--
-- Conventions as in 001_core (dates 'YYYY-MM-DD', stamps 'YYYY-MM-DDTHH:MM:SSZ'). ``exam`` is the
-- registration's id. Every table is a record: append-only, enforced by trigger.
-- SPDX-License-Identifier: AGPL-3.0-or-later

-- A part is fixed whole: the first check's year, the first reading's window, or what the second
-- adds to it.
CREATE TABLE reading_parts (
    exam     TEXT NOT NULL CHECK (trim(exam) <> ''),
    part     TEXT NOT NULL CHECK (part IN ('check', 'first', 'second')),
    fixed_at TEXT NOT NULL CHECK (fixed_at GLOB
                 '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    PRIMARY KEY (exam, part)
) WITHOUT ROWID;

CREATE TRIGGER reading_parts_no_update BEFORE UPDATE ON reading_parts
BEGIN SELECT RAISE(ABORT, 'reading_parts is append-only'); END;
CREATE TRIGGER reading_parts_no_delete BEFORE DELETE ON reading_parts
BEGIN SELECT RAISE(ABORT, 'reading_parts is append-only'); END;

-- Every event the rules find in a part, with or without a price. ``facts`` holds those known, not
-- rounded. A cluster has its purchases, a line each, and the 8-K with results read beside them.
CREATE TABLE reading_events (
    event_id  INTEGER PRIMARY KEY AUTOINCREMENT,
    exam      TEXT    NOT NULL,
    part      TEXT    NOT NULL,
    kind      TEXT    NOT NULL CHECK (trim(kind) <> ''),
    cik       INTEGER NOT NULL CHECK (cik > 0),
    filed     TEXT    NOT NULL CHECK (filed GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    accession TEXT    NOT NULL CHECK (trim(accession) <> ''),
    company   TEXT    NOT NULL CHECK (trim(company) <> ''),
    ticker    TEXT    CHECK (ticker IS NULL OR trim(ticker) <> ''),
    industry  TEXT    NOT NULL,
    sic       TEXT    NOT NULL,
    source    TEXT    CHECK (source IS NULL OR source IN ('listed', 'gone')),
    price     REAL    CHECK (price IS NULL OR price > 0),
    facts     TEXT    NOT NULL CHECK (json_valid(facts) AND json_type(facts) = 'object'),
    purchases TEXT,
    results   TEXT,
    UNIQUE (exam, kind, cik, accession),
    FOREIGN KEY (exam, part) REFERENCES reading_parts (exam, part),
    CHECK (price IS NULL OR source IS NOT NULL)
);

CREATE TRIGGER reading_events_no_update BEFORE UPDATE ON reading_events
BEGIN SELECT RAISE(ABORT, 'reading_events is append-only'); END;
CREATE TRIGGER reading_events_no_delete BEFORE DELETE ON reading_events
BEGIN SELECT RAISE(ABORT, 'reading_events is append-only'); END;

-- The text an event's question shows, its markup stripped and cut as registered.
CREATE TABLE reading_texts (
    event_id INTEGER PRIMARY KEY REFERENCES reading_events (event_id),
    text     TEXT    NOT NULL CHECK (trim(text) <> '')
);

CREATE TRIGGER reading_texts_no_update BEFORE UPDATE ON reading_texts
BEGIN SELECT RAISE(ABORT, 'reading_texts is append-only'); END;
CREATE TRIGGER reading_texts_no_delete BEFORE DELETE ON reading_texts
BEGIN SELECT RAISE(ABORT, 'reading_texts is append-only'); END;

-- The memory questions, drawn once.
CREATE TABLE reading_questions (
    exam       TEXT    NOT NULL CHECK (trim(exam) <> ''),
    quarter    TEXT    NOT NULL CHECK (quarter GLOB '[0-9][0-9][0-9][0-9]Q[1-4]'),
    seq        INTEGER NOT NULL CHECK (seq >= 1),
    sheet_date TEXT    NOT NULL CHECK (sheet_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    ticker     TEXT    NOT NULL CHECK (trim(ticker) <> ''),
    company    TEXT    NOT NULL CHECK (trim(company) <> ''),
    rose       INTEGER NOT NULL CHECK (rose IN (0, 1)),
    PRIMARY KEY (exam, quarter, seq)
) WITHOUT ROWID;

CREATE TRIGGER reading_questions_no_update BEFORE UPDATE ON reading_questions
BEGIN SELECT RAISE(ABORT, 'reading_questions is append-only'); END;
CREATE TRIGGER reading_questions_no_delete BEFORE DELETE ON reading_questions
BEGIN SELECT RAISE(ABORT, 'reading_questions is append-only'); END;

-- One event asked of the model under one setting (the first or the fallback). ``turn`` 2 is the
-- second pass. A call the provider refuses is not a row.
CREATE TABLE reading_calls (
    call_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id      INTEGER NOT NULL REFERENCES reading_events (event_id),
    provider      TEXT    NOT NULL CHECK (trim(provider) <> ''),
    model_id      TEXT    NOT NULL CHECK (trim(model_id) <> ''),
    setting       TEXT    NOT NULL CHECK (setting IN ('first', 'fallback')),
    turn          INTEGER NOT NULL CHECK (turn IN (1, 2)),
    status        TEXT    NOT NULL CHECK (status IN ('ok', 'invalid')),
    probability   REAL    CHECK (probability IS NULL OR (probability >= 0 AND probability <= 1)),
    output        TEXT    NOT NULL,
    error         TEXT,
    prompt_sha256 TEXT    NOT NULL CHECK (length(prompt_sha256) = 64),
    input_tokens  INTEGER NOT NULL CHECK (input_tokens >= 0),
    output_tokens INTEGER NOT NULL CHECK (output_tokens >= 0),
    cost_usd      REAL    NOT NULL CHECK (cost_usd >= 0),
    produced_at   TEXT    NOT NULL CHECK (produced_at GLOB
                      '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    record        TEXT    NOT NULL CHECK (record = 'replay'),
    UNIQUE (event_id, model_id, setting, turn),
    CHECK ((status = 'ok') = (error IS NULL)),
    CHECK ((status = 'ok') = (probability IS NOT NULL))
);

CREATE TRIGGER reading_calls_no_update BEFORE UPDATE ON reading_calls
BEGIN SELECT RAISE(ABORT, 'reading_calls is append-only'); END;
CREATE TRIGGER reading_calls_no_delete BEFORE DELETE ON reading_calls
BEGIN SELECT RAISE(ABORT, 'reading_calls is append-only'); END;

-- Each reading, made once, with the report it gave.
CREATE TABLE reading_reports (
    exam       TEXT    NOT NULL CHECK (trim(exam) <> ''),
    companies  TEXT    NOT NULL CHECK (companies IN ('all', 'small')),
    read_on    TEXT    NOT NULL CHECK (read_on GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    reading    TEXT    NOT NULL CHECK (reading IN ('go_on', 'stop', 'cannot_tell')),
    estimate   REAL,
    beats_fund INTEGER CHECK (beats_fund IS NULL OR beats_fund IN (0, 1)),
    report     TEXT    NOT NULL CHECK (trim(report) <> ''),
    PRIMARY KEY (exam, companies)
) WITHOUT ROWID;

CREATE TRIGGER reading_reports_no_update BEFORE UPDATE ON reading_reports
BEGIN SELECT RAISE(ABORT, 'reading_reports is append-only'); END;
CREATE TRIGGER reading_reports_no_delete BEFORE DELETE ON reading_reports
BEGIN SELECT RAISE(ABORT, 'reading_reports is append-only'); END;
