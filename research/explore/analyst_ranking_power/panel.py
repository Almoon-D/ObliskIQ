"""The names the exam would draw from, on each registered sheet date, with what ``power.py`` and
``adds.py`` read: the facts the question shows, two it does not, and the real outcome.

Exploration (DECISIONS D64), never evidence. Everything comes from the harness: the replay's store
(``obliskiq research replay load``: the SEC's filings and Yahoo's closes), H15's locked dates and
horizon, and the stock screen as of each sheet (``grid/stock_screen.py``). A name's 12-1 momentum
is its own chained return over the screen's trend window, twelve months to one month back; its
volatility and last month's return are of its daily changes to the sheet date. The sheets are H15's
86 after the cutoff and every second one of its 86 before it, or those of the exam's registration
named last (H19). It prints counts and nothing about how any ranking did.

Usage: python -I research/explore/analyst_ranking_power/panel.py <repo> <dir of the replay's store>
       <out dir> <shard> <shards> [<the exam's registration>]
"""

import math
import pickle
import statistics
import sys
from bisect import bisect_right
from datetime import date, timedelta
from pathlib import Path

from obliskiq.config.loader import load_config
from obliskiq.grid.stock_screen import _Screen, months_before, window_return
from obliskiq.research.prereg import load_any
from obliskiq.research.replay.prices import History, Sessions, stock_histories
from obliskiq.research.replay.run import plan_of
from obliskiq.scoreboard.rules import load_locked_replay
from obliskiq.store import open_replay_store
from obliskiq.store import stocks as stocks_repo

VOLATILITY_SESSIONS = 63
MONTH_SESSIONS = 21
MIN_CHANGES = 40


def recent_changes(history: History, day: date) -> list[float]:
    end = bisect_right(history.sessions, day)
    changes = history.log_changes[max(0, end - VOLATILITY_SESSIONS) : end]
    return [change for change in changes if not math.isnan(change)]


def main() -> None:
    repo, data, out = (Path(a) for a in sys.argv[1:4])
    shard, shards = int(sys.argv[4]), int(sys.argv[5])
    settings = load_config(repo / "config").settings
    spec = load_locked_replay(repo / "research/preregistrations/analyst-replay.md").spec
    if len(sys.argv) > 6:
        exam = load_any(Path(sys.argv[6])).spec
        after, before = exam.dates.after.days, exam.dates.before.days
    else:
        dates = plan_of(spec, settings).segments[0][1]
        after, before = dates.after, dates.before[1::2]
    first = min(*after, *before)
    sessions = Sessions(settings.llm.replay.session_venue, first, date.today())
    window = settings.sources.stocks.screen
    age = spec.outcome.max_mark_age_days
    sheets = [("after", day) for day in after] + [("before", day) for day in before]
    found: dict[str, dict] = {"after": {}, "before": {}}
    with open_replay_store(settings, data) as store:
        histories = stock_histories(store)
        for index, (side, day) in enumerate(sheets):
            if index % shards != shard:
                continue
            build = _Screen(store, settings, day)
            screen = build.build()
            ciks = stocks_repo.symbol_ciks(store, as_of=day)
            start = months_before(day, window.trend_months)
            end = months_before(day, window.skip_months)
            wanted = {line.ticker for line in screen.lines}
            bars: dict[str, list] = {}
            for bar in stocks_repo.bars_since(store, since=start + timedelta(days=1), as_of=day):
                if bar.symbol in wanted and bar.session <= end:
                    bars.setdefault(bar.symbol, []).append(bar)
            horizon = sessions.horizon(day, spec.outcome.horizon_sessions)
            assert horizon is not None
            snapshot = stocks_repo.snapshot_as_of(store, as_of=day)
            assert snapshot is not None
            traded = {
                listing.ticker: value
                for listing, _, value in build._passing(stocks_repo.listed(store, snapshot))
            }
            rows = []
            for line in screen.lines:
                history = histories[line.ticker]
                growth = history.growth(*horizon, max_age_days=age)
                changes = recent_changes(history, day)
                enough = len(changes) > MIN_CHANGES
                rows.append(
                    {
                        "ticker": line.ticker,
                        "cik": ciks[line.ticker],
                        "division": line.division,
                        "score": line.score,
                        "earnings_yield": line.earnings_yield,
                        "gross_profitability": line.gross_profitability,
                        "industry_trend": line.industry_trend,
                        "momentum": window_return(bars.get(line.ticker, [])),
                        "traded": traded[line.ticker],
                        "volatility": statistics.pstdev(changes) if enough else None,
                        "last_month": sum(changes[-MONTH_SESSIONS:]) if enough else None,
                        "growth": None if isinstance(growth, str) else math.log(growth),
                    }
                )
            found[side][day] = {"rows": rows}
            print(
                f"{side} {day} {screen.status.value}: {screen.passing} pass the floors, "
                f"{len(rows)} ranked, {sum(r['momentum'] is not None for r in rows)} with "
                f"momentum, {sum(r['growth'] is not None for r in rows)} with an outcome",
                flush=True,
            )
    for side, sheets_found in found.items():
        (out / f"panel_{side}_{shard}.pkl").write_bytes(pickle.dumps(sheets_found))


if __name__ == "__main__":
    main()
