# The analyst against simple rankings: could the test tell?

Session 37, Step 1 (DECISIONS D154, D212, D213). Computed on 2026-12-23, before any call to a
model. **Outcome: stop, do not build.** Session 37's rule asks that the test find a difference at
least three times finer than H15's 0.032 a call, so 0.0107. At the 120 names a sheet its budget
allows, it finds 0.0149: **2.1 times finer**. Asking about all 1,300 names gives 2.4. H16 is not
pre-registered in this form and nothing was spent. This report asks no model, states nothing about
how the screen or momentum did, and is not evidence for or against the analyst (D64).

## The design it measured

As Session 37 fixes it, over H15's locked dates, horizon and rules
(`research/preregistrations/analyst-replay.md`):

- **Sheets.** The 86 Mondays after the training cutoff, 2025-03-03 to 2026-10-19; the outcome is a
  name's return over the next 20 sessions.
- **Names.** On each sheet, among those the screen ranks and momentum can (1,267 to 1,378 ranked),
  the first N by the hash of a seed, the date and the company. No name is chosen by its outcome.
- **Statistic.** Each week, the rank correlation (IC) of the model's answers with the outcomes less
  the screen score's, and less 12-1 momentum's, on the same names. The mean of the weeks with
  Newey–West errors at 4 lags, each end at 0.05 as in H15, halved for the two models. **Go on**
  needs the lower bound of both differences above zero.
- **Unit.** An IC is turned into H15's unit, the excess log return of a pick, by what the same
  skill adds to the mean outcome of the ranker's top fifth (0.27 a unit of IC).

The returns, scores and momentum are the real ones, from the replay's own loaders. The ranker is
simulated: a small skill (an IC of 0.05) and an opinion of its own. The case that governs, chosen
before the real data were read, keeps one opinion a name through the window, as a model at
temperature 0 asked nearly the same question each week would. The weekly differences are centred,
then resampled in blocks of 8 weeks.

## What it finds

Two models, 4 lags. "Found half the time" and "four times in five" are the true differences, in
excess return a pick, at which the test says "go on" that often.

| Names a sheet | Found half the time | Four times in five | Finer than H15 | Finds H15's θ (0.005) |
|---|---|---|---|---|
| 80 | 0.0168 | 0.0232 | 1.9 × | 4 % |
| **120** | **0.0149** | **0.0205** | **2.1 ×** | **4 %** |
| 160 | 0.0137 | 0.0191 | 2.3 × | 5 % |
| 200 | 0.0133 | 0.0184 | 2.4 × | 5 % |
| 300 | 0.0137 | 0.0187 | 2.3 × | 6 % |
| every name (about 1,290) | 0.0133 | 0.0183 | 2.4 × | 7 % |

- **Other rankers.** At 120 names: a new opinion every week 2.2 ×; one leaning on size 2.4 ×; one
  leaning on momentum 2.5 ×. Among the two-model cells only one reaches 3, by a hair: the
  momentum-leaning ranker asked about every name, about eleven times the calls the cap allows.
- **One model alone** (no adjustment): 2.5 × at 120 names, 2.8 × at 200 or at every name. Only
  rankers that lean on size or momentum reach 3.0 to 3.6, from 160 names up.
- **6 or 8 lags** instead of 4 move no figure by more than 0.1.
- **Two subsets** of the prices, read while they loaded (705 and 1,984 listed names), gave 2.0
  and 2.1 at 120 names.

## Why more names do not help

The statistic subtracts each ranking's own good and bad weeks. Those are swings of the whole
market between styles, and they do not average out over names: the weekly difference from the
screen has a standard deviation of 0.18 at 120 names and still 0.14 at every name. With 86
overlapping weeks that is the floor.

It has a second fault. When the model is exactly as good as a ranking, one difference's interval
clears zero about 8 % of the time instead of 2.5 %: the overlap and the styles' persistence
are more than Newey–West corrects. Both at once ("go on") stays at 0.4 %; "worse than either"
("stop") comes out 6 to 9 % of the time by chance.

## The question that could be answered

Not registered, and measured on the same simulation: **does the model know something the two
rankings do not?** Each week, the rank correlation of its answers with the outcomes once both are
cleared of the screen's score and of momentum (a partial correlation). It does not carry the
rankings' own weeks.

| Names a sheet | Found half the time | Finer than H15 | Finds H15's θ | False "yes" (2.5 % intended) |
|---|---|---|---|---|
| 120 | 0.0054 | 6.0 × | 45 % | 3.0 % |
| 160 | 0.0045 | 7.2 × | 58 % | 3.2 % |
| 200 | 0.0040 | 8.0 × | 67 % | 3.5 % |

A ranker leaning on size does a little worse (5.4 × at 120, 6.5 × at 160). It is a different
question: a model can add something to the rankings and still rank worse alone. That is the one
that matters for the thesis book, because the screen already orders the names it is shown and
costs nothing. Taking it changes the statistic D212 chose and the three readings, so it needs a
new prompt and its own pre-registration. The conversion to excess return a pick is approximate
here: it is the plain rank correlation's.

## The cost, for whichever question

Worst case of one run on both models over 172 sheets, the memory probe included: every batch of 40
names at its full output and asked twice. Google's prices read on 2026-12-23; Gemini 3.8 Flash
doubles on 2027-01-01. The cap is USD 50 (D212).

| Names a sheet | Flash's output cap | USD to 2026-12-31 | USD from 2027-01-01 |
|---|---|---|---|
| 120 | 2,048 | 18.9 | 32.6 |
| 120 | 3,072 | 23.6 | 42.1 |
| 120 | 4,096 | 28.4 | 51.6 |
| 160 | 2,048 | 24.4 | 42.2 |
| 160 | 3,072 | 30.8 | 54.9 |
| 200 | 2,048 | 30.0 | 51.8 |

Gemini 3.1 Flash-Lite alone costs 6.7 at 160 names. Two things are not known: whether 2,048 tokens
hold Flash's thinking (it cannot be turned off) and 40 answers; and Flash-Lite shuts down on
2027-05-07, so a verdict on it lasts until then.

## A fault found in H15's leak control

H15 reads a cohort only if at most 35 % of its names are not evaluable, and a side only with 26
cohorts. Of the companies filing at each date, the share with no ticker in the SEC's records today
(so no price) is 18 to 28 % after the cutoff, and **31 to 41 % before it**: at most **25 of the 86**
control cohorts can be read. The control can never be read, so "remembering" can never be told by
it; the memory probe still works. H16 was to take the control unchanged. H15 is locked and is not
edited; whatever is registered next must fix the control's rule first (`results/control.json`).

## What this cannot say

- The ranker is simulated. A model whose opinions move with the market's styles in another way
  would give other figures; the four tried run from 2.1 to 2.5 at 120 names.
- Prices are Yahoo's, read once: names it no longer serves have none, so the panel leans to
  survivors, as H15 says of itself. 4,696 of the 4,699 listed names loaded.
- The figures hold for these 86 weeks; more weeks narrow every one of them, slowly.

Reproduce: `research/explore/analyst_ranking_power/` (README there). Not investment advice.
