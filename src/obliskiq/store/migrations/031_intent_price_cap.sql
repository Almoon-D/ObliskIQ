-- 031_intent_price_cap — the most an entry may pay, from the idea it carries out (MASTER_PLAN §5.12,
-- DECISIONS D228): no reprice, and no order that follows it, goes above it.
--
-- Forward-only. Conventions as in 001_core and 002_orders (exact decimals as text).
-- SPDX-License-Identifier: AGPL-3.0-or-later

-- In the instrument's currency. NULL: none (a reserve position, an option, an exit, or an intent
-- stored before this migration).
ALTER TABLE intents ADD COLUMN price_cap TEXT
    CHECK (price_cap IS NULL OR (role = 'entry' AND CAST(price_cap AS REAL) > 0));

-- Like the rest of an intent's identity, its cap never changes once it is stored.
CREATE TRIGGER intents_price_cap_fixed BEFORE UPDATE OF price_cap ON intents
BEGIN
    SELECT RAISE(ABORT, 'an intent''s price cap never changes');
END;
