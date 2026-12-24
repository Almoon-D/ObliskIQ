-- 026_live_checks — what real money would have done with an idea shadow or paper approved
-- (thesis.max_round_trip_cost; MASTER_PLAN §5.5, DECISIONS D216): the size the live account would
-- have given it, what its round trip would have cost, and the gate's reason when it would have
-- refused it. The idea trades and is graded either way.
--
-- Conventions as in 001_core (money as TEXT holding a Decimal's exact digits, stamps
-- 'YYYY-MM-DDTHH:MM:SSZ'). Append-only, enforced by trigger.
-- SPDX-License-Identifier: AGPL-3.0-or-later

-- One row a thesis, written with its approval. code is NULL when real money would have opened it.
-- cost is the round trip's share of the position with the money converted each way, cost_held with
-- the currency already held; NULL when the size buys no unit or a part has no price.
-- code_held is the gate's reason in that second case, NULL when it would have opened.
CREATE TABLE thesis_live_checks (
    thesis_id  INTEGER PRIMARY KEY REFERENCES theses (thesis_id),
    mode       TEXT NOT NULL CHECK (mode IN ('shadow', 'paper')),
    size_base  TEXT NOT NULL CHECK (CAST(size_base AS REAL) >= 0),
    quantity   TEXT NOT NULL CHECK (CAST(quantity AS REAL) >= 0),
    code       TEXT CHECK (code IS NULL OR trim(code) <> ''),
    code_held  TEXT CHECK (code_held IS NULL OR trim(code_held) <> ''),
    reason     TEXT NOT NULL CHECK (trim(reason) <> ''),
    cost       TEXT CHECK (cost IS NULL OR CAST(cost AS REAL) >= 0),
    cost_held  TEXT CHECK (cost_held IS NULL OR CAST(cost_held AS REAL) >= 0),
    known_at   TEXT NOT NULL CHECK (known_at GLOB
                   '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z')
);

CREATE INDEX ix_thesis_live_checks_known ON thesis_live_checks (known_at, thesis_id);

CREATE TRIGGER thesis_live_checks_no_update BEFORE UPDATE ON thesis_live_checks
BEGIN SELECT RAISE(ABORT, 'thesis_live_checks is append-only'); END;
CREATE TRIGGER thesis_live_checks_no_delete BEFORE DELETE ON thesis_live_checks
BEGIN SELECT RAISE(ABORT, 'thesis_live_checks is append-only'); END;
