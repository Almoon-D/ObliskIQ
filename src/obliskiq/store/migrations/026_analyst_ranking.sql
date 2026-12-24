-- 026_analyst_ranking — what the analyst's models add to the facts they are shown (H17,
-- research/preregistrations/analyst-adds.md; DECISIONS D214). In the replay's own store file
-- (llm.replay.store_file), its record 'replay': never pooled with the forward one, and read by
-- no other registration's grading. Each sheet date's names in the draw's order with the facts as
-- they stood, fixed before any call; each batch asked of a model, once or a second time; and the
-- memory probe's answers, whose questions are this exam's own. ``exam`` is the registration's id.
--
-- Conventions as in 001_core (dates 'YYYY-MM-DD', stamps 'YYYY-MM-DDTHH:MM:SSZ'). Every table is a
-- record: append-only, enforced by trigger.
-- SPDX-License-Identifier: AGPL-3.0-or-later

CREATE TABLE ranking_names (
    exam       TEXT    NOT NULL CHECK (trim(exam) <> ''),
    sheet_date TEXT    NOT NULL CHECK (sheet_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    place      INTEGER NOT NULL CHECK (place >= 1),
    cik        INTEGER NOT NULL CHECK (cik > 0),
    ticker     TEXT    NOT NULL CHECK (trim(ticker) <> ''),
    name       TEXT    NOT NULL CHECK (trim(name) <> ''),
    industry   TEXT    NOT NULL CHECK (trim(industry) <> ''),
    score      REAL    NOT NULL,
    facts      TEXT    NOT NULL CHECK (json_valid(facts) AND json_type(facts) = 'array'),
    PRIMARY KEY (exam, sheet_date, place),
    UNIQUE (exam, sheet_date, cik)
) WITHOUT ROWID;

CREATE TRIGGER ranking_names_no_update BEFORE UPDATE ON ranking_names
BEGIN SELECT RAISE(ABORT, 'ranking_names is append-only'); END;
CREATE TRIGGER ranking_names_no_delete BEFORE DELETE ON ranking_names
BEGIN SELECT RAISE(ABORT, 'ranking_names is append-only'); END;

-- One batch asked of a model under one setting (the first or the fallback). ``turn`` 2 is the
-- second pass. A call the provider refuses is not a row. ``answers`` maps a company to the
-- probability it was given.
CREATE TABLE ranking_calls (
    call_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    exam          TEXT    NOT NULL CHECK (trim(exam) <> ''),
    provider      TEXT    NOT NULL CHECK (trim(provider) <> ''),
    model_id      TEXT    NOT NULL CHECK (trim(model_id) <> ''),
    setting       TEXT    NOT NULL CHECK (setting IN ('first', 'fallback')),
    sheet_date    TEXT    NOT NULL CHECK (sheet_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    batch         INTEGER NOT NULL CHECK (batch >= 1),
    turn          INTEGER NOT NULL CHECK (turn IN (1, 2)),
    status        TEXT    NOT NULL CHECK (status IN ('ok', 'invalid')),
    asked         INTEGER NOT NULL CHECK (asked >= 1),
    answers       TEXT    NOT NULL CHECK (json_valid(answers) AND json_type(answers) = 'object'),
    output        TEXT    NOT NULL,
    error         TEXT,
    prompt_sha256 TEXT    NOT NULL CHECK (length(prompt_sha256) = 64),
    input_tokens  INTEGER NOT NULL CHECK (input_tokens >= 0),
    output_tokens INTEGER NOT NULL CHECK (output_tokens >= 0),
    cost_usd      REAL    NOT NULL CHECK (cost_usd >= 0),
    produced_at   TEXT    NOT NULL CHECK (produced_at GLOB
                      '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    record        TEXT    NOT NULL CHECK (record = 'replay'),
    UNIQUE (exam, model_id, setting, sheet_date, batch, turn),
    CHECK ((status = 'ok') = (error IS NULL)),
    CHECK (status = 'ok' OR answers = '{}')
);

CREATE TRIGGER ranking_calls_no_update BEFORE UPDATE ON ranking_calls
BEGIN SELECT RAISE(ABORT, 'ranking_calls is append-only'); END;
CREATE TRIGGER ranking_calls_no_delete BEFORE DELETE ON ranking_calls
BEGIN SELECT RAISE(ABORT, 'ranking_calls is append-only'); END;

-- One question of this exam's memory probe and the model's answer, as replay_probes keeps H15's.
CREATE TABLE ranking_probes (
    probe_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    exam          TEXT    NOT NULL CHECK (trim(exam) <> ''),
    provider      TEXT    NOT NULL CHECK (trim(provider) <> ''),
    model_id      TEXT    NOT NULL CHECK (trim(model_id) <> ''),
    quarter       TEXT    NOT NULL CHECK (quarter GLOB '[0-9][0-9][0-9][0-9]Q[1-4]'),
    seq           INTEGER NOT NULL CHECK (seq >= 1),
    sheet_date    TEXT    NOT NULL CHECK (sheet_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    ticker        TEXT    NOT NULL CHECK (trim(ticker) <> ''),
    rose          INTEGER NOT NULL CHECK (rose IN (0, 1)),
    status        TEXT    NOT NULL CHECK (status IN ('ok', 'invalid')),
    probability   REAL    CHECK (probability IS NULL OR (probability >= 0 AND probability <= 1)),
    error         TEXT,
    input_tokens  INTEGER NOT NULL CHECK (input_tokens >= 0),
    output_tokens INTEGER NOT NULL CHECK (output_tokens >= 0),
    cost_usd      REAL    NOT NULL CHECK (cost_usd >= 0),
    produced_at   TEXT    NOT NULL CHECK (produced_at GLOB
                      '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    record        TEXT    NOT NULL CHECK (record = 'replay'),
    UNIQUE (exam, model_id, quarter, seq),
    CHECK ((status = 'ok') = (probability IS NOT NULL)),
    CHECK (status = 'ok' OR (error IS NOT NULL AND trim(error) <> ''))
);

CREATE TRIGGER ranking_probes_no_update BEFORE UPDATE ON ranking_probes
BEGIN SELECT RAISE(ABORT, 'ranking_probes is append-only'); END;
CREATE TRIGGER ranking_probes_no_delete BEFORE DELETE ON ranking_probes
BEGIN SELECT RAISE(ABORT, 'ranking_probes is append-only'); END;
