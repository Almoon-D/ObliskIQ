# The hurdle: what the ideas must earn to match an index fund

The arithmetic behind `research/reports/index-hurdle.md`. Exploration (DECISIONS D64): no hypothesis
is tested, no model is asked, and no answer of H19 is read. Run them in the project's environment:

1. `holding.py <store> <results/holding.json>`: how many sessions an idea lives between its two levels,
   on the real prices of H19's **control** dates (2023-10 to 2024-11). The store is the exam's own
   (`obliskiq research replay load`), which holds the names the draw could take. Two seconds.
2. `hurdle.py <repo> <results/hurdle.json>`: the account against the index fund by reserve, share, cost
   and edge; the edge needed; the same by size of account in euros; what a "go on" is worth; Spain's
   new tax account. It prices an idea with the live gate's own code. Instant.

3. `bar.py <results/bar.json>`: what 50 % a year asks of the ideas, what a pass is worth with all the account in
   them, the share of the account each pass earns, and what borrowing would give. Instant.

Every assumption is a constant at the top of `hurdle.py` or `bar.py` with where it comes from.
