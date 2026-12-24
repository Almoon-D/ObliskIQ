-- 029_live_check_spreads — the spread each live check was priced with, and where it came from
-- (MASTER_PLAN §5.5, DECISIONS D224).
--
-- spread is the quote's bid-ask spread over its mid; NULL when no quote could be trusted and the
-- cost model's assumption stood. spread_basis says which quote, or why none; NULL when no round
-- trip was priced, and on the checks written before this migration.
--
-- Forward-only. Conventions as in 001_core (a Decimal as TEXT holding its exact digits).
-- SPDX-License-Identifier: AGPL-3.0-or-later

ALTER TABLE thesis_live_checks ADD COLUMN spread TEXT
    CHECK (spread IS NULL OR CAST(spread AS REAL) > 0);
ALTER TABLE thesis_live_checks ADD COLUMN spread_basis TEXT
    CHECK (spread_basis IS NULL OR trim(spread_basis) <> '');
