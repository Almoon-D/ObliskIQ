# The power of the analyst's exam (Session 37)

The scripts behind `research/reports/analyst-ranking-power.md` (H16, which could not tell) and the
power and cost of `research/preregistrations/analyst-adds.md` (H17, which takes its place) and of
`analyst-adds-sheet.md` (H18, the same exam with a whole sheet in a call) and `analyst-adds-recent.md`
(H19, on later dates with more names on each). They are exploration (DECISIONS D64): no model is
asked, and they print nothing about how any ranking or fact did. Run them in the project's environment
(`uv run python -I ...`), with every output outside the repository:

1. Fill a replay store: `obliskiq research replay load` with `OBLISK_DATA_DIR` set to a scratch
   directory (no cost; Yahoo limits the rate after about 2,300 names, wait and run it again).
2. `panel.py <repo> <store dir> <out dir> <shard> <shards>`: on H15's 86 sheets after the cutoff and
   every second one before it, the names the screen ranks with their facts and their real log growth
   over the 20 sessions. Four shards at once take about twelve minutes. With H19's file named last, on
   its 58 sheets.
3. `power.py <out dir> <results.json>` (H16) and `adds.py <out dir> <results.json>` (H17): the
   simulated models, the block bootstrap, the differences found and, for H17, how often each reading
   comes out at each true effect. Half a minute each. `adds.py ... 160` asks each sheet whole (H18);
   `adds.py ... 120 480` is H19's.
4. `cost.py <repo>` (H16) and `adds_cost.py <repo>` (H17 to H19): the worst case at the paid price.
5. `control.py <repo> <store dir> <results.json>`: how many of H15's cohorts its own limit lets
   be read, each side of the cutoff.

`results/` holds the outputs cited. `power.json` was computed on a panel that also left out about two
names a sheet; run again it moves no figure by more than a tenth of its multiple. Yahoo and the
SEC's ticker file serve today's listings, so a later load holds slightly different names.
