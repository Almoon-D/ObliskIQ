# Can ObliskIQ beat a cheap index fund?

A challenge of the strategy the owner asked for on 2026-12-25 (DECISIONS D227). Not a run of the
harness: arithmetic on figures the project already holds (`research/explore/index_hurdle/`) and a
reading of outside evidence. No model was asked and nothing of H19's answers was read. Not
investment advice and not tax advice.

**Answer.** Not as the live account is set today, even if the analyst passes its exam. Four fifths of
real money would sit in a defensive reserve that grew 3.9 points a year less than the index fund, and a
fifth in ideas cannot make that up. With the index fund itself as the reserve, an analyst that just
passes could be ahead by about one point a year: EUR 150 a year on 14,000. Without a proven edge, the fund wins.

## The hurdle

Growth a year after costs and Spanish tax, over an index fund held (7.13 %, Session 4c's median). Ideas
hold 20 % (`capital.satellite_ceiling`), cash 5 %, the reserve the rest. An idea lasts thirteen weeks and
its dollars are already held. "Passes" is an edge of exactly H19's θ, 1.1 % a pick over 20 sessions.

| Account | Reserve A, no edge | Reserve A, passes | Index fund as reserve, no edge | Index fund as reserve, passes |
|---|---|---|---|---|
| EUR 5,000 | −4.9 % (−244) | −2.7 % (−135) | −2.0 % (−98) | +0.2 % (+12) |
| EUR 14,000 | −4.1 % (−570) | −1.9 % (−263) | −1.1 % (−160) | +1.1 % (+147) |
| EUR 50,000 | −3.8 % (−1,879) | −1.6 % (−784) | −0.8 % (−413) | +1.4 % (+682) |
| EUR 100,000 | −3.7 % (−3,709) | −1.5 % (−1,519) | −0.8 % (−776) | +1.4 % (+1,414) |

- **The edge needed to tie**, at a 2 % round trip: 2.3 % a pick with reserve A, twice θ; 1.1 % with D50;
  0.9 % with the index fund. At 0.6 %: 1.9, 0.7 and 0.4 %.
- **If equities' lead over A were half the past's**, reserve A with an analyst at θ still loses: 1.0 point a
  year at a 2 % round trip, 0.1 at 0.6 %.
- **The cash floor** of 5 % costs 0.3 points a year whatever the reserve.
- **A live record cannot settle it soon.** With the index fund as the reserve and a 2 % round trip, an
  analyst with no edge is ahead after five years 16 times in 100, and one at θ 61 times.

D194 chose A because the reserve's "job is now to hold what the next thesis will spend". That holds on
paper, where ideas may take everything. On the live account they may take a fifth, so most of the reserve
is never spent: it is the portfolio.

## What the bar of 50 % a year asks

The owner's bar (D185, D193, D232), with 95 % of the account in ideas, a round trip of 0.6 to 1 % and the
index fund as the reserve (`research/explore/index_hurdle/bar.py`):

| Edge a pick over 20 sessions, before costs | Growth a year, after costs and tax | Years that reach 50 % |
|---|---|---|
| none | 2 to 3 % | 5 to 6 in 100 |
| 1.1 %: a pass at θ, holding the fifth the model likes best | 13 to 14 % | 12 to 13 |
| 1.95 %: the same pass, holding its best eight names | 23 to 24 % | 20 to 22 |
| 4 % | 49 to 50 % | 49 to 51 |

- **The best eight** are worth 1.8 times the best fifth if the ranking is as good at its end as along it. Nobody
  has measured that. If it holds, the bar needs 2.2 to 2.3 % on H19's scale, twice θ; if not, 4 %.
- **At 20 % in ideas** the bar would need 17 % a pick every 20 sessions. The ceiling alone ruled it out.
- **Borrowing is no way round.** At its best multiple, two to three times the account, the index makes 12 to
  14 % a year before tax, and falls past anything seen here on the way.
- **Who came close without it** (secondary sources, read 2026-12-25): Gotham Capital, 50 % a year from 1985 to
  1994 before its fees and 30 to 34 % after them, on a few special situations and some options; Buffett's
  partnership, 29.5 % before fees and about 24 % after, from 1957 to 1969.

**How much of the account a proof earns.** The share that grows the account most, after taking off what small US
companies trailed the world fund by, on the two opinions of the next section:

| After | Round trip 0.6 % | 1 % | 2 % |
|---|---|---|---|
| no exam passed | 0 | 0 | 0 |
| one "go on" | 0.95 | 0.66 to 0.95 | 0 to 0.27 |
| two | 0.95 | 0.95 | 0.58 to 0.69 |

## Three gaps between passing the exam and beating the fund

1. **Another yardstick.** H19 measures a model's picks against the other US companies asked, not against a
   world index fund. Smaller US companies have trailed it: 10.9 % a year against 13.2 % over ten years
   (IWM and URTH, PortfoliosLab as quoted by a search on 2026-12-25, its date not shown).
2. **Another trade.** H19 ranks 480 names and holds nothing. The book holds at most eight, chosen in prose, between a
   target and an invalidation. On real prices of 2023 and 2024 (33,185 names times dates), levels of
   −10 % and +20 % end an idea after 33 sessions on average, not 65, and 45 % leave at the loss. The round
   trips double, and at 2 % each an edge of θ no longer pays, even over the fund's own reserve.
3. **One exam.** With H19's power table and an opinion fixed beforehand of how common an edge is, a
   "go on" means an edge of θ or more 40 times in 100 for a sceptic and 54 for a hopeful reader. After a
   second exam on new weeks: 67 and 73.

## What others found

- Of active equity funds sold in Europe, 97.0 % trailed their benchmark over the ten years to 2025 (S&P,
  SPIVA Europe Year-End 2025, through S&P's blog).
- Two fleets of language-model traders, 3,505 with real money and about 550 mostly on paper, between
  February and August 2026: "neither fleet shows a directional edge" (Barton et al., arXiv 2609.05663).
- Five models around earnings and bad news on 56 large US shares: gains before each model's training
  cutoff, none to rely on after it, and no agent beat simple rules (Wang, arXiv 2611.22177).
- **For the idea:** language models reading 4.2 million news articles predicted the next day's returns to
  March 2026, less after their cutoff than before; net of costs the best long-short portfolio had a Sharpe
  ratio of 1.66. The effect is weaker in large companies and gone there in one or two days ("Expected
  Returns and Large Language Models", arXiv 2612.17923). It is text and speed, which H19 does not examine.

## Bolder routes, for and against

| Route | For | Against | Verdict |
|---|---|---|---|
| The index fund as the reserve | removes a drag of 2.9 points a year on the account, surer than any edge found here | its largest fall was 49 %; D193's brake would stop new ideas in every ordinary fall | not taken: D50 grows as much, as far as a test can tell, and fell by 20 % at most (D232) |
| Spain's new tax account (Cuenta Financia Europa, `docs/knowledge/tax-es.md`) | no tax on trades inside; after five years the first EUR 10,000 of gains is free. Worth 0.8 points a year on EUR 14,000 over ten years, 0.4 on 100,000, if Europe grows like the world | at least 70 % in the European Economic Area, so no world fund and no US share; cannot be opened yet; no broker with an API known to offer it | look again in February 2027 |
| Reading company news within a day or two | the best evidence there is for a language model | needs fast news, small companies and cheap trades; the exam does not cover it | the one new exam a "cannot tell" allows |
| Lending the ranking instead of trading it (Numerai Signals) | free, scored by others on live returns after removing known factors: H19's question asked by a stranger | pays only against a stake in its own cryptocurrency, which can be burned; reveals the signal; it changes format on 2027-01-01 | after a "go on", without a stake, if the owner wants it |
| Funds of small, cheap or rising companies | one purchase, decades of evidence | the net effect supported is under 2 % a year (D162); smaller companies have trailed for ten years | no |
| Borrowed exposure through long options deep in the money | the only sure way to a higher expected return | the same bet, larger falls; one US index contract is worth tens of thousands; D186 | no |
| Tender offers with odd-lot priority | small accounts go first | US withholding (D212); nothing new | no |

Outside the bot, for a small account: a contribution to a pension plan lowers the income tax base by up to
EUR 1,500 a year (Agencia Tributaria's 2025 manual; OCU for 2026). At a marginal rate of 30 % that is EUR
450, more than any gain in the first table for EUR 14,000. It is taxed when it comes out and is locked
for ten years or until retirement. It depends on the owner's income, which the project does not know.

## What follows

The actions for each reading of H19 are fixed in `docs/ROADMAP.md`, "What the first verdict decides",
before any answer is read. The owner ruled on the rest the same day (D232): growth first, then risk. The
reserve goes back to D50, and the ideas' share of real money follows the table above: one half after a first
pass, all of it after a second.

## What this cannot say

- The past's 3.9 points are one history of twenty years. The half-gap line shows how the answer moves.
- An edge over the other names is counted here as one over the index, and as lasting as long as an idea
  is held. Both favour the ideas.
- Costs are the model's, not measured (`capital spreads` is due on the machine on 28 December).
- The size of the owner's account is not known. Nothing above assumes one.
- The table of shares rests on two opinions of how common an edge is. They are assumptions.
- Papers were read as preprints, some in part; the tax account in secondary sources, not the BOE.
