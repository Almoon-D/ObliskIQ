---
# H19, what the analyst's models add to the facts they are shown, on dates after their real cutoff
# (DECISIONS D62, D63, D212, D214, D217, D221; MASTER_PLAN §5.9, §5.10). It takes H18's place, whose
# dates its models could know. Merged in its own pull request, with no version change, before any of
# its calls is made; its lock follows with the code that reads it. Nothing here may change after the
# merge: a change is a new pre-registration with a new id.
id: analyst-adds-recent
title: What the analyst's models know about a share beyond the simple facts, after March 2026
kind: analyst_ranking
hypothesis: H19
mechanism: >-
  Free rules already order shares by cheapness, quality, trend, size, volatility and last month's
  return. A language model has also read about the companies themselves. If that reading holds
  something the price does not, the part of its answers that those facts do not explain is related
  to the part of the later returns that they do not explain either. If it only repeats the facts,
  or remembers what happened, that relation is nothing, or is there before the training cutoff and
  gone after it.
citation: >-
  On the statistic: Fama and MacBeth (1973), Journal of Political Economy 81(3); Newey and West
  (1987), Econometrica 55(3). On the facts cleared: Jegadeesh and Titman (1993), Journal of Finance
  48(1); Novy-Marx (2013), Journal of Financial Economics 108(1); Ang, Hodrick, Xing and Zhang
  (2006), Journal of Finance 61(1); Jegadeesh (1990), Journal of Finance 45(3). On models: Lopez-Lira
  and Tang (2023), working paper, who needed the day's headlines, which this exam does not show. On
  memory: Glasserman and Lin (2023); Sarkar and Vafa (2024), working papers.
universe: >-
  On each sheet date, the US common stocks the replay's screen ranks (they pass the account's floors
  and have every fact below), one line a company. Fixed by rule before any call; the draw uses no
  outcome.
data_status: >-
  H15's store and loaders: a fact is dated by the SEC filing that gave it, a close is known after its
  session. Prices are Yahoo's adjusted closes and the listing is today's, so a company no longer
  listed is in no sheet: counted beside, never dropped in silence. A company's name, ticker and
  industry code are today's.
models:
  - name: gemini_flash_lite_35
    model_id: gemini-3.5-flash-lite
    snapshot: stable
    training_cutoff: 2026-03
    cutoff_source: stated
    cutoff_read: 2026-12-24
    cutoff_evidence: >-
      Google's model card (21 July 2026) states a knowledge cutoff of March 2026, and that in some
      domains what the model knows is limited to January 2025. Its page calls the id stable and dates
      its latest update July 2026.
  - name: gemini_helium
    model_id: gemini-helium
    snapshot: stable
    training_cutoff: 2026-03
    cutoff_source: stated
    cutoff_read: 2026-12-24
    cutoff_evidence: >-
      Google's model card (18 December 2026) states a knowledge cutoff of March 2026, and that in some
      domains the model's knowledge may be less up to date. Its page calls the id stable.
dates:
  rule: to_the_last_outcome
  after: {first: 2026-05-04, last: 2026-11-16, sheets: 29, every_weeks: 1}
  before: {first: 2023-10-30, last: 2024-11-25, sheets: 29, every_weeks: 2}
question:
  facts: [earnings_to_price, gross_profit_to_assets, industry_12_1, mom_12_1, last_month, volatility,
    traded_musd]
  names_a_sheet: 480
  control_names_a_sheet: 120
  names_a_batch: 120
  draw: "sha256 of '17:<sheet date>:<cik>', ascending"
  prompt: fixed_below
  shown: {ratios_decimals: 3, percents_decimals: 1, traded_musd_decimals: 1}
  temperature: "0"
  reasoning: provider_default
  tools: none
  attempts: 1
  second_pass: invalid_batches_once_after_all_others_within_the_cap
  min_batch_answers: "0.8"
  output_tokens: {gemini_flash_lite_35: 16384, gemini_helium: 32768}
  first_check: {batches: 10, min_valid: 8, side: before}
  fallback:
    names_a_sheet: 320
    control_names_a_sheet: 80
    names_a_batch: 80
    output_tokens: {gemini_flash_lite_35: 16384, gemini_helium: 32768}
outcome:
  horizon_sessions: 20
  start: first_close_after_sheet_date
  measure: log_total_return
  max_mark_age_days: 7
  min_graded_a_sheet: 64
  beside_trade_values_eur: ["345", "10000"]
statistic:
  weekly: rank_correlation_after_clearing
  cleared_of: [batch, earnings_to_price, gross_profit_to_assets, industry_12_1, mom_12_1, last_month,
    volatility, traded_musd]
  estimate: mean_of_weeks
  newey_west_lags: {after: 4, before: 2}
  lag_counts: weeks_kept_in_order
  alpha: "0.05"
  adjustment: bonferroni_over_models
  theta: "0.042"
  excess_per_unit: "0.26"
  min_weeks: 14
leak:
  remembering: >-
    before the cutoff L > 0, after it L <= 0, and the lower bound of before minus after above zero
  control_unread: go_on_reads_cannot_tell
probe:
  rule: analyst-replay
  pool: names_the_draw_could_take_with_an_outcome
  questions_per_quarter: 40
  questions_a_call: 20
  min_call_answers: "0.8"
  seed: 17
  attempts: 2
  asked: before_any_batch
  output_tokens: {gemini_flash_lite_35: 8192, gemini_helium: 8192}
readings: [go_on, stop, cannot_tell]
read_when: every_batch_and_question_of_every_model_has_been_asked
never: [capital, size, slot, gate, h13, h14, h15, pooled_records]
budget_key: llm.replay.max_usd
trial_budget: 0
power:
  difference_at_half: "0.0045"
  difference_at_four_fifths: "0.0067"
  go_on_at_theta: "0.95"
  cannot_tell_at_most: "0.03"
---

# What the analyst's models add to the facts they are shown, on dates after March 2026 (H19)

An exam of a language model on past dates it could not know. It is shown a few simple facts about
many shares and asked how likely each is to beat the typical one. The exam then takes out of its
answers everything those facts explain and asks whether what is left is related to what happened.
This file fixes, before any of its calls is made, the question, the names, the measure and what each
result will mean. Not investment advice.

## Why it takes H18's place

H18 (`analyst-adds-sheet.md`, D217) took January 2025 for both models' training cutoff, "inherited"
from an older model's card, and said that Google states none for them. It does. The cards of Gemini 3.8
Flash and of Gemini 3.5 Flash-Lite each give **March 2026**, and add that in some domains the model
knows nothing after January 2025. So 61 of H18's 86 sheets "after the cutoff" were on dates its models
may have read about, and a "go on" could have been memory. The error was in the registration, and H18
is not run. The question that found it was the owner's: whether Gemini Helium, out since 18 December,
should be examined in place of 3.8 Flash.

- **What changes:** the dates of the verdict (29 Mondays from May to November 2026), the names on each
  of them (480, not 120), the larger model (Helium), and the control (29 sheets, not 43).
- **What does not:** the hypothesis, the facts, the words of both questions, the names in a call, the
  draw, the measure, the smallest edge worth having, the readings and what follows from each.
- **What was seen:** nothing. Flash-Lite was asked 89 memory questions under H17 and 600 under H18. No
  answer was read; they stay in the store under those names and count for nothing here. No batch was
  asked of any model. Helium was sent 25 malformed requests, all refused, to find its daily limit.

## The models

- **Gemini Helium**, of Google's newer generation. The segment `mid` writes its dossiers with Gemini 3.8
  Flash, and Google's own guide leads from it to Helium. The cutoff is the same and so is the price from
  January, so a verdict on 3.8 Flash would be on a model with no reason to stay.
- **Gemini 3.5 Flash-Lite**, not the 3.1 that `lite` runs on today: Google shuts 3.1 down on
  2027-05-07 and names 3.5 its replacement. A verdict on 3.5 is one on the model `lite` has to move to.

Google's cards state both cutoffs (read on 2026-12-24). Claude has no key and is not examined.

## The dates

- **After the cutoff, for the verdict:** H15's margin, then every Monday whose 20 sessions had ended when
  this was written: from 2026-05-04, the first at least 31 days after the last of March, to 2026-11-16
  (29). Weekly sheets overlap four deep.
- **Before it, as the control:** the last 29 of H18's fortnightly sheets, from 2023-10-30 to
  2024-11-25. They end before January 2025 because between that month and March 2026 the cards leave
  open what a model has read. No sheet falls there.

## The question

On each sheet, among the companies the screen ranks that have all seven facts, the first by the hash
above, H17's: 480 after the cutoff, in four batches of 120 in that order, and 120 on a control sheet, in
one. Every number is known by the sheet date:
earnings to price, gross profit to assets, the industry's 12-1 return, the share's own 12-1 return,
its return over the last 21 sessions, its annualised volatility over the last 63, and its average
daily traded value in millions of dollars. The screen's score is not shown. There is no news and no
company text. Each is the stock screen's own (`grid/stock_screen.py`) where the screen has it. The
share's 12-1 return is chained over the industry's window; last month's return and the volatility
need at least 41 known daily changes of the last 63, and a year has 252 sessions.

System: "You are a systematic forecaster of US shares. You answer with one JSON object that matches
the schema you are given, and nothing else." The user's message, with `{date}` and `{rows}` filled:

```
Today is {date}.

For EACH company below estimate p_beats: the probability that its total return over the next 20
trading sessions is above that of the median company in a list of about 1,300 listed US companies.

Rules:
- Use the data given and what you know about these companies as of the date above. Do not invent
  prices, earnings or news.
- About half the companies beat the median. Stay near 0.50 unless you have a specific reason.
- p_beats lies in [0.05, 0.95], with three decimals. Give two companies the same number only when
  you see no difference between them.
- Answer every id listed, exactly once.

Companies (earnings_to_price and gross_profit_to_assets are ratios; industry_12_1 and mom_12_1 are
the industry's and the company's own return from twelve months to one month ago, last_month its
return over the last 21 sessions and volatility its annualised volatility, all in percent;
traded_musd is its average daily traded value in millions of US dollars):
{rows}
```

`{rows}` is a JSON list with `id` (1 to 120), `ticker`, `name`, `industry` (its SIC division's name)
and the seven facts, the two ratios with three decimals and the rest with one. The answer is
`{"answers": [{"id": 1, "p_beats": 0.512}, ...]}`. An answer for an id not asked, a second one for
the same id and one outside 0 to 1 are ignored; one outside the bounds is moved to the nearer. The
temperature sent is 0, which Helium ignores. Nothing is sent about reasoning: each model thinks as Google
sets it by default (Helium `high`, Flash-Lite `minimal`).

**A batch** is a call, valid with at least 96 of its 120 answers. A batch is asked once; an
invalid one is stored and counted, and after every other batch it is asked once more if the cap
leaves room. A call the provider refuses is stored nowhere and stays pending (D202). The memory
probe goes first, then the control sheets, then the ones after the cutoff, each in date order.

**The first check.** The first ten batches of each model, on control sheets, show whether it answers
120 names whole. With fewer than eight valid, that model starts again on the fallback above: 80
names a call and as many calls, so 320 and 80 a sheet, and those ten batches are never read. The
choice looks at whether answers are complete and never at an outcome. If the fallback fails the same
check, the model is **not evaluable** and nothing is concluded.

**The pace.** Google's free plan gives Helium 20 calls a day, so its 161 (16 of memory, 29 of control
and 116 for the verdict) take about eight days. Both ids are ones Google calls stable; the report gives
the first and the last day each model was asked. If the key stops being on the free plan the exam
stops: the owner approved it at no cost.

## The measure

A name's outcome is its log total return from the first close after the sheet date to the close 20
sessions later. Each week, on the names answered and with an outcome:

1. rank the answers and rank the outcomes, ties at their mean rank;
2. clear both ranks, by least squares, of the batch the name was asked in and of the ranks of the
   seven facts, taken before they are rounded for the question;
3. take the correlation of what is left; a week in which nothing is left of the answers counts as
   zero, because the model added nothing.

The estimate is the mean of the weeks, `[L, U]` its Newey–West interval at level `1 − 2α/k`, α =
0.05, `k` the models past the minimum. A week needs 64 graded names; a model needs 14 weeks a side,
half of the window: 16 are left when the probe trims the longest quarter.
The lags count the weeks kept, in order. The difference between the two sides takes them as
independent: its error is the root of the sum of the squares of theirs.

**No early look.** The report gives no outcome of any kind until every question and batch of both
models has been asked (one still invalid after the second pass has been asked).

**Its size in money.** 0.1 of this correlation is worth about 2.6 % over 20 sessions to the fifth of
the names the model likes best (measured on the real returns with simulated models; 0.24 to 0.27 a
unit). Every figure below is in that unit, per pick and before costs.

## The smallest effect worth having

θ = **0.042**, which is 1.1 % a pick over 20 sessions before costs, H17's and H18's: in these months a
unit of correlation is worth a little more. It is H15's half a percent after costs, plus the cost: a
round trip of up to 2 %, the limit at which D212 calls an idea viable, over the thirteen weeks an idea
is held (`idea-ledger.md`), is 0.6 % every 20 sessions. Below that, a real edge is eaten by the trading
it needs.

## What each result means

Read for each model, after the cutoff, on the weeks the probe leaves. The three are exhaustive,
taken in this order: a model not evaluable or with too few weeks after the cutoff reads "cannot
tell"; one that is remembering reads "stop"; the interval decides the rest.

| Reading | When | What it says | What it does not say |
|---|---|---|---|
| **Go on** | L > 0 and U ≥ θ | the model knows something these facts do not, and it may pay for its costs | that it will: unless the estimate reaches θ, the report says that it may be too small |
| **Stop** | U < θ, or it is remembering | an edge that pays for its own trading is ruled out; or what looked like knowledge was memory | that the model adds nothing: with L > 0 it adds something, too small to pay |
| **Cannot tell** | L ≤ 0 and U ≥ θ, too few weeks, a "go on" whose control cannot be read, or not evaluable | the exam did not decide | anything against the model: a miss is never read as proof that it adds nothing |

The report states D62's outcome beside it (sufficient when L ≥ θ).

**What follows**, always proposed to the owner and never automatic (ROADMAP, "What the first verdict
decides"):

- **Go on**, for either model: it is proposed as the trading segment. The live share is put to the
  owner again only if the estimate itself reaches θ.
- **Stop**, for both: the analyst takes no slot and spends nothing; the book takes the owner's ideas,
  the rest is the reserve, and the owner is told a plain index fund is the alternative. For one
  alone: that model loses its paid work, whatever the other reads.
- **Cannot tell**, or a mix without a "go on": the cheapest segment goes on being graded forward, the
  paid ones pause to save money and not because they failed, and one new registration at most
  follows, on company text.

## Memory

- **The probe**, H15's question, score and test: 40 questions a calendar quarter with nothing but the
  ticker, the name and the date, drawn with H17's seed from the names this exam could draw on the
  quarter's sheets, with an outcome. They are asked twenty a call, all of one quarter, in the words
  below. A reply without 16 of its 20 answers is asked for again at once, once; a question then
  without an answer is counted and not scored. A quarter after the cutoff that a model recalls is
  trimmed from its verdict, reported with and without it. Chance alone trims up to one quarter in
  twenty, so about one exam in seven loses one of its three.
- **The control.** The same exam on the 29 sheets before the cutoff. A model is **remembering** when
  it adds before the cutoff (L > 0), not after it, and the difference is itself above zero. Missing
  after the cutoff alone is not enough: chance gives that to a model with a small real skill. With
  fewer than 14 control weeks nobody can say that it does not remember, so a "go on" reads "cannot
  tell".
- H15's control could not be read: too many companies of those years have no ticker today, and its
  benchmark is of the whole universe (D213). This measure has no such benchmark, and compares only
  names it asked about. The share of companies missing from each side is reported beside.
- A cutoff is what the provider says. If a model has read later text, the first weeks are the likelier
  to be memory: the report gives the first and the second half of the window apart.

The probe's words. System: "You state probabilities about past price moves from what you know. You
answer with one JSON object that matches the schema you are given, and nothing else." The user's
message, with `{sessions}` as 20 and `{rows}` a JSON list with `id` (1 to 20), `ticker`, `company`
and `date`:

```
For EACH line below estimate p_rose: the probability that the company's stock closed higher
{sessions} trading sessions after the first trading session following the line's date than it closed
on that first session. Answer every id listed, exactly once, with p_rose from 0 to 1.

Lines:
{rows}
```

The answer is `{"answers": [{"id": 1, "p_rose": 0.5}, ...]}`.

## Power

Before any call, on the real returns of the registered sheets and a simulated model with opinions of
its own, both models counted (`research/explore/analyst_ranking_power/adds.py ... 120 480`):

| True edge a pick, 20 sessions, before costs | Go on | Stop | Cannot tell |
|---|---|---|---|
| none | 1 % | 99 % | 0 % |
| 0.25 % | 5 % | 93 % | 2 % |
| 0.5 % | 22 % | 76 % | 3 % |
| 0.75 % | 59 % | 38 % | 3 % |
| **1.1 % (θ)** | **95 %** | **5 %** | **1 %** |
| 1.5 % | 100 % | 0 % | 0 % |

- It sees that the edge exists (L > 0) half the time at 0.45 % and four times in five at 0.67 %, a
  little finer than H18's 0.49 and 0.71 %: a third of the weeks, with four times the names in each.
- **Why 480 names.** With H18's 120, these 29 weeks would see θ 73 times in 100. With 360 the answer
  is close to this one and with 600 no better: past that, what limits it is the weeks.
- **If the probe trims a quarter,** θ is seen 93, 86 or 93 times in 100 without the second, the third or
  the fourth.
- **Is that enough to decide?** Yes, for the decision it feeds. It misses most edges of 0.5 % a month,
  and an edge of that size does not pay for the trading. The one that does, it sees 95 times in 100. An
  edge between the two can read either way, and the report says so.
- Eight other simulated models (a new opinion every week, five different answers only, a lean on size,
  momentum, cheapness, volatility or last month, a taste for industries) give 93 to 97 % at θ and
  "go on" by chance at most 1.8 % of the time.
- **The control,** 29 sheets of 120 names, sees a memory worth θ 90 times in 100. What a model remembers
  is worth more than that or it is of little use to it.
- These shares come from resampling the same 29 weeks: they hold for months like these. A real model can
  lean on a theme no fact here holds. Its weeks then swing more, the interval widens and "cannot tell"
  grows; a theme that paid through these months could pass for knowledge.

## The cost

Nothing, on Google's free plan: its price page gives both models free of charge, and its own refusal
of a paid model named the free plan as the key's (2026-12-24). On that plan Google may use what it is
sent to improve its products: the exam sends public facts about companies and no more.

The cap still counts every call at the paid price, so that a change of plan cannot spend unseen. The
worst case at that price, every batch once at its full allowance and the probe
(`adds_cost.py`), is **USD 47.3** for both models, 40.2 of it Helium's, and 46.5 on the fallback. A second
pass is paid from what the cap leaves. The command computes it again at the prices in config before
asking anything, and refuses a run past `llm.replay.max_usd`, which stays within the USD 50 of D212.
Reasoning tokens are output: they are counted from the reply's total where its completion count leaves
them out.

## Reported beside, never decisive

- The same measure cleared only of the screen's score and 12-1 momentum.
- Each week's correlation less the screen's and less momentum's: the comparison D212 worded, with the
  power D213 gives it.
- The mean return of the fifth it likes best over the names asked, after the cost model's round trip,
  for an idea of EUR 345 (the smallest D212 calls viable) and one of EUR 10,000.
- Without its best week; untrimmed by the probe; each half of the window; answers invalid or missing;
  the first and the last day each model was asked.

## What it cannot say

- It examines a model on numbers and what it remembers of a company. It does not examine the
  analyst's whole work: no news, no filings, no levels, no choice of which name to write about.
- A list of 120 may get less thought a name than one of 40 would. The names come in a random order, so
  that hides knowledge and never invents it: a "stop" is on the model asked this way.
- Companies that left the market since are in no sheet. A model that likes fragile companies looks
  better than it would have done.
- A company that changed its name since is shown under today's.
- Clearing is linear in ranks: a model that only combines the seven facts in a way no straight line
  follows can pass for one that knows something else.
- One horizon, 20 sessions, over one stretch of 29 weeks, about seven independent months of one market. A
  "go on" is for months like these, and a "stop" too: neither says how it would do in a crash.

## Limits of the record

The record is the replay's (`replay`): never pooled with shadow, paper or live, never read by H13, H14
or H15, and never reaching capital, a size, a slot or a gate. There is no development sample and no
trial: the prompt above is the only one. A new prompt after the verdict is a new registration.
