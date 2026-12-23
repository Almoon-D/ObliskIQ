-- 025_managed_nav_bound — whether a reading of a capped book was the account's own value because
-- the book's was above it (MASTER_PLAN §5.11, §5.15; DECISIONS D210). Such a reading does not hold
-- the owner's flows, so a later correction of one does not restate it. NULL: read before this was
-- recorded, and taken as not bound.
-- SPDX-License-Identifier: AGPL-3.0-or-later

ALTER TABLE managed_nav ADD COLUMN account_bound INTEGER
    CHECK (account_bound IS NULL OR account_bound IN (0, 1));
