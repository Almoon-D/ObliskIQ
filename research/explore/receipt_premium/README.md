# How much of a New York line's premium over its home share goes

`study.py` asks what `sources.stocks.receipts.premium` should be: from which premium a company's line in
New York (an ADR, for the most part) is expected to lose some of it, and how much. Its output is
`results/premiums.txt` (1 January 2027, Yahoo's closes and exchange rates since 2018). 52 of the configured
pairs; months overlap and a few names make the wide premiums, so the cases are far fewer than they look.

Twelve months later, without the names whose home prices Yahoo leaves unadjusted for bonus shares:

| premium | cases | names | the line against its home share |
|---|---|---|---|
| within 5 % | 3,183 | 44 | +0.2 % |
| 5 to 10 % | 146 | 11 | -1.6 % |
| 10 to 20 % | 86 | 4 | -0.9 % |
| from 20 % | 25 | 3 | -10.2 %: about half of the premium |

With those names in, a premium from 20 % lost 7.5 %: the same direction, on steps nobody paid.

Today one name is above 20 %: SK hynix, 38 % dearer in New York than in Seoul. The rest are within 7 % but
for Braskem (10 % cheaper).

Where it is weak: the wide premiums are Taiwan Semiconductor, HDFC Bank and ASE, 25 overlapping months. All
three came from limits on foreign buying or on turning shares into receipts, as SK hynix's does, but none
says how fast its own will go. Half in the idea's life is a cautious reading, and it only holds ideas back.

What it does not show: a strategy. Selling the dear line short is outside the mandate, and a discount is
never counted in an idea's favour.
