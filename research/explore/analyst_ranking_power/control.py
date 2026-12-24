"""Whether H15's leak control can be read: per registered sheet, the share of the replay's
universe that has no ticker in the SEC's records today, so no price and no outcome.

Exploration (DECISIONS D64), never evidence. It is a floor of the not-evaluable share: a name with
a ticker and no close adds to it. A cohort past the registered limit is not evaluable whole, and a
side needs the registered minimum of cohorts. Nothing about any return is read.

Usage: python -I research/explore/analyst_ranking_power/control.py <repo> <dir of the store>
       <results.json>
"""

import json
import sys
from pathlib import Path

from obliskiq.config.loader import load_config
from obliskiq.research.replay.run import plan_of
from obliskiq.research.replay.sources import universe_at
from obliskiq.scoreboard.rules import load_locked_replay
from obliskiq.store import open_replay_store
from obliskiq.store.replay import names


def main() -> None:
    repo, data, out = (Path(a) for a in sys.argv[1:4])
    settings = load_config(repo / "config").settings
    spec = load_locked_replay(repo / "research/preregistrations/analyst-replay.md").spec
    limit = float(spec.outcome.not_evaluable_cohort_share)
    dates = plan_of(spec, settings).segments[0][1]
    months = settings.llm.replay.filer_lookback_months
    body: dict = {"limit": limit, "min_cohorts": spec.statistic.min_cohorts}
    with open_replay_store(settings, data) as store:
        known = names(store)
        for side in ("before", "after"):
            shares = {}
            for day in getattr(dates, side):
                universe = universe_at(store, day, lookback_months=months)
                missing = sum(cik not in known or known[cik].ticker is None for cik in universe)
                shares[day.isoformat()] = round(missing / len(universe), 4)
            within = sum(share <= limit for share in shares.values())
            body[side] = {"sheets": len(shares), "evaluable_at_most": within, "no_ticker": shares}
            print(
                f"{side}: {len(shares)} sheets, no ticker {min(shares.values()):.3f} to "
                f"{max(shares.values()):.3f}, at most {within} within {limit}"
            )
    out.write_text(json.dumps(body) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
