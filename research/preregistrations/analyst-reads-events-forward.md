---
# H20's favourites against the world fund, chosen each day with what was known by then (DECISIONS D62,
# D235, D242; MASTER_PLAN §5.5, §5.9). Merged in its own pull request, with no version change, before H20
# asks its first question; its lock follows with the code that reads it. Nothing here may change after the
# merge: a change is a new pre-registration with a new id.
id: analyst-reads-events-forward
title: Whether the filings H20's model likes best, chosen on their day, beat the world fund
kind: forward_fund_yardstick
# No hypothesis, trial or verdict of its own: a second yardstick of the fund for this exam.
hypothesis: H20
yardstick_of:
  preregistration: analyst-reads-events.md
  sha256: ccbdbc3b2202fd314a1e60e85db0e303ca571d936a16b31d9cb78834586e0c26
rule:
  code: research/explore/special_situations/forward.py
  sha256: 950fe01bf61e9d8f7e63c79fec40f22c24a3c6a44fe82cfe41fb27d56df23887
  # The events of H20's reading that were asked about and have a valid answer, with or without an outcome.
  among: answered_events_of_the_reading
  known_on: {spin: entry, exit: entry, every_other_kind: filing_date}
  compared_with: every_one_known_by_that_day_that_day_included
  least_events: 100
  rank: among_those_events
  cleared_of: [kind, industry, value, traded, last_month, momentum, volatility, book, filing_day]
  industry_events: 10
  picked: among_the_greatest_fifth_of_what_is_left
outcome:
  # Entry, sessions, closes, fund, currency and round trip are H20's.
  measure: mean_over_the_picks_in_euros_less_the_fund_less_the_round_trip
  not_counted: [quarter_trimmed_by_h20s_probe, no_outcome]
  min_picks_graded: "0.9"
answers:
  beats: mean_above_zero
  does_not_beat: anything_else
groups: [all, small]
made_with: h20s_reading_of_the_same_group
beside: [picks, before_costs, each_month_alike, since_weights_were_public, cost_model_by_size, shared_with_h20s_fifth]
real_money_needs: [h20s_own_yardstick_of_the_fund, this_one]
never: [h20s_reading, capital, size, slot, h13, h14, h15, h19, pooled_records]
trials_added: 0
calls_added: 0
power:
  beats_at_theta: {all: "0.28", small: "0.46"}
  beats_at_the_bar: {all: "0.98", small: "0.98"}
  beats_with_no_edge_at_most: "0.07"
---

# Whether H20's favourites, chosen on their day, beat the world fund

A comparison added to H20 (`analyst-reads-events.md`), which stays as it is, word for word. H20 asks a model
about companies' filings and compares the fifth it likes best with a world index fund. This file fixes, before
H20 asks anything, how the same comparison is made with a list that could have been bought. Not investment
advice.

## Why

H20 draws its fifth from the whole window at once. Each answer is ranked among its month's, cleared with a fit
over every event, and the best fifth of some 2,440 is taken at the end. So what the model says of a filing of
October can take one of March off the list. That is sound for H20's question, whether the answers go with what
happened. It is not a list anybody could have bought in March. An outside review of the code said so on
2026-12-30, and the code bears it out: in simulated models, 12 to 21 of every 100 picks made on the day are not
in H20's fifth.

Real money waits for that comparison, so it must be one that money could have followed.

## The rule

An event is **known** on its filing date. A spin-off and an exit from bankruptcy are known on the day of the
first close the share ever has, because their facts need its price.

On the day an event is known:

1. Take every event of the reading known by then, that day's included, that was asked about and has a valid
   answer. Whether it has an outcome is not looked at. Under 100 of them, nothing is picked.
2. Rank their answers among them, equal ones sharing the mean of their ranks.
3. Clear those ranks, by least squares over those events alone, of a constant, the kind of event, the industry
   (two digits of its code, when it has ten of them) and the ranks of the seven facts, with a mark where one is
   missing.
4. The event is a **pick** when what is left of its answer is among the greatest fifth of them (their number
   divided by five, rounded down; one equal to the last counts).

No outcome enters the choice, and nothing that comes later changes it. The code is `forward.py`'s `Forward`, at the
hash above.

## The comparison

As in H20: each pick from its entry, held 65 sessions, in euros and after a round trip of 2 %, less the world
fund (EUNL) over the same sessions. The figure is the mean over the picks. A pick in a quarter that H20's memory
probe trims does not count, though its answer stays among those the later ones are compared with. A pick with no
outcome is left out and counted.

| Answer | When |
|---|---|
| **It beats the fund** | the mean is above zero, and nine in ten of the picks that count have an outcome |
| **It does not** | anything else: a mean of zero or less, no pick, or H20 not evaluable |

It is made with each of H20's two readings, on that reading's own events, on the same day and not before.

## What it changes

- **Nothing of H20.** Its reading, its threshold and its own comparison with the fund are as registered, and the
  report gives both comparisons side by side.
- **It can only hold money back.** H20 says no real money is proposed unless its fifth beats the fund. That stands,
  and this comparison must say so too. A "yes" here opens nothing by itself, so no trial is added and no
  threshold moves.
- **If the model goes to paper after a "go on", it chooses by this rule**, so that what was compared is what is
  bought. Another rule needs a comparison of its own, registered first.

## What it would see

On the counted events' real returns and a simulated model (`results/forward.json`), before any call:

| True edge a pick, 65 sessions, before costs | All: beats | H20's own | H20 "go on" and both beat | Small: beats | H20's own | H20 "go on" and both beat |
|---|---|---|---|---|---|---|
| none | 0 % | 0 % | 0 % | 3 % | 3 % | 0 % |
| 3.6 % (θ) | 28 % | 30 % | 18 % | 46 % | 56 % | 37 % |
| **7.2 % (the 50 % bar)** | **98 %** | 99 % | 97 % | **98 %** | 99 % | 97 % |
| 13 % | 100 % | 100 % | 100 % | 100 % | 100 % | 100 % |

- **The list H20 takes flatters the model, but little:** by 0.2 points a pick at θ in companies of all sizes and 0.5
  at the bar; in small ones by 0.1 and 0.3.
- **An edge that only pays for its trading seldom gets through**, as H20 already says. One as large as the owner's bar
  needs almost always does.
- Opinions of its own (a taste for industries, a lean on size, last month or volatility, five different answers only)
  give 97 to 99 % at the bar for "go on" and both; a skill that changes from month to month by as much as its mean,
  82 and 87 %. With no edge, this comparison alone says yes 7 % of the time at most, and with a "go on" and H20's
  own, 0.4 %.
- **What was seen before this was written:** H20's counts and the same real returns. No model was asked. The first
  hundred events and the window that grows were chosen on these simulations, among windows of 92 and 182 days and a
  start at 250: at the bar all were within 2 points in 100 of each other.

## Reported beside, never decisive

- The number of picks, and how many are in H20's fifth too.
- The mean before costs, and with each month's picks given the same money.
- The picks filed since the model's weights were public (3 April 2026), apart: those cannot be memory.
- The cost model's round trip for ideas of EUR 345 and EUR 10,000, in place of the 2 %.
- In the second report, companies of all sizes again.

## What it cannot say

- **It is a mean over the picks, not an account.** There are some 25 a month in all sizes and 14 in small ones, so
  about 75 and 40 would be held at once. A book of eight holds a few of them, and its luck is not in the figure.
- The model is asked in 2027, and before its weights were public nobody could have asked it. One that only remembers
  beats the fund here too: H20's condition on the filings since then is what stops it (19 in 100 get through at most).
- A company's industry code is the one the SEC shows when the files are read, not the day's.
- Taxes are not counted, and the prices have H20's limits.
