# Special situations: how many, and what an exam on them would see (Session 41)

The counts and the power of `research/preregistrations/analyst-reads-events.md` (H20, DECISIONS D235), read on
2026-12-25. They are exploration (DECISIONS D64): no model is asked and nothing is said of how any kind of
event did beyond what the power needs. Run them in the project's environment, with every file but the two
results outside the repository:

1. A replay store: `obliskiq research replay load` with `OBLISK_DATA_DIR` set to a scratch directory (Yahoo's
   closes as quoted and total returns; it limits the rate after about 2,300 names, wait and run it again).
2. `python -I fetch.py <data dir> <last day>`: the SEC's bulk files, form index, insider data sets,
   fails-to-deliver files and full-text search, FINRA's daily volume, the world fund and the euro. About 4 GB and
   five minutes; it needs `SEC_USER_AGENT`.
3. `python -I events.py <data dir>`: the events, by the rules in its docstring, which H20 registers. Two minutes.
4. `python -I panel.py <data dir> <store.sqlite3> results/counts.json`: each event's price, facts and returns, gone
   companies included, and the counts. Half a minute.
5. `python power.py <data dir> results/power.json`: simulated models on those returns. A minute.
6. `python forward.py <data dir> results/forward.json`: the same models' favourites against the world fund, chosen each
   day with what was known by then (`analyst-reads-events-forward.md`, DECISIONS D242). Six minutes.

`counts.json` gives the SHA-256 of the list of events it counted. The SEC corrects its files and its search
index, so a later fetch can differ by a few events.

Left out after a look: Schedule 13D filings, strategic reviews and the parents of spin-offs. They are not in the
session's list, and the first adds returns so extreme that the exam would see less with them than without.
