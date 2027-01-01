-- The board lot and the ISIN of each share on an exchange where every share has a lot of its own
-- (DECISIONS D242), as the exchange's list stated them. A later list that differs is a new row.

CREATE TABLE board_lots (
    exchange    TEXT NOT NULL CHECK (trim(exchange) <> ''),
    ticker      TEXT NOT NULL CHECK (trim(ticker) <> ''),
    lot         INTEGER NOT NULL CHECK (lot > 0),
    isin        TEXT NOT NULL CHECK (length(isin) = 12),
    known_at    TEXT NOT NULL CHECK (known_at GLOB
                    '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    PRIMARY KEY (exchange, ticker, known_at)
) WITHOUT ROWID;

CREATE TRIGGER board_lots_no_update BEFORE UPDATE ON board_lots
BEGIN SELECT RAISE(ABORT, 'board_lots is append-only'); END;
CREATE TRIGGER board_lots_no_delete BEFORE DELETE ON board_lots
BEGIN SELECT RAISE(ABORT, 'board_lots is append-only'); END;
