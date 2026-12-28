# How well inflation and interest rates forecast a currency's loss

`study.py` asks what `fx_inflation.outlook.min_gap` should be: from which yearly gap in inflation and
interest rates against the euro area the forecast of `src/obliskiq/engines/fx/outlook.py` says more
than "no change". Its output is `results/gaps.txt` (28 December 2026, the BIS's bulk files of
22 December, their SHA-256 at the top). 35 currencies, monthly, 1995 to November 2026; months
overlap and currencies move together, so the cases are far fewer than they look.

A year ahead:

| gap | from | forecast | realised | forecast's error | error of "no change" |
|---|---|---|---|---|---|
| under 10 points | 1995 | -2.7 % | -1.6 % | 0.108 | 0.109 |
| from 10 points | 1995 | -20.1 % | -15.3 % | 0.301 | 0.360 |
| from 10 points | 2005 | -22.3 % | -21.0 % | 0.255 | 0.394 |
| from 10 points | 2011 | -24.8 % | -25.3 % | 0.273 | 0.435 |

Cash left open at the policy rate, in calendar years that began with inflation over ten points above
the euro's: 51 years, 3.0 % a year above euro cash when compounded, with a deviation of 24 points and
years of -76 %, -64 % and -35 %. High interest has paid for the fall on average and for little else.

Where it is weak: from ten to twelve points alone (199 cases, 14 currencies) the currencies rose 1.2 %
and the forecast erred more than "no change"; the gain comes from the wider gaps. The threshold stays at
ten because it only holds ideas back: twelve would be a choice made on that one band.

What it does not show: a strategy. Nothing here is net of costs or tax, most of those currencies
could not be traded by us, and the high gaps since 2011 are six currencies. Carry stays rejected
(DECISIONS, "Rejected with evidence").
