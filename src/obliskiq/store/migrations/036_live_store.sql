-- The store of the live account (DECISIONS D245): that this store was started for real money, and
-- what the paper account's store said of its own record when it was read for it.

CREATE TABLE live_store (
    singleton   INTEGER PRIMARY KEY CHECK (singleton = 1),
    started_at  TEXT NOT NULL CHECK (started_at GLOB
                    '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    started_by  TEXT NOT NULL CHECK (trim(started_by) <> ''),
    version     TEXT NOT NULL CHECK (trim(version) <> '')
);

CREATE TRIGGER live_store_no_update BEFORE UPDATE ON live_store
BEGIN SELECT RAISE(ABORT, 'live_store never changes'); END;
CREATE TRIGGER live_store_no_delete BEFORE DELETE ON live_store
BEGIN SELECT RAISE(ABORT, 'live_store never changes'); END;

-- One reading of the paper account's record; the latest counts. criteria: the promotion gate's,
-- each with its name, whether it is met (null: unmeasured) and why. idea_days: by model of the
-- analyst, the days on which the paper account held one of its ideas.
CREATE TABLE paper_evidence (
    evidence_id INTEGER PRIMARY KEY AUTOINCREMENT,
    read_at     TEXT NOT NULL CHECK (read_at GLOB
                    '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    version     TEXT NOT NULL CHECK (trim(version) <> ''),
    criteria    TEXT NOT NULL CHECK (json_valid(criteria) AND json_type(criteria) = 'array'),
    idea_days   TEXT NOT NULL CHECK (json_valid(idea_days) AND json_type(idea_days) = 'object')
);

CREATE TRIGGER paper_evidence_no_update BEFORE UPDATE ON paper_evidence
BEGIN SELECT RAISE(ABORT, 'paper_evidence is append-only'); END;
CREATE TRIGGER paper_evidence_no_delete BEFORE DELETE ON paper_evidence
BEGIN SELECT RAISE(ABORT, 'paper_evidence is append-only'); END;
