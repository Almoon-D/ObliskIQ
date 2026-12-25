"""How long an idea lives between its two levels, on real prices.

Exploration (DECISIONS D64), never evidence. The exam (H19) takes its smallest edge worth having
from a round trip spread over thirteen weeks. An idea of the thesis book leaves earlier when its
close reaches the target or the invalidation. This script takes the names H19 may draw on its
**control** dates (2023-10 to 2024-11), buys each at the first close after the sheet and leaves by
the levels or at the horizon. It reads prices alone: no sheet of the verdict, no model's answer.

Usage: python -I research/explore/index_hurdle/holding.py <the replay's store> <results.json>
"""

import json
import sqlite3
import sys
from pathlib import Path

import numpy as np

EXAM = "analyst-adds-recent"
CONTROL_END = "2025-01-01"  # H19's verdict window starts in 2026: never read here
HORIZON = 65  # sessions, thirteen weeks (research/preregistrations/idea-ledger.md, Power)
LEVELS = ((0.10, 0.20), (0.15, 0.30), (0.20, 0.40))  # loss at the invalidation, gain at the target


def paths(db: sqlite3.Connection) -> np.ndarray:
    """One row a (sheet, name): growth since the first close after the sheet, by session."""
    wanted: dict[str, list[str]] = {}
    for ticker, sheet in db.execute(
        "SELECT ticker, sheet_date FROM ranking_names WHERE exam = ? AND sheet_date < ?",
        (EXAM, CONTROL_END),
    ):
        wanted.setdefault(ticker, []).append(sheet)
    rows = []
    for ticker, sheets in wanted.items():
        bars = db.execute(
            "SELECT session, change FROM stock_bars WHERE symbol = ? ORDER BY session", (ticker,)
        ).fetchall()
        sessions = np.array([bar[0] for bar in bars])
        changes = np.array([np.nan if bar[1] is None else bar[1] for bar in bars], dtype=float)
        for sheet in sheets:
            first = int(np.searchsorted(sessions, sheet, side="right"))
            window = changes[first + 1 : first + 1 + HORIZON]
            if len(window) == HORIZON and not np.isnan(window).any():
                rows.append(np.cumprod(1 + window))
    return np.array(rows)


def main() -> None:
    store, out = Path(sys.argv[1]), Path(sys.argv[2])
    db = sqlite3.connect(f"file:{store}?mode=ro", uri=True)
    growth = paths(db)
    found: dict[str, object] = {
        "names_times_sheets": len(growth),
        "daily_volatility_median": round(
            float(np.median(np.diff(np.log(growth), axis=1).std(axis=1))), 4
        ),
        "horizon_sessions": HORIZON,
        "levels": [],
    }
    for loss, gain in LEVELS:
        hit = (growth <= 1 - loss) | (growth >= 1 + gain)
        reached = hit.any(axis=1)
        day = np.where(reached, hit.argmax(axis=1), HORIZON - 1)
        ending = growth[np.arange(len(growth)), day]
        found["levels"].append(
            {
                "loss": loss,
                "gain": gain,
                "invalidated": round(float((reached & (ending < 1)).mean()), 3),
                "target": round(float((reached & (ending > 1)).mean()), 3),
                "horizon": round(float((~reached).mean()), 3),
                "mean_sessions_held": round(float((day + 1).mean()), 1),
            }
        )
    out.write_text(json.dumps(found, indent=2) + "\n")
    print(json.dumps(found, indent=2))


if __name__ == "__main__":
    main()
