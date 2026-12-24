"""The names H16 would draw from, on each registered sheet date after the cutoff, with what
``power.py`` reads: the screen's score, 12-1 momentum, traded value and the real outcome.

Exploration (DECISIONS D64), never evidence. Everything comes from the harness: the replay's store
(``obliskiq research replay load``: the SEC's filings and Yahoo's closes), H15's locked dates,
horizon and not-evaluable rule, and the stock screen as of each sheet (``grid/stock_screen.py``).
A name's 12-1 momentum is its own chained return over the screen's trend window, twelve months to
one month back. It prints counts and nothing about how the screen or momentum did.

Usage: python -I research/explore/analyst_ranking_power/panel.py <repo> <dir of the replay's store>
       <out dir> <shard> <shards>
"""

import math
import pickle
import sys
from datetime import timedelta
from pathlib import Path

from obliskiq.cli.replay import _sessions, _span
from obliskiq.config.loader import load_config
from obliskiq.grid.stock_screen import _Screen, months_before, window_return
from obliskiq.research.replay.prices import cohort, stock_histories
from obliskiq.research.replay.run import plan_of
from obliskiq.scoreboard.rules import load_locked_replay
from obliskiq.store import open_replay_store
from obliskiq.store import stocks as stocks_repo


def main() -> None:
    repo, data, out = (Path(a) for a in sys.argv[1:4])
    shard, shards = int(sys.argv[4]), int(sys.argv[5])
    settings = load_config(repo / "config").settings
    spec = load_locked_replay(repo / "research/preregistrations/analyst-replay.md").spec
    plan = plan_of(spec, settings)
    span = _span(settings, plan)
    sessions = _sessions(settings, span)
    window = settings.sources.stocks.screen
    age = spec.outcome.max_mark_age_days
    found = {}
    with open_replay_store(settings, data) as store:
        histories = stock_histories(store)
        for index, day in enumerate(plan.segments[0][1].after):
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
            whole = cohort(
                store,
                histories,
                sheet=day,
                horizon=horizon,
                lookback_months=settings.llm.replay.filer_lookback_months,
                max_age_days=age,
                limit=spec.outcome.not_evaluable_cohort_share,
            )
            snapshot = stocks_repo.snapshot_as_of(store, as_of=day)
            assert snapshot is not None
            traded = {
                listing.ticker: value
                for listing, _, value in build._passing(stocks_repo.listed(store, snapshot))
            }
            rows = []
            for line in screen.lines:
                growth = whole.growth.get(line.ticker)
                rows.append(
                    {
                        "ticker": line.ticker,
                        "cik": ciks[line.ticker],
                        "score": line.score,
                        "momentum": window_return(bars.get(line.ticker, [])),
                        "traded": traded[line.ticker],
                        "growth": None if growth is None else math.log(growth),
                    }
                )
            found[day] = {
                "rows": rows,
                "passing": screen.passing,
                "not_evaluable_share": whole.not_evaluable_share,
                "kept": whole.benchmark is not None,
            }
            print(
                f"{day} {screen.status.value}: {screen.passing} pass the floors, {len(rows)} "
                f"ranked, {sum(r['momentum'] is not None for r in rows)} with momentum, "
                f"{sum(r['growth'] is not None for r in rows)} evaluable; cohort not evaluable "
                f"{whole.not_evaluable_share:.3f}",
                flush=True,
            )
    (out / f"panel_after_{shard}.pkl").write_bytes(pickle.dumps(found))


if __name__ == "__main__":
    main()
