# The power of H16 (Session 37)

The scripts behind `research/reports/analyst-ranking-power.md`. They are exploration (DECISIONS
D64): no model is asked, and they print nothing about how the screen or momentum did. Run them in
the project's environment (`uv run python -I ...`), with every output outside the repository:

1. Fill a replay store: `obliskiq research replay load` with `OBLISK_DATA_DIR` set to a scratch
   directory (no cost; Yahoo limits the rate after about 2,300 names, wait and run it again).
2. `panel.py <repo> <store dir> <out dir> <shard> <shards>`: for each of H15's 86 sheets after
   the cutoff, the names the screen ranks with their score, 12-1 momentum, traded value and real
   log growth over the 20 sessions. Four shards at once take about eight minutes.
3. `power.py <out dir> <results.json>`: the simulated rankers, the block bootstrap and the
   differences found with probability 0.5 and 0.8, in rank correlation and in H15's unit. Half a
   minute.
4. `cost.py <repo>`: the worst case of the paid run by names a sheet and output cap.
5. `control.py <repo> <store dir> <results.json>`: how many of H15's cohorts its own limit lets
   be read, each side of the cutoff.

`results/power.json` and `results/control.json` are the outputs the report cites. Yahoo and the
SEC's ticker file serve today's listings, so a later load holds slightly different names.
