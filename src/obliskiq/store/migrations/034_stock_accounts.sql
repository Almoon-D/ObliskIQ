-- The stock screen's inputs for shares listed outside the SEC's exchanges (DECISIONS D241): one
-- value of a company's annual accounts as Yahoo served it. A later read that differs is a new row.

CREATE TABLE stock_accounts (
    symbol      TEXT NOT NULL CHECK (trim(symbol) <> ''),
    input       TEXT NOT NULL CHECK (trim(input) <> ''),
    period_end  TEXT NOT NULL CHECK (period_end GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    currency    TEXT NOT NULL CHECK (currency GLOB '[A-Z][A-Z][A-Z]'),
    value       REAL NOT NULL,
    known_at    TEXT NOT NULL CHECK (known_at GLOB
                    '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    PRIMARY KEY (symbol, input, period_end, known_at)
) WITHOUT ROWID;

CREATE TRIGGER stock_accounts_no_update BEFORE UPDATE ON stock_accounts
BEGIN SELECT RAISE(ABORT, 'stock_accounts is append-only'); END;
CREATE TRIGGER stock_accounts_no_delete BEFORE DELETE ON stock_accounts
BEGIN SELECT RAISE(ABORT, 'stock_accounts is append-only'); END;
