# Costs

What the cost model in `quant/costs.py` is built from, and how far each number has been
checked. The values are in `config/defaults/costs.yaml`, each with its source and
`verify_live: true`; this file says what was and was not confirmed and what the estimator
does with a gap. **Not tax advice.** A rate here is an estimate for sizing and for refusing
trades that cost too much, never a statement of what an account owes.

Tag: `[<source> ✓ 2026-10-09]` = read from that source on that date. `VERIFY-LIVE(<what>)` =
not seen in an order's executions or on the broker's published schedule.

## Commission schedules

Chosen by (venue, asset class, currency); a combination with no row has **no schedule**, and
the estimator returns `no_schedule` instead of a number.

| Row | Schedule | Origin | Status |
|---|---|---|---|
| `us_stock` | USD 0.005 per share, minimum USD 1.00, at most 1 % of trade value | legacy `transaction_costs.py` @68280e1; IBKR fixed schedule | `VERIFY-LIVE(US stock commission)` |
| `us_option` | USD 0.65 per contract, minimum USD 1.00 | legacy `transaction_costs.py` @68280e1 (rate); lite `config.yaml` @b1ebd49 (minimum) | `VERIFY-LIVE(US option commission)`; exchange and regulatory fees of a few cents per contract are not included |
| `eurex_option` | EUR 1.50 per contract, no minimum | lite `config.yaml` @b1ebd49, documentation-derived | `VERIFY-LIVE(Eurex option commission)` |
| `us_treasury` | 0.002 % of face, minimum USD 5 | `docs/MASTER_PLAN.md` §5.3 | `VERIFY-LIVE(US Treasury commission)` |
| `eur_bond` | 0.1 % of face up to EUR 8,500, minimum EUR 1 | `docs/MASTER_PLAN.md` §5.3 | `VERIFY-LIVE(EUR bond tier)` |
| `europe_eur` | 0.05 % of value, minimum EUR 3.00, on Xetra, the LSE, Euronext Amsterdam, Paris and Brussels, Borsa Italiana, SIX, Madrid and Vienna | IBKR's published page "Stocks, ETFs and Warrants – Europe", Fixed – IB SmartRouting `[IBKR ✓ 2026-10-20]`; its Spain row `[IBKR ✓ 2026-12-24]`: no tiered plan and no third-party fees there, EUR 4.00 minimum if routed directly; its Belgium and Austria rows `[IBKR ✓ 2027-01-01]` | `VERIFY-LIVE(European commissions)` |
| `europe_usd` | 0.05 % of value, minimum USD 4.00, on the LSE, Euronext Amsterdam and SIX | the same page | `VERIFY-LIVE(European commissions)` |
| `lse_gbp` | 0.05 % of value, minimum GBP 3.00, on the LSE | the same page (United Kingdom) | `VERIFY-LIVE(European commissions)` |
| `six_gbp`, `six_chf` | 0.05 % of value, minimum GBP 3.00 and CHF 5.00, on SIX | the same page (Switzerland) | `VERIFY-LIVE(European commissions)` |
| `portugal_eur` | 0.15 % of value, minimum EUR 6.00, in Lisbon | the same page (Portugal) `[IBKR ✓ 2027-01-01]` | `VERIFY-LIVE(European commissions)` |
| `sweden_sek`, `denmark_dkk`, `norway_nok` | 0.05 % of value, minimum SEK, DKK and NOK 49.00, in Stockholm, Copenhagen and Oslo | the same page (Sweden, Denmark, Norway) `[IBKR ✓ 2027-01-01]`; routed directly the minimum is 65, which a preview of 28 December for Novo Nordisk showed | `VERIFY-LIVE(European commissions)` |
| `canada_cad` | CAD 0.01 a share, minimum CAD 1.00, at most 0.5 % of value | IBKR's published page "Commissions Stocks", Fixed `[IBKR ✓ 2026-12-28]` | `VERIFY-LIVE(commissions outside Europe and the US)` |
| `mexico_mxn`, `israel_ils` | 0.10 % of value, minimum MXN 60.00 and ILS 15.00 | the same page | the same |
| `japan_jpy`, `australia_aud`, `singapore_sgd`, `singapore_usd` | 0.08 % of value, minimum JPY 80, AUD 6.00, SGD 2.50 and USD 2.00 | the same page | the same |
| `hong_kong_hkd` | 0.08 % of value, minimum HKD 18.00, the regulatory fees on top not included | the same page | the same |
| `spot_fx` | 0.20 basis point (0.002 %) of the trade value in USD, minimum USD 2.00 an order; charged in the base currency | IBKR's published page "Spot Currencies" (IDEALPRO), Fixed, Tier I up to USD 1 bn a month `[IBKR ✓ 2026-10-20]` | `VERIFY-LIVE(conversion commission)` |

- The European rows price **IB SmartRouting**, the way the order path routes every order
  (DECISIONS D97). The same page lists direct routing at 0.10 % of value with higher minimums
  (EUR 4.00, USD 6.00, GBP 4.00 on the LSE and 6.00 on SIX, CHF 6.00) and the tiered plan at
  0.05 % with a cap (EUR 29.00); fixed pricing includes the exchange, clearing and regulatory
  fees. The page's worked examples agree: 75 shares at EUR 80 cost EUR 3.00 smart-routed, 100
  shares at EUR 40 cost EUR 4.00 direct-routed `[IBKR ✓ 2026-10-16]`. Paper fills agree with both
  minimums in EUR: the bot's, smart-routed, were charged 3.00 on 1 and 7 December, and the market test's,
  sent directly to the exchange, 4.00 on 24 and 28 December `[Gateway paper ✓ 2026-12-28]`.
- A **conversion** is priced by `spot_fx` on its value in US dollars; the spot-currency page
  says the commission is converted to and charged in the base currency, and that a modified
  order counts as a cancellation and a replacement for the minimum, so each reprice of a
  conversion can cost another minimum `[IBKR ✓ 2026-10-20]`. Conversions are batched for that
  minimum (`execution.currency.min_conversion_base`). The research simulator does not price
  conversions yet (a follow-up in the ROADMAP).
- **No row:** New Zealand (the page has none), and Brazil, Korea and Taiwan (a tiered plan only). An
  idea there has no price for its round trip, so real money refuses it.
- The page's worked examples agree with the rows: 100 shares at CAD 25 cost CAD 1.00, 700 at MXN 100
  MXN 70, 200 at ILS 75 ILS 15, 100 at JPY 10,000 JPY 800, 400 at AUD 50 AUD 16 and 400 at HKD 70 HKD
  22.40 `[IBKR ✓ 2026-12-28]`.
- The schedule is chosen by the instrument's **listing venue**, never `SMART` (DECISIONS D67).

- The EUR bond row is defined only up to `up_to_face`; an order above it falls into a tier the
  file does not hold, and the estimator returns `beyond_tier` rather than extrapolating.
- Option rows apply to the venue the contract trades on. IBKR exchange codes map to venues in
  `venues.yaml`; US option exchanges such as CBOE are mapped to the US row by the venue
  profile (`VERIFY-LIVE(option-exchange → venue mapping)`).
- Money and rates are `Decimal` end to end; YAML holds them as quoted strings because a bare
  `0.005` is a float.

### Fixed against tiered (a comparison; nothing is changed)

IBKR charges an account by one of two plans, set in Client Portal: **fixed**, which the rows above
price and which includes the exchange, clearing and regulatory fees, and **tiered**, a lower
commission with those fees added `[IBKR ✓ 2026-12-24]`. The first tier's terms and the cost of one
leg, computed from them:

| A US share at USD 100 (at USD 20) | 100 | 250 | 500 | 1,000 | 5,000 | 20,000 |
|---|---|---|---|---|---|---|
| Fixed: 0.005 a share, minimum 1.00, at most 1 % | 1.00 (1.00) | 1.00 (1.00) | 1.00 (1.00) | 1.00 (1.00) | 1.00 (1.25) | 1.00 (5.00) |
| Tiered: 0.0035 a share, minimum 0.35, at most 1 %, plus about 0.0032 a share for taking liquidity and clearing | 0.35 (0.37) | 0.36 (0.39) | 0.37 (0.43) | 0.38 (0.51) | 0.51 (1.68) | 1.34 (6.70) |

- **United States.** Tiered is cheaper up to about 150 shares an order (USD 3,000 at USD 20, USD
  15,000 at USD 100) and dearer above. A sale also pays the SEC's fee (0.00206 % of it) and the
  audit trail's; a resting order that adds liquidity earns a rebate at most exchanges instead of
  paying 0.0030.
- **Europe in euros** (Xetra, Paris, Amsterdam, Milan). Fixed: 0.05 %, minimum EUR 3.00. Tiered:
  0.05 %, minimum 1.25, at most 29.00, plus the exchange's fees (about EUR 0.65 to 0.96 an order
  on Xetra, 0.75 for an ETF on Euronext, from 1.20 in Milan). Tiered is cheaper below about EUR 4,000 an
  order (about EUR 2 against 3), dearer between that and about EUR 57,000, cheaper above. Madrid
  has no tiered plan.
- **Other currencies.** The Netherlands in USD: fixed minimum 4.00, tiered 1.70. London in GBP:
  fixed 3.00, tiered 1.00 plus about 0.17.
- **What it does for a small account.** At the live account's half for ideas and the 2 % ceiling
  (`thesis.max_round_trip_cost`), and before rounding to whole shares, the smallest account that
  opens a normal idea in a large US share goes from about EUR 5,500 to 4,300 when each leg converts
  its money, and from 1,850 to the minimum trade's 800 when the dollars are held; in a large German
  one from 6,400 to about 4,000 or 4,400. At the 1 % the analyst's ideas wait for
  (`thesis.analyst_max_round_trip_cost`): from about 14,500 to 11,400 converting, from 4,900 to 1,750
  with the dollars held, and from 16,000 to about 10,000 or 11,000 in the German one. The conversions' two minimums (USD 4.00 a round trip) weigh more than the plan.
- **Recommendation.** Tiered, for an account under about EUR 100,000: its ideas are below every
  crossing above, and the reserve's larger fund orders lose about EUR 1 each. The owner chooses the
  plan in Client Portal, and the rows above must be changed with it (the cost model would otherwise
  charge fixed).
- API orders routed to a named exchange cannot use tiered; smart-routed ones, the only kind the
  order path sends for a share, can. Under both plans an order that works overnight or is modified
  pays its minimum again.

**AutoFX, the conversion IBKR makes by itself** (its FAQ "What is AutoFX?" and IBKR Ireland's pages
"Commissions Spot Currencies" and "Currency Trading") `[IBKR ✓ 2026-12-28]`:

- **Only in a cash account, only for a buy.** It converts what a buy lacks in its currency, from the
  base currency first, at 0.03 % on the rate (at IBKR's discretion), with no commission and no
  minimum. It never acts on a sale: the money stays in the sale's currency. It cannot be switched
  off, only avoided by holding settled cash in the currency. A margin account borrows instead.
- **Which way is cheaper.** The spot order costs at least USD 2.00, so AutoFX is cheaper below about
  USD 6,700 of conversion and dearer above. One way, in USD: 0.30 against 2.00 at 1,000; 1.50
  against 2.00 at 5,000; 3.00 against 2.00 at 10,000.
- **Currencies IBKR converts:** USD, AED, AUD, BRL, CAD, CHF, CNH, CZK, DKK, EUR, GBP, HKD, HUF, ILS,
  JPY, MXN, NOK, NZD, PLN, RON, SAR, SEK, SGD, TRY and ZAR, and KRW, MYR and TWD by AutoFX alone
  (nobody can trade or fund them). INR and CLP are not on the list.
- **Not used** (DECISIONS D238). The paper account does not convert by itself, it lends
  (docs/knowledge/ibkr-orders.md, "Currency conversion"), so the way cannot be tried there.
  VERIFY-LIVE(whether IBKR converts by itself in the live account).

## What cash earns while it waits

IBKR Ireland's credit interest `[interactivebrokers.ie, interest rates ✓ 2026-12-28]`: nothing on a first tier
of each currency, and a yearly rate on the settled cash above it. An account under USD 100,000 of net value
earns that rate in proportion (at 50,000, half). IBKR's own example in euros: 0 % for an account of 20,000
with 5,000 in cash, 0.84 % for one of 80,000 with 20,000.

| Currency | Earns nothing up to | Rate above it |
|---|---|---|
| EUR | 10,000 | 2.348 % |
| USD | 10,000 | 3.640 % |
| GBP | 8,000 | 3.523 % |
| CHF | 100,000 | −0.516 % |
| AUD | 15,000 | 4.299 % |
| CAD | 13,000 | 1.870 % |
| SEK, NOK, DKK | 110,000, 100,000, 75,000 | 1.585 %, 2.352 %, 1.859 % |
| JPY | 1,600,000 | 0.916 % |
| HKD, SGD | 78,000, 14,000 | 3.567 %, 1.023 % |
| PLN, CZK, HUF | 400,000, 250,000, 3,500,000 | 1.903 %, 2.051 %, 1.5 % |
| TRY, ZAR, MXN | 250,000, 150,000, 200,000 | 5 %, 4.645 %, 2.179 % |

- **An overnight fund pays more at every size.** XEON follows the €STR plus 0.085 % less 0.10 % a year: 2.32 %
  a year over the last 30 days and about 2.69 % since the ECB raised its deposit rate to 2.75 % on 2026-12-23
  (€STR 2.707 % on 2026-12-24 `[ECB data portal ✓ 2026-12-28]`; the fund's prices from Yahoo).
- **It must wait long enough to pay two commissions** (EUR 3 or 0.05 % each, and the spread): about 84 days for
  EUR 1,000, 30 for 3,000, 16 for 6,000 or more. `capital/idle.py` does this sum with the day's rate and quote.
- **Bills and short bonds** paid 2.84 % at three months and 3.00 % at a year (the ECB's curve of AAA euro
  governments, 2026-12-24): 0.15 to 0.3 points more, before a commission of their own.

## Transaction taxes (by the issuer's country)

Transaction taxes follow the company, not the venue, except Hong Kong's, which follows the share register
there: most companies listed in Hong Kong are Chinese (`venue` in `config/defaults/costs.yaml`). Each row says what was read and how
well it was confirmed. A rate that could not be stated with confidence is `null`, and the
estimator returns `tax_unknown` — never zero. An estimate uses the rate as a conservative
upper bound (reliefs and exemptions are ignored) and carries the label `unverified` until
the row's `verify_live` is cleared.

| Country | Tax | Rate | From | Read |
|---|---|---|---|---|
| GB | Stamp duty reserve tax, Finance Act 1986 s.87 | 0.5 %, purchases | — | official: HMRC Stamp Taxes on Shares Manual STSM031010 `[HMRC ✓ 2026-10-09]`. Newly listed companies are relieved for three years from listing (HM Treasury, 2025-11-26); the estimate ignores the relief and errs high. |
| HK | Stamp duty, Cap. 117 | 0.1 % from each of buyer and seller | 2023-11-17 | official: IRD press release 2023-11-15 and HKEX circular CT 158/2023 `[IRD ✓ 2026-10-09]`. ETFs are exempt; the estimate ignores that and errs high. |
| ES | Impuesto sobre las Transacciones Financieras, Ley 5/2020 | 0.2 %, purchases of shares of listed Spanish companies above EUR 1,000 million market capitalisation | 2021-01-16 | official: Ley 5/2020 (BOE-A-2020-12356) arts. 2.1 and 7 `[BOE ✓ 2026-10-21]`; the AEAT list of taxable issuers is published yearly, so the caller must say whether the issuer is on it (`needs_issuer_list`) |
| FR | Taxe sur les transactions financieres, CGI art. 235 ter ZD | 0.4 %, purchases, above EUR 1,000 million | 2025-04-01 | secondary sources `[secondary ✓ 2026-10-09]`; amendments to raise the rate again for 2026 were tabled and whether any passed was not established, so the rate may be higher. BOFiP BOI-ANNX-000467 lists issuers |
| IT | Financial transaction tax, Legge 228/2012 art. 1 c. 491–500 | **unknown** (`null`) | — | Legge 199/2025 art. 1 c. 29 raises comma 491's first-sentence rate from 0.2 % to 0.4 % for transfers from 2026-01-01 (c. 31) `[Normattiva ✓ 2026-10-22]`; the rate on regulated markets and MTFs (until 2025 half the standard rate, per secondary sources) and the side that owes it are in Legge 228/2012's own text, which Normattiva did not serve that day, so no rate is entered |
| IE | Stamp duty, Stamp Duties Consolidation Act 1999 | 1 %, purchases of shares of companies incorporated in Ireland, wherever they trade | — | IBKR's "Summary of Third Party Transaction Fees" `[IBKR ✓ 2027-01-01]`. Lines in New York held through its depositary are exempt; the estimate ignores it and errs high |

- **No tax on a purchase** in Austria, Portugal, Sweden, Denmark, Norway and Israel, and none for the owner in Belgium,
  whose tax on stock-exchange transactions IBKR charges Belgian residents alone (the same summary `[IBKR ✓ 2027-01-01]`).
- **Singapore:** none on a share bought on the exchange: the depository's electronic entry is exempt from stamp duty
  `[IRAS ✓ 2027-01-01]`. IBKR's fixed commission there includes the exchange's fees `[IBKR ✓ 2027-01-01]`.
- **Not modelled:** the UK's Panel levy, GBP 1.00 to 1.50 on an order above GBP 10,000. And an Irish company in London
  (DCC, Grafton, Greencore) is filed under the United Kingdom in the iShares files, so 0.5 % is counted where
  1 % is owed, until a share carries its ISIN.
- A country with no row is **not modelled**: the estimate says `applies: false` and the leg
  carries the label `tax_not_modelled`. That is not the same as untaxed, and it is not a gap
  that blocks a total; the label is what tells a reader the figure leaves a tax out. Countries
  and instrument classes (ETFs, ADRs, derivatives) with a tax this file does not hold are in
  that position.
- A share whose issuer country the caller does not give is `tax_unknown` and has no total;
  for any other asset class a missing country is labelled `tax_not_modelled`.
- `VERIFY-LIVE(taxes)`: the FR row needs its official text (Légifrance refused the container on
  2026-10-22) and the IT row Legge 228/2012's commi 491 and 494; the ES row was read in Ley 5/2020's
  BOE text (2026-10-21); the GB and HK rows are read from official sources but not from an executed
  trade's confirmation. None applies to the core's UCITS ETFs and ETCs: each taxes shares.

## Friction tiers (assumptions)

The legacy friction tiers — spread, slippage and square-root market impact for equities;
half-spread for options by liquidity tier — are kept as **labelled assumptions** in
`costs.friction`, not measurements. Session 18's transaction-cost analysis of the account's own
fills replaces them. The market-capitalisation threshold for "liquid" and the list of
penny-wide underlyings are inputs the legacy code held in its settings; an unknown market
capitalisation is treated as illiquid. A fund or ETC reads its size as its market capitalisation
(`attributes.fund_size_usd`) and then pays no square-root impact, because its exchange volume is
not its liquidity; one whose size is not given pays the illiquid tier and the impact, which is
what the locked records H13 and H14 have always charged (D215).

An idea's round trip (`engines/thesis/friction.py`) also gives the share's average daily traded
value. Where the capitalisation is unknown, a share trading at least
`liquid_daily_value_usd` a day takes the liquid tier, labelled `tier_by_traded_value`: USD 100
million, a judgement (no published table tying spread to traded value was found), well above what
a company at the capitalisation threshold usually trades. The illiquid tier's assumed 1 % a leg
already takes the whole ceiling real money accepts, so on the live account that tier refuses a
share or a fund of under USD 10 billion at any size. It applies only without a quote to trust:
with one, the quote's own spread takes its place, and a flat slippage as large as half of it, at
least the liquid tier's (`decision/spreads.py`, D224). `capital spreads` lists them. Still refused at any size: a
foreign company listed in New York, whose issuer country nothing states.

## Spreads read in a session

`capital spreads` on the owner's machine, paper Gateway, 28 December 2026, v1.25.0: once in the
morning with Europe open, once from 15:45 to 15:47 UTC with New York open too. The spread is the
whole distance between bid and ask over their middle. London and Toronto were on holiday both times.
`[Gateway paper ✓ 2026-12-28]`

| Read | Trusted | Median | Widest |
|---|---|---|---|
| Europe, morning | 37 of the 43 whose market was open | 0.05 % | IBC5 0.55 %, DBXG 0.32 %, IBB1 0.22 % |
| New York, 14 shares | all but SYY, whose contract IBKR replaced | 0.13 % | ZUMZ 1.04 %, BBW 0.76 %, ACCO 0.41 % |
| New York, 17 funds (data; not for sale to a retail client in the EU) | all | 0.02 % | EIS 0.87 % |

- **Against the assumption.** Of the 43 European listings 32 are funds the illiquid tier prices at 2 %
  there and back before commission, which the ceiling refuses at any size. The 26 of them with a trusted
  quote cost 0.2 to 1.1 %, slippage included. The three shares and the eight funds of USD 10 billion or
  more went from 0.4 % to under 0.3 %.
- **Small US companies are far wider than large ones.** With the money converted each way and a share of
  USD 5 to 20, a normal idea opens from about EUR 7,500 at ACCO's spread and from 18,000 to 21,000 at
  BBW's (computed). ZUMZ costs 2.08 % before commission and opens at no size.
- **New York came in real time**, not delayed by 1200 s as on 7 December. Milan came delayed by
  1200 s, which the live policy accepts for shares and funds.
- **Thin funds.** In the morning TIUP, TPSA, VDTA and XUTD read as stale, their quotes 110 to 269 s old
  against a limit of 60 s; in the afternoon all four were trusted. The refusal passes by itself, so
  the limit stays. A quote with one side only or with bid equal to ask was seen too (CSBGU0 and MTB in
  the morning, CSH2 and EXH1 in the afternoon), never twice in the same fund.
- **One reading is not the usual spread.** From morning to afternoon UIQK went from 0.02 to 0.33 %, EXV1
  from 0.03 to 0.11 %, IBC5 from 0.55 to 0.10 % and DBXG from 0.32 to 0.08 %. The gate prices the sale
  with the spread it reads at the purchase, so the sale may cost more: 0.4 points of the position in the
  widest swing seen, slippage included. No swing seen crosses the 2 % ceiling.

## Behaviour that differs from the legacy module

Each is a decision in `docs/DECISIONS.md` (D31).

- The legacy equity path booked a flat 0.0 for commission; the port charges the per-share
  schedule.
- A missing row, a missing tax rate and an unknown issuer country for a share are explicit
  statuses. A missing average daily value gives zero market impact without a label (a known
  gap, Session 18's cost analysis replaces it); an unknown market capitalisation takes the
  illiquid tier and is labelled `market_cap_unknown`.
- Lite's open-interest gate is not part of costs: gates own it, and passing on a missing
  figure was dishonest degradation.
