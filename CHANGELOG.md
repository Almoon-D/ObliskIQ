# Changelog

All notable changes to ObliskIQ are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Every version below 1.0.0 is a
pre-release; the release workflow publishes each version's section as its release notes.

## [1.39.0] - 2027-01-02

A trading day with the machine off no longer starts the weeks before real money again (D257). Real money stays off.
Migration 040. The days count from the installation of this version.

### Changed

- Real money asks for 40 clean trading days on paper, in a row or not, instead of eight weeks without a miss. A day off, IBKR
  down or a trade by hand adds nothing and takes nothing; only a serious fault of the bot starts the count again.
- `promotion status` says how many days count, which do not and why, and the last fault.
- The live account's five days stay in a row. Closing the service's terminal stops it in order.

### Added

- The service records when it was running and how it ended, and a witness process tells a crash from a machine that went off.
- The alert `service.fell`: the bot ended or hung with the machine on.
- `reconcile accept --not-the-bots`: what differed was not the bot's doing.

## [1.37.5] - 2027-01-02

Ideas held as options are graded like the others (D255). Real money stays off. No migration.

### Fixed

- An idea held as an option on a fund the account may not buy itself (SPY, QQQ, GDX and 25 more) was never written into the
  idea ledger, so it was never graded. It is now, on the fund's own price, whether or not an option is bought.

### Changed

- `scoreboard ledger` and the weekly report say that such an idea is graded on the price of its underlying, not its premium.

## [1.37.4] - 2027-01-01

The security review of the order path ends (Session 20a, `docs/AUDIT.md`). Real money stays off. No migration.

### Fixed

- The reserve could refuse to sell for an approved idea though it had plenty, when rounding to whole units covered part of
  the sale's costs. The idea waited. It now sells until the idea can be paid, or says that the whole reserve would not do.

### Added

- 179 tests, for the small changes to the order path that no test noticed: what an order costs in its currency, when a stop
  or a sale is refused, what a withdrawal sells and asks, whose money a trade spends.

## [1.37.3] - 2027-01-01

Price steps of shares quoted in pence or agorot (D254). No migration.

### Fixed

- IBKR states a share's price steps in pounds or shekels even where it quotes it in pence or agorot; the bot took them for
  the smaller unit. From GBP 10 a share in London, and for most in Tel Aviv, IBKR would have refused its limits and its
  stops. Nothing was sent there: such purchases still wait for the owner's word.

## [1.37.2] - 2027-01-01

Faults in how an order waits, found by crossing each state it can wait in with each thing that can change meanwhile
(D252). Real money stays off. No migration.

### Fixed

- A positions reading that came just before a purchase showed in it kept the bot believing it held less for days: it
  refused to place the stop or to sell. Each position is now judged on two readings, and the stop returns by itself.
- A sale whose sending failed and could not be repeated left the position without its stop for up to eight hours.
- One empty answer from IBKR about the positions cancelled every protective stop without a word.
- An order still at IBKR after the bot had given it up was followed by nobody. It is cancelled, and stops new purchases
  until it is gone.
- Purchases waiting at IBKR are cancelled when the mode is lowered, and none made for one live level is paid for by another.
- A purchase cancelled half done counts in the book's cash before IBKR lists its trades.

### Added

- With real money the bot refuses to start from a folder synced to the cloud (OneDrive, Dropbox) or on a Windows or
  network drive; on paper it warns. RUNBOOK "Where the bot lives" says how to move it.

## [1.37.1] - 2027-01-01

Found by rehearsing the laptop's upgrade from v1.29.0 to v1.37.0 (D253). No migration.

### Fixed

- In shadow, the currencies left in the account no longer keep back money of the simulated book. An idea of 124 EUR had made
  the reserve sell 438 EUR and buy it back the same afternoon.

## [1.37.0] - 2027-01-01

The analyst reads the whole nightly matrix, in words (D251). Its graded record starts again with the new prompt
(version 5). Whether its ideas improve is not known: only the ledger will say. No migration.

### Added

- Seven sections on the analyst's sheet: credit, raw materials, currencies, countries, correlations, options and the
  dates ahead (central banks, prices, employment, results). What has no reading is named.
- How far each instrument usually moves in three months, beside its price.
- The analyst is asked what in the world carries an idea, what speaks against it and what its currency may take.

### Fixed

- The Fed's rate decisions of late 2027: none in October, and 17 November instead of 8 December.

## [1.36.0] - 2027-01-01

Nine more markets for the stock search and for the bot's orders (D250). No migration.

### Added

- The stock screen also ranks the shares of London, Tel Aviv, Stockholm, Copenhagen, Oslo, Brussels, Lisbon, Vienna and
  Singapore, each with its hours, commission, taxes and currency. On real data of 1 January it ranks 588 more companies.
- Prices IBKR quotes in pence or agorot are read and sent in pounds and shekels. IBKR's preview must value each such
  purchase as the bot does, or it is not sent.
- Singapore's shares go in the lot their exchange states, 100 units or 10, and carry the ISIN it gives.
- `preflight --round-trip` may buy and sell back one share on paper in each of the new markets but Singapore.
- The 1 % stamp duty on shares of Irish companies. The calendars of Singapore, Shanghai and Bombay for 2027.
- SK hynix can be bought in Frankfurt and Samsung in London. Each is one more line of its company, compared with New York's
  by what it costs to buy and sell, the premium included.

### Changed

- On paper and with real money a share quoted in pence or agorot is bought only after the owner confirms a paper round
  trip in its currency (`execution.pricing.confirmed_fractions`).
- The analyst's ideas start a new group in the forward record, since what they choose from is wider.

## [1.35.0] - 2027-01-01

The live account's tax record takes what the account held before the bot, and its dividends and interest (D249).
Migration 039 (three new tables; nothing held changes). Nothing here turns on real money.

### Added

- `obliskiq tax opening add|cancel|list`: what the real account held before the bot's first trade, funds, shares or foreign
  currency, with its cost and day. It shows the effect first and records with `--confirm`.
- `cash classify` and `cash reclassify` take `--gross`, `--withheld`, `--country` and `--paid-on` for a dividend or interest.
- `tax report` lists each dividend and interest of the year, those not counted with why, and the credit for tax withheld.

### Changed

- Dividends and interest already classified enter the tax record at the first heartbeat. On a paper account, those of the
  managed book only.
- A settled year whose tax changes on a real account is told to the owner.

## [1.34.0] - 2027-01-01

An idea of the analyst on a share goes from its draft to its grade on paper with nothing typed on the way (D248).
Migration 038 (two new tables and a column; nothing held changes).

### Added

- `stock_isins` reads, once a quarter, the ISIN of each share as the funds state it to the SEC, in the US and abroad.
- An idea that lacks its ISIN takes the one at least two funds state and IBKR's contract search confirms. `idea show`
  says who states it, and an idea that still waits says which check failed. One given by hand always wins.
- `universe contract` takes shares abroad too, and shows whether IBKR's search reads ISINs.
- The whole way, from the analyst's night run to the tax lots, is tested against a simulated broker, and the runbook has
  the line that proves each step on the machine.

### Fixed

- On paper, a reserve bought in the last two months and a cent below its cost could not be sold to pay for an idea. It can
  now, last of all; real money still leaves it alone.
- An old idea without an ISIN no longer hides the ISIN of a later idea on the same share from the tax lots.

## [1.33.0] - 2027-01-01

Faults of the book that were written down and still open (D247). Nothing was removed. Migration 037 adds two columns and
copies the grades; no stored figure changes.

### Fixed

- A holding without a quote (a suspended share, an option nobody quotes) no longer stops every decision: it is valued at
  its last known price, named in the plans, and not traded.
- The simulated book lets go of a share whose company was replaced, at its last close, and of an option that expired, at
  what it was worth that day. Alert `shares.ended`.
- The simulated reserve sells when the trend brake asks it to. It had no tax lots, so every such sale was held.
- A closed idea is graded in euros as well as in its own currency, and the averages use euros.
- Options held or lost in the simulated book no longer take money from the paper or the live book's options.
- A trade IBKR lists after a green check of the account is no longer reported as a mismatch.

## [1.32.0] - 2027-01-01

The live account gets a store of its own, started from the paper account's (D246). Nothing here turns on real money.
Migration 036 (two new tables; nothing held changes).

### Added

- `obliskiq live start --to <directory>`: builds the live account's store with the market's data, the ideas and their
  record, and none of the paper account's orders, positions, cash or taxes. Without `--confirm` it only says what it would
  do. The paper account's store is never written.
- `obliskiq live evidence --to <directory>`: reads the paper account's record again into it.
- On that store the gate goes from shadow to the small real-money level, and after a forced stop back to the level it left.

### Changed

- The gate asks for its days, weeks or months clean in a row, the latest ones. One old failure no longer closes the next
  level for good; a new one starts the count again.
- A stand-down held by the `FORCED_SHADOW` file is written in the audit at the next heartbeat, not at the next upgrade.
- Real money refuses any store not started for it, and the paper account refuses the live one's.

## [1.31.2] - 2027-01-01

Two readings that never arrived (D245). No migration.

### Fixed

- The Taiwan dollar is collected. FRED words its unit another way, so it was refused on every run, and with it every idea
  on a company of Taiwan.
- While the server of the Bank for International Settlements does not answer, its inflation, policy rates, credit gaps
  and exchange-rate indices are read from the files it publishes. An idea in Swiss francs no longer waits for it.

## [1.31.1] - 2027-01-01

Faults found by an outside audit and confirmed one by one (D243). Nothing was removed; no migration.

### Fixed

- The reserve is bought in parts when its purchase is larger than one order or one day may be. On an account about the
  size of the managed capital it was refused every time.
- The ideas together never take more than their capital, and an approved idea is sized again until it is bought.
- What the small real-money level bought is still managed, and its stops still move, at the full level and back.
- Two options chosen in the same cycle no longer count the same money twice, and an option on a share near its yearly
  high can be bought when the company reports within the idea's horizon.
- The loss brake and the kill switch are read once more in the last check before an order is sent.
- Real money refuses to start on a data store that holds orders of the paper account.
- The analyst runs after the night's prices, accounts and filings (about 04:30 in Madrid), not hours before them.
- The README no longer states an old version.

## [1.31.0] - 2027-01-01

Korea, Taiwan, India, Brazil and China are no longer closed to the bot: it buys each company by the line that costs
least (D244). Migration 035 (a new table; nothing held changes).

### Added

- The stock screen ranks companies of the five markets by their line in New York, on their accounts at home, and the
  shares of Hong Kong, each in its own board lot. A company with both lines enters once, by the cheaper.
- An idea on a line that costs at least 20 % more than the home share must still pay once half of that premium goes.
- `obliskiq universe lines [<symbol>] [--usd <n>]`: every line of a company, its cost both ways, its premium, and why a
  home share cannot be bought.
- Hong Kong's list of lots and ISINs, read once a week: an idea there needs no ISIN by hand.

### Changed

- The analyst's ideas start a new group in the forward record, since what they choose from is wider.

### Fixed

- Hong Kong's stamp duty is charged on every share of its exchange, also on a Chinese company's.
- An idea on a share class (`PBR-A`) is looked up at IBKR under IBKR's own name for it.

## [1.30.0] - 2027-01-01

The exam on companies' filings compares its favourites with a world fund a second time, on a list that could have been
bought (D242). Nothing changes in what the bot trades.

### Added

- The report of each reading picks every filing again with only what was known on its day, and gives what those picks
  made against the world fund in euros and after costs, beside the exam's own comparison.
- Real money for that model's ideas needs both comparisons. A record with only one of them cannot be read.
- `obliskiq research replay read` refuses to load, ask or report unless the second comparison is registered and locked.

## [1.29.1] - 2026-12-31

BlackRock's UK site refuses the holdings files the bot read there, on the owner's machine as in the cloud.

### Fixed

- The companies of the world fund (IWDA) and the emerging markets fund (EMIM) are read from the US-listed funds on the
  same indices, so Korean real estate and Brazilian technology and real estate have candidates again.
- Seven combinations of country and sector no longer declare that they have no company: they have.

## [1.29.0] - 2026-12-28

The search for shares is no longer of the US alone: the bot ranks, the analyst reads and an idea can name companies
listed in nine more markets (D241). Migration 034 (a new table; nothing held changes).

### Added

- The stock screen ranks the companies the iShares funds hold in Germany, France, the Netherlands, Italy, Spain,
  Switzerland, Japan, Canada and Australia, in one list with the US ones and each scored among those of its currency.
- The source `stocks_abroad`: which shares are listed there, and their annual accounts from Yahoo.
- The analyst, and `idea add --stock 7203.T`, can name one of them. The bot buys that listing and no other.
- Italy's transaction tax: 0.2 %, paid by the buyer. Before, no Italian share could be priced.

### Changed

- The analyst's ideas start a new group in the forward record, since what they choose from is wider.
- A share enters the ranking if a position of 1,500 dollars pays for its commission; it was 700, which left out
  Switzerland and Australia.
- The daily prices read 1,500 names a run instead of 1,200.

## [1.28.0] - 2026-12-28

The bot can convert euros to ten more currencies, and brings idle foreign cash home when that pays (D238). No change
of the store.

### Added

- Conversions between the euro and pounds, Swiss francs, yen, shekels, Mexican pesos and the dollars of Canada,
  Australia, New Zealand, Hong Kong and Singapore. Each pair filled both ways on the paper account first.
- The commissions of Canada, Mexico, Israel, Japan, Hong Kong, Singapore and Australia, so real money can weigh a
  share there.
- Shares are counted in the venue's board lot (Tokyo's 100). An idea too small for one lot is refused for that reason.

### Changed

- Foreign cash the book is not using comes home once its wait has cost as much as converting it, at 6.5 % a year:
  1,000 euros after about 10 days, and at once when a buy lacks euros. `execution.currency.home_return_annual`
  replaces `repatriate_above_base`.
- A share IBKR quotes in pence or agorot is not bought until that unit is handled.

### Fixed

- `reconcile accept` lasts for a negative balance in a currency the bot cannot convert, until it grows.
## [1.27.0] - 2026-12-28

Money that waits earns. IBKR pays nothing on the first EUR 10,000 of a currency, so the bot keeps in cash only
what it needs and says what for (D240). No change of the store.

### Changed

- The cash that is never invested falls from 5 % of the book to 1 %.
- A withdrawal with a date stays invested until two weeks before it (`capital.reservations.raise_days`). No idea may
  use the money meanwhile, and cash is invested for it only if that pays a purchase and a sale.
- While a brake or the alarm refuses every buy, the reserve no longer sells funds into cash; its trend brake still
  sells.
- When a recent loss bars buying a fund again for two months, its twin from another issuer is bought even where
  their correlation was never measured.
- The reserve raises for an idea in another currency what its conversion needs too, which the larger floor covered.

### Added

- Each day's report, the board and the plan say how much cash the book holds and what each part waits for.

## [1.26.0] - 2026-12-28

Before an idea in a foreign currency is approved, the bot counts what that currency is expected to lose against the
euro (D239). No change of the store.

### Added

- The inflation and the interest rate of 22 more currencies, from the Bank for International Settlements, and 13 more
  euro rates from the European Central Bank. The macro board shows the real rate of eight more markets.
- `obliskiq currencies`: what each currency is expected to lose in a year, and what its interest leaves in euros, left
  open and hedged. `--currency TRY --yield 0.38` weighs one yield.

### Changed

- An idea whose currency is expected to lose ten points a year or more must pay after that loss: its gain against its
  loss, its rank and the most its order may pay are counted in euros. A currency nothing forecasts withholds the idea.

## [1.25.3] - 2026-12-28

A buy is checked against all it may cost. No change of the store.

### Fixed

- Before a buy, the cash check read only the value of the shares when IBKR's preview gave the commission as a
  range ("3.00 ... 5.14 EUR"): it left out the commission and the transaction tax, about EUR 5 in 1,070. It now
  counts the top of the range. A preview that does not say its commission refuses the buy.

## [1.25.2] - 2026-12-28

The bot can change euros into dollars again. Since 23 December IBKR has refused its conversions on the paper
account without a reason, so no idea in dollars could be bought (D237).

### Fixed

- A currency conversion is sent as an ordinary limit order on the pair instead of with IBKR's conversion flag, which
  IBKR refuses in every form. It never takes more than the cash that was checked, and no currency goes below zero.
- The preview of a conversion is the same order that is then sent.

## [1.25.1] - 2026-12-28

Faults the first reading of the live store showed. The store does not change, and no IBKR call was made to fix them.

### Fixed

- A price IBKR serves as 0 is a missing price, not a fall of 100 %. Three Korean funds held four such days each,
  which an idea on them would have been graded on.
- Shanghai's CSI 300 fund is collected: IBKR names its contract's currency CNH, its price is in CNY, and the
  difference refused it on every run.
- Four funds listed in Milan (VHVE, TIP1D, VDTA, SGLD) ask for their history without naming the exchange, which
  IBKR refuses there. They had no price at all.
- The analyst waits minutes, not seconds, for a model that refuses for load. The mid model had lost 13 of its 21
  dossiers from 30 November to 2 December. Once a model has failed, the run asks it only once for each later call.

## [1.25.0] - 2026-12-26

The exam that asks whether a free AI picks winners from what companies file (H20, D235). It is built and has asked
nothing yet: it starts when the AI exam under way has ended, about 7 January. The store gains six tables
(migration 033), used only by the exam's own store. No IBKR call and no model call was made to build it.

### Added

- `research replay read`: loads the filings and prices, reads how many free calls a day Google gives, asks one
  filing at a time and goes on the next day where it stopped. It refuses a model that costs money.
- Two readings, each made once and not before its day: companies of all sizes from 8 February 2027, small ones alone
  from 7 July 2027. Each says in plain words what it does not show, and compares the AI's favourites with a world
  index fund.

### Changed

- Real money follows an AI that passed this exam only if its favourites also beat the world fund. `promotion status`
  says whether they did.

## [1.24.0] - 2026-12-25

Growth first, then the least risk (D232, D234): where money waits, what stops new ideas, and how much of a real
account they may hold. No IBKR call was made to build it, and the store does not change.

### Changed

- The reserve holds world equities with a trend brake in place of the cautious mix. On its next decision the bot
  sells the bond, inflation, Treasury and emerging-market funds and keeps the world fund; with a breaker tripped
  it buys nothing until `breakers reset`.
- The loss brake looks at the ideas alone. A fall of the market or of the reserve no longer shrinks or stops new
  ideas; one of 10 or 20 % in the ideas themselves does.
- With real money, ideas may hold up to half of the account, not a fifth. The smallest account that can open one
  falls from about EUR 13,800 to about 5,500.

### Added

- Before real money buys an idea of the AI: an exam its model passed, eight weeks of its ideas on paper, and a
  normal idea that costs 1 % or less to buy and sell. Until then it waits. Your own ideas ask for none.
- `promotion status`, the weekly report and its Telegram summary show those three, and `capital viability` the
  account they need.

## [1.23.0] - 2026-12-25

A share that splits is no longer read as a crash, nor one that regroups as a profit (D233). The store gains
three tables (migration 032). No IBKR call was made to build it.

### Added

- The bot looks for splits and reverse splits of what it holds, and of its open ideas, every few minutes and
  before every decision. Once IBKR's own history shows one, purchases, levels, stops and tax lots are read on
  the new shares, and Telegram says so.
- A share whose price jumps by a fifth with no explanation is neither bought nor sold until there is one, or
  until that day's close. The stop already at IBKR stays.
- `splits list` shows them; `splits settle` is for the odd case only the owner can explain, such as a merger.

### Fixed

- Ten new shares for one made the bot sell the whole position as if it had crashed; one for ten, as if its target
  had been reached; and the position was left without its protective stop.

## [1.22.1] - 2026-12-25

A share's past price is the one quoted that day, not the one a later split makes of it (D226). No IBKR call
and no change of the store.

### Fixed

- Yahoo restates past prices for every later split. The first read of a share, and the past sheets of the
  analyst's exam (H19) and replay (H15), kept them so: a sheet showed what nobody could know on its date, and
  a cheap share could pass the commission floor on a price it only had later. The splits are now undone.
- The replay judges a call's target and exit on the shares of the day it was made.

## [1.22.0] - 2026-12-25

What a machine that is off at night missed is read when it is on again, and faults found by auditing the bot's
data are fixed (D231). No IBKR call and no change of the store.

### Added

- Late runs: the newest missed run of each source, collection, compute step and of the analyst is made once the
  service is on, clear of the decision cycles (`runtime.late_run_days`, `runtime.late_run_clear_minutes`).

### Fixed

- A job that fell due while the service was still catching up at its start was lost without a word.
- Days of the SEC's index that failed, or passed with the machine off, are read later.
- After a split, IBKR's older bars stayed on the old shares and read as a crash; the history is read again whole.
- A collection run by hand during a session replaced the last close's quotes with the moment's.
- Prediction markets already over stayed on the analyst's sheet, first; the ones watched follow the next meeting.
- Prices of the listed stocks are read about once a day, not every four, and the sheet says how many are old.
- A ticker that passes to another company no longer brings the old one's prices with it.

## [1.21.3] - 2026-12-25

Five faults in how orders are priced and protected, found by checking when and how they go (D228). No IBKR
call. Orders still go in the regular session only.

### Fixed

- A share that fills in the last minutes of the order window gets its protective stop before the close. It
  could stay without one until 30 minutes after the next open. The same for a sale that did not complete.
- An idea is never bought above its own entry limit, nor well above the price where its gain stops paying its
  risk: the order used to follow the price for hours.
- An order that partly filled while it was being cancelled is retried for what is left, not for the whole.
- No false "the stop did not sell" message before the open, and one is sent when a deep fall leaves a stop
  behind after its last reprice. Before, there was silence.

## [1.21.2] - 2026-12-25

The bot's sums worked out again apart from its code; the faults found, each with a test that reproduces it
(D230). No IBKR call and no change of the store.

### Fixed

- The weekly and monthly reports show the simulated book and the broker's apart, each with its growth, the
  references over its own days and its profit by sleeve. They no longer stop at a conversion or an option.
- The weekly message in Telegram gives the growth of the bot's book, not that of the whole paper account; the
  daily one and `/status` name the whole account as such.
- Growth over less than a year is shown as it is, not as a yearly figure.
- A conversion's commission is taken from the book's euros and counted in euros by the tax record.
- A simulated purchase pays its market's transaction tax (Spain, France, the United Kingdom, Hong Kong).
- Execution costs are compared with what the cost model expects of that fund, share or option, and count the
  stops placed in shadow; an option's fill no longer stops the weekly report.
- After a restart the lots bought on one day are sold in the order they were bought.
- The alert of a protective stop that could not be put back ends once its shares have been sold.

## [1.21.1] - 2026-12-25

A share that split its stock no longer looks cheap on the analyst's sheet (D229). No IBKR call and no change
of the store.

### Fixed

- The stock screen restates earnings per share by every split since they were filed, read from the stored
  bars. A company that split ten for one had looked ten times cheaper than it was until its next annual report.

## [1.21.0] - 2026-12-24

An alarm for sharp falls outside the regular session, switched off until the owner turns it on (D225). No
IBKR call.

### Added

- `market_alarm.enabled` (off): while the service runs, the bot watches two broad funds and what it holds
  before the opening and after the close too. A sharp fall, seen twice, stops new buys and cancels those
  waiting at IBKR; a holding's fall stops the buys of that holding alone. It never sells.
- The stop ends by itself at the next close of the market that fell; `obliskiq alarm resume` ends it before.
- `obliskiq alarm status`: what the last look read of each security, and what is stopped.
- One Telegram message for everything that fell, and one when no index has had a reliable price for two hours.
- A missing, old, still or one-sided price counts as neither a fall nor calm.

## [1.20.1] - 2026-12-24

Faults found by reviewing versions 1.13.1 to 1.19.1 together: a stop's sale read as a loss, and protective
stops that were lost or refused (D223). No IBKR call and no change of the store.

### Fixed

- What a protective stop sold counts in the paper or live book even when the stop was placed while the bot
  stood in shadow. The book had lost the shares and never got the money: a false loss the brakes would act on.
- A protective stop the broker never acknowledged (a 503, a refused connection) no longer counts as
  protection for ever: after the grace period it is looked up and sent again, and never twice.
- A simulated sale no longer lowers what the bot believes the broker holds, which refused the real stops and
  exits of the same instrument.
- The alert of a stop that could not be put back after an exit ends once a stop covers the position again.

## [1.20.0] - 2026-12-24

With real money, what an idea costs is read from the gap between bid and ask in its own quote, not from an
assumption (D224). No IBKR call.

### Added

- `obliskiq capital spreads [SYMBOL ...]`: the spread each instrument shows now, or why its quote is not
  trusted. It only reads.
- Each idea opened on paper stores the spread real money would have been charged and where it came from;
  the weekly report counts how many were read and how many assumed.
- `capital viability` shows a small US company with a quote beside the one without.

### Changed

- The live cost gate no longer refuses every small company and mid-sized fund: one with a fresh, two-sided
  quote of its session is charged its real spread. A large company with a wide quote is refused.
- Without a quote it can trust the gate is as strict as before, and its reason says what was wrong with the
  quote. The 2 % ceiling, the live share and the capital do not change.

## [1.19.1] - 2026-12-24

Trades in the paper account that the bot did not order stay out of its tax record, and no longer flood
Telegram (D222). No IBKR call.

### Added

- `obliskiq tax rebuild --reason "..."`: works a paper account's tax record out again and shows what would
  change; `--confirm` records it, with the service stopped. A real account's record is never rewritten.

### Fixed

- On a paper account the tax record takes the managed book's own trades alone. On a real account it takes
  every trade in it, as before: the law matches purchases and sales by person, not by who sent the order.
- Trades the tax record cannot place make one message, with how many they are, instead of one each.
- The daily digest no longer shows other trades of the account as the bot's: it says how many there were.

## [1.19.0] - 2026-12-24

The exam of what the analyst's models know asks Gemini Helium and Gemini 3.5 Flash-Lite, on dates neither
could have read about (H19, D221). No IBKR call and no money.

### Changed

- `research replay rank` reads H19: 29 weeks from May to November 2026 with 480 companies each, and 29
  control dates with 120. It writes `research/reports/analyst-adds-recent.md`.
- A registration can ask about fewer companies on its control dates than on the others.
- The bot no longer shares its free requests with the exam.

### Fixed

- The config states the training cutoff Google gives for Gemini 3.8 Flash and 3.5 Flash-Lite, March 2026
  and not January 2025. The replay after the cutoff (H15) has the old one for `mid`, so `research replay
  probe` and `run` refuse to ask until it is registered again. `load` still works.

## [1.18.2] - 2026-12-24

A small managed book no longer converts, spends or books the rest of the account's foreign cash (D220).
No IBKR call.

### Fixed

- Under `capital.mode: cap` the bot brought home every idle dollar of the account and booked the sale to
  its own book, whose value then moved with a currency it did not hold.
- Its buys in dollars used the account's idle ones; they are now paid with dollars the book buys itself.
- Conversions already recorded are read again: each counts only as far as its money was the book's, and
  the ones the owner's connectivity tests made do not count.

### Changed

- The pre-trade gate refuses a conversion home of more than the book's own cash in that currency.
- The cost of a live idea counts a conversion unless the book itself, not the account, holds the currency.

## [1.18.1] - 2026-12-24

The book is valued on every fill, never halfway through an order (D219). No IBKR call.

### Fixed

- A start after orders filled while the bot was stopped no longer records a false loss: a book worth
  about EUR 1,000 was stored as EUR 217, which both loss brakes judge.
- The same for a sale that fills between a heartbeat and a cycle.
- While IBKR shows one side of an order without the other, the book has no value: no close is stored,
  nothing is bought or rebalanced, and ideas already held still leave by their own exits.
- Shares IBKR shows before their trade wait for it, instead of being left as the owner's for good.

### Changed

- Every decision cycle reconciles with the broker before it values the book.

## [1.18.0] - 2026-12-24

Telegram says it briefly in Spanish; the record keeps every detail in English (D218). No IBKR call.

### Added

- `owner-messages.jsonl` in the data directory: every message in full, what Telegram got and whether
  it arrived. Backups carry it.
- The cycle summary, the daily digest, the weekly and monthly reports, the bot's questions and answers
  and the deployment's alerts in short Spanish. An alert names its order, security or amount.
- `reporting.timezone`: the clock of the times in those messages.

### Changed

- `reporting.alert_language` is now `reporting.language`, for every message.
- Alerts are shorter and carry no technical line: the record has it.
- The cockpit's intents carry the security's symbol.

## [1.17.0] - 2026-12-24

The analyst's exam asks a whole sheet a call (H18, D217), so that a provider's free plan can answer it:
159 calls a model instead of 987. `llm.replay.max_usd` stays 0. No IBKR call.

### Added

- `research replay rank --cost` prints the calls left; the report, the days each model was asked.

### Changed

- `research replay rank` reads H18: 120 names a call, twenty memory questions a call. H17, which H18
  replaced before it ran, stays readable and is refused.
- A memory call that answers too few of its questions is asked for again once.

## [1.16.0] - 2026-12-24

The analyst's exam (H17) can be run: whether a model knows something about a share that simple facts
do not say. Nothing was asked of a model and `llm.replay.max_usd` stays 0. No IBKR call.

### Added

- `obliskiq research replay rank`: `--cost` prints the most the exam can cost and asks nothing; the
  run stays inside `llm.replay.max_usd` and resumes; its report reads go on, stop or cannot tell.
- The model `gemini_flash_lite_35`, which only the exam uses.
- `later_prices` for a model whose provider has announced them: Gemini 3.8 Flash from 2027-01-01.

### Changed

- Reasoning a provider counts only in a reply's total is charged as output, in every budget.
- An OpenAI-compatible answer cut at its token cap before writing anything is an empty answer: it is
  charged and asked again where the caller retries, instead of a failed call.

## [1.15.0] - 2026-12-24

What a small account can buy with real money, and a limit on what an idea may lose to costs (D216).
No IBKR call.

### Added

- `obliskiq capital viability [--capital N]`: the size of an idea, the shares it buys, what buying and
  selling them costs, and the smallest account at which a normal idea opens.
- `thesis.max_round_trip_cost` (2 %): the live account refuses an idea that costs more, or that nobody
  can price. Shadow and paper trade it, store what real money would have done, and the weekly report
  counts it.
- `promotion status`: live-small needs the capital you name for it to open one normal idea.
- Madrid's commission in the cost model.

### Changed

- The growth line, the monthly report and its alert give the ideas' live share after every ceiling.
- `capital.satellite_ceiling` sets no core budget aside, and is refused above 0.50.

## [1.14.0] - 2026-12-24

The reserve costs a fund by its size, and the alerts say in Spanish what happened, whether money
moved and what to do (D215). No IBKR call.

### Added

- The size of 33 funds, dated and sourced; VAGT and IUST, the accumulating Xetra lines, unpinned.
- `reporting.alert_language` (`es` as shipped): every alert in plain words, its technical line below.

### Fixed

- A fund of known size is no longer costed as illiquid nor by its exchange volume.
- `universe pin` writes the description IBKR gives, without which nothing is ordered.
- `preflight --execution-test --finish` sells on a delayed quote where paper accepts one.
- The heartbeat runs while jobs missed during a stop are caught up.
- The alerts of a lost session close when the session is back.

## [1.13.2] - 2026-12-23

A tripped loss brake now stops orders already planned, and the managed book cannot spend cash that
is not its own (D211). No IBKR call.

### Fixed

- While a breaker or the loss brake holds buys, a buy not sent yet waits and one resting at IBKR is
  cancelled. Sells and protective stops go on.
- With a capped book, a buy is held to the book's own cash, less reservations and other open buys.

### Added

- Alerts `order.book_cash_negative` (the book spent more than its own) and `order.cancel_failed`.

### Changed

- `cash classify` needs `--in-book` or `--outside-book` when the bot manages a capped book.

## [1.13.1] - 2026-12-23

Moving interest outside the managed book read as a 57 % loss and tripped the breakers. No IBKR call.

### Fixed

- The breakers, the loss brake and the growth correct the stored daily closes for a flow
  reclassified, cancelled or recorded late (D210). The stored values are not rewritten.
- A tripped hard breaker still waits for `obliskiq breakers reset`.

## [1.13.0] - 2026-12-08

European shares can be ordered, and the round trip covers every venue the bot buys on.

### Added

- SAN, ASML and TTE carry their descriptions, ISINs and issuers from IBKR's contract search.
- The round-trip allowlist adds SAN, ASML, TTE and the bond funds XUTD and TIUP.

### Fixed

- The owner's market-data plan drops OPRA L1: he holds the free feeds only.

## [1.12.1] - 2026-12-07

Paper round trips on delayed quotes; dollars could not be converted back to euros.

### Fixed

- `o2137` (closing quantity above the position) is confirmed for currency conversions (D209).

## [1.12.0] - 2026-12-07

A flow the broker's cash already shows can be corrected. No IBKR call.

### Added

- `obliskiq cash reclassify F<n> KIND [--outside-book | --in-book]`: cancels the flow and records
  the same amount under another kind or book, in one transaction, with a note naming the old one.

## [1.11.0] - 2026-12-07

Owner ruling: the paper account may rest orders on delayed quotes (D208). No IBKR call.

### Changed

- `execution.paper_quote_policy`: on paper, options take a fresh delayed quote; live is unchanged.
- The round trip asks the paper quote policy instead of demanding a real-time quote.

## [1.10.1] - 2026-12-07

The first paper round trips: EXV1 bought and sold; 4GLD refused for an unknown KID.

### Fixed

- 4GLD's PRIIPs KID is recorded as available (the issuer publishes it).
- The round trip reports IBKR's position lag as information, not a failure.

## [1.10.0] - 2026-12-02

A paper test of every product kind the bot trades. No IBKR call.

### Added

- `obliskiq preflight --round-trip CONID [--option call|put]`: on paper, one allowlisted product
  (or a long option on it) bought at the touch and sold straight back, tagged as a test.

### Fixed

- The halt feed records each read in the sources' health, which said "never run".

## [1.9.6] - 2026-12-02

Part B's sale rested unfilled on a delayed quote with its stop cancelled. No IBKR call.

### Fixed

- The paper order test sells only on a real-time quote.
- A test sale that does not fill is cancelled and the position's stop restored.

## [1.9.5] - 2026-12-02

Part B's sale failed without saying whether the position or the limit was missing. No IBKR call.

### Fixed

- The paper order test's sale names which input failed, with the quote behind a missing limit,
  and reads the quote once more before giving up.
- The cockpit's cash ledger dates withdrawals by the cockpit's clock, not the wall clock.

## [1.9.4] - 2026-12-01

IBKR refused every limit conversion on paper; a portal conversion filled. No IBKR call.

### Fixed

- A currency conversion sends `quantity` in the pair's base beside `fxQty`, as IBKR's tutorial
  does, never more than `fxQty` converts (D206).

## [1.9.3] - 2026-12-01

Part B bought IBKR's ticket step (100 shares) instead of one. No IBKR call.

### Fixed

- The paper order test buys a configured quantity (`execution_test.quantity`, 1 share), not the
  contract's `sizeIncrement`.

## [1.9.2] - 2026-12-01

Part B's conversion refused again on paper. No IBKR call.

### Fixed

- The paper order test skips the conversion when the cash on hand already funds its buy.
- A conversion's limit is logged with the pair's reference and tick.
- A cancelled order IBKR reports for a refused intent is no longer logged as a warning.

## [1.9.1] - 2026-12-01

The owner's ruling on IBKR's limited-liquidity warning (DECISIONS D205). No IBKR call.

### Changed

- IBKR's limited-liquidity warning (`o10336`) is confirmed: every order is limit-capped (D205).

## [1.9.0] - 2026-12-01

The owner's ruling on stops in shadow mode (DECISIONS D204). No IBKR call.

### Changed

- Shadow mode still places, resizes and restores protective stops on broker positions.
- A simulated entry gives no stop and claims no holding the broker reports.

## [1.8.4] - 2026-12-01

Fixes from the reserve's paper cycle. No IBKR call.

### Fixed

- IBKR's `Inactive` is final (rejected or cancelled): a stop left so no longer blocks a new one.
- The 3 % price-constraint warning (`o163`) is confirmed for protective stop-limits only.
- A stop placed right after a fill assigns the holding to its entry's sleeve.
- Alerts raised by shell commands clear at the next start; a shell cycle owns its alerts.
- An intent left waiting is logged with its reason.

## [1.8.3] - 2026-11-30

A conversion refused on the paper account (part B, 2026-11-30). No IBKR call.

### Changed

- A write IBKR refuses is logged with what was sent (never the account id) and IBKR's whole
  answer: its refusal of the conversion was one bare sentence, with nothing to act on.

## [1.8.2] - 2026-11-30

The analyst replay's first run on the machine was void (DECISIONS D202). No IBKR call.

### Fixed

- The replay reads earnings per share from the SEC's bulk company facts under their own unit
  (`USD/shares`): under the frames' spelling every name lacked it, the stock screen ranked
  none on any sheet, and no call could be on a stock.
- A call the provider refuses past its retries (a free tier's quota) is no longer stored as a
  sheet done or a probe answered: `run` and `probe` stop and resume the next time.

## [1.8.1] - 2026-11-30

Fixes from the owner's paper tests of 2026-11-30 (DECISIONS D201). One read-only contract
search through the owner's IBKR connector.

### Fixed

- A US stock's quote on the paper session (field 6509 `RivB`) reads as real time: the
  qualifiers `i` and `v` no longer leave it without a status, which made the pre-trade quote
  policy refuse FCX.
- The service keeps its heartbeat beside every job but a cycle, and records missed, instead
  of running, a job more than `runtime.catch_up_minutes` late after the machine slept.
- TOPIX is pinned to IBKR's `TOPX` index (17951297); BARN and LISN carry the conids pinned on
  the machine. JDEP stays unpinned: no venue serves it.

## [1.8.0] - 2026-11-27

Session 34: events and company text (DECISIONS D189, D200). No IBKR call.

### Added

- Source `sec_filings`: listed names' 8-Ks with their items, every registration form and
  pricing prospectus from EDGAR's daily index; a listed issuer's IPO terms and stated lock-up.
- The fact sheet's `events` section: dated event lines of names passing the floors, lock-ups
  ending in the next 30 days, `no_source` lines for results dates and index changes.
- The ledger's calls carry the kinds of the event lines they cite; the dossier reads the
  candidate's 10-K, 10-Q and recent 8-Ks; the digest has an `events` line.

## [1.7.0] - 2026-11-27

Session 35: the analyst replayed after its models' training cutoff (H15, DECISIONS D191, D199).
No IBKR call.

### Added

- `research replay load` rebuilds each registered Monday's sheet from the SEC and Yahoo as it
  stood, in a store of its own; `probe` asks each model what it remembers first.
- `research replay run` replays `lite` and `mid` on 172 sheets each, resumable, inside the
  owner's cap `llm.replay.max_usd` (0 as shipped); `report` grades every call at once.
- `scoreboard ledger` shows the replay's record beside the forward one, never summed with it.

## [1.6.0] - 2026-11-27

Session 33: the analyst on several models side by side (DECISIONS D188, D198). No IBKR call.

### Added

- Three analyst segments, each a scan model, a dossier model and a share of one monthly budget;
  only the trading segment's theses take slots, the others are graded in the idea ledger.
- A daily scan names candidates, a dossier per candidate writes its thesis, and a weekly review
  judges each open thesis and call; reviews are stored and graded and change nothing.
- Anthropic's Messages API beside Gemini; a provider without its key is `no_key`, a spent share
  is `budget`. `llm status`, the digest and the weekly report show each segment's spend.

## [1.5.0] - 2026-11-25

Session 32: the idea ledger, every idea graded forward (H14, DECISIONS D187, D197). No IBKR call.

### Added

- Every idea that passes its own checks is written into the ledger, traded or not, and graded
  daily at its own levels against the equity reference after costs, by segment, source and event.
- `obliskiq scoreboard ledger` and a weekly-report section say, in plain words, each group's
  record, its verdict or "too few", and how far each segment's stated probabilities can be trusted.
- A segment whose calibration passed offers the book's free slots to its best ideas first.

### Changed

- The analyst states the probability its target comes first, at most three drafts a run.

## [1.4.0] - 2026-11-25

Session 31: any listed US stock as a thesis, the hunting share and the reserve's funding sale
(DECISIONS D195, D196). No IBKR call.

### Added

- A stock on the SEC's listings becomes a thesis (`idea add --stock`, or the analyst naming one
  from the sheet's screen); shadow fills it, paper and live wait for its ISIN (`idea isin`).
- `obliskiq universe contract TICKER...` prints a listed stock's contract info fields.
- The reserve's funding sale: an approved thesis without free cash is funded by pro-rata sales
  of the reserve, never one the two-month rule would defer.
- The hunt beside the 50 % bar in the digest and `status`: the share, capital in theses and in
  the reserve, the growth a year after tax and this year's, "bar, not forecast".

### Changed

- `thesis.capital_share` is 1 in `config/owner.yaml`; the reserve's budget gives up what the
  thesis book holds or has approved, and the thesis book decides first in each cycle.

## [1.3.0] - 2026-11-25

The owner's two rulings on the challenge (DECISIONS D193, D194). No IBKR call.

### Added

- The loss brake: from a fall of 10 % of the managed book from its highest daily close a new
  thesis is entered at half its size, and from 20 % none is entered until the book recovers
  (`portfolio_circuit_breaker.loss_brake.steps`). It excuses nothing for the market's own
  fall, sells nothing and needs no command.

### Changed

- The reserve runs A, the static risk balance (`core.variant` in `config/owner.yaml`).
- The 50 % bar is read as the compound growth of the last three years.

## [1.2.0] - 2026-11-25

Challenge and redesign: the stock screen ranks days after it starts, not a year, and the
analyst's models get a fast first reading (DECISIONS D190 to D192). No IBKR call.

### Changed

- A stock's first read loads 400 days of bars (`stocks.bars.first_read_days`), so the screen
  ranks after its first pass. While the trend window reaches back before the first listing
  snapshot, the sheet says that the industry trend counts only the names listed then.

### Added

- Session 35, a replay of the analyst after each model's training cutoff under a
  pre-registration of its own (H15): a record apart that chooses among segments and moves no
  capital.
- The roadmap starts with the screen, which needs no broker, and holds two rulings put to the
  owner: how the 50 % bar is read with a loss brake in absolute terms, and a defensive reserve.

## [1.1.3] - 2026-11-25

Truth pass after the design session: no document describes the earlier direction. Documents only.

### Changed

- README, MASTER_PLAN §5.1, §5.2, §5.5, §5.10 and §5.19, the roadmap's follow-ups, the session
  prompts' opening and the cockpit skill name the thesis book as the return engine and the
  reserve as where capital waits (DECISIONS D185).

## [1.1.2] - 2026-11-25

Design session: the owner's ruling that ObliskIQ is a wealth manager that hunts with the whole
account, not a manager of ETFs (DECISIONS D185 to D189). Documents only; no IBKR call.

### Changed

- The thesis book is the return engine and may hold all investable capital while its forward
  record stays above its boundary; capital without a thesis waits in the reserve, which sells
  to fund an approved thesis. 50 % a year is the bar every report shows, never a floor.
- The levers in and out are written down; the mandate is not widened (D186).
- Sessions 31 to 34 are specified, each with its model and effort: any listed stock and the
  funding sale, the idea ledger (H14), the analyst on several models, events and company text.
- `AGENTS.md`, `MASTER_PLAN.md` §1, §5.5, §10 and §11, and the roadmap's next steps say so.

## [1.1.1] - 2026-11-20

Maintenance: dependencies, and one decision number corrected. No IBKR call.

### Changed

- Minor and patch updates of the Python dependencies and of `setup-uv`; playwright is held at
  1.64.x, the only version the Gateway login is verified on, and Dependabot ignores newer ones.
- Session 20's flow-timing decision is D184; D180 is the Hunter ruling alone.

### Fixed

- `stock_bars` no longer reads as stale on Monday mornings: its health allows 80 hours, past a
  weekend's gap between runs.

## [1.1.0] - 2026-11-17

Session 30: free US stock data collected forward and kept, and an untested stock screen on the
analyst's fact sheet (DECISIONS D183). No IBKR call.

### Added

- Three sources: `stock_listings` (the SEC's listing snapshots, the names that leave them, each
  company's SIC), `stock_fundamentals` (XBRL frames stored as read) and `stock_bars` (Yahoo's
  daily bars, chained forward; an empty answer is `unresolved`, too many make the run
  `throttled`, never a delisting).
- The `stock_screen` view: the names passing the thesis book's floors, ranked by cheapness,
  quality and their industry's 12-1 return; `immature` until twelve months of bars are held.
- The fact sheet's `stock_screen` section, each name labelled `untested (D180)`; the sheet's
  sections are part of the analyst's segment, so theses written with it are a new group.
- One digest line (names listed, names left, the screen's status) and the owner's start command
  in the runbook.

## [1.0.1] - 2026-11-17

Design session: the owner's proposal of a paid and a free Hunter, challenged and decided
(DECISIONS D180). No code changed.

### Changed

- One Hunter: the data source, market and span belong to a pre-registration and are never
  switched at run time; a vendor's credentials alone fund nothing.
- No backtest on a history that drops delisted companies, no penalty for incompleteness, no
  automatic choice of market. Yahoo was found to drop delisted names in Japan, the United
  Kingdom, Germany and the United States.
- Session 24 returns only when a hypothesis reaches a probability of a sufficient outcome of
  0.5 and the owner holds a source that passes a delisting adequacy check; Session 26's gate
  is unchanged.
- Session 30 is added: free US stock data collected forward and kept, and an untested stock
  screen on the analyst's fact sheet, graded forward through the thesis book.

## [1.0.0] - 2026-11-16

Session 20: the build is complete. A failure-mode audit, three silent failures fixed, the guards
proven by mutation, the legacy snapshot removed and the documents made true. Nothing has filled
on paper yet: what remains is the owner's checklist in `docs/ROADMAP.md`.

### Fixed

- New risk needs a green reconciliation that exists and is at most 15 minutes old: a machine
  that had never reconciled, or whose last run was days old, no longer clears, stages or plans a
  buy (D179). The paper order test and the execution test reconcile before they place.
- An owner's deposit or withdrawal enters the time-weighted return on the day the account's cash
  showed it, so a transfer credited days after it was announced no longer reads as a loss and
  can no longer trip a breaker (D184).
- `update.sh` rolls back and alerts when a unit will not stop or start and when it is
  interrupted, instead of leaving the machine on an unjudged version (D182).

### Added

- `docs/AUDIT.md`: the ten most probable silent failures, each with the test that fails without
  its guard, and the mutation pass over the six money-path packages.
- `docs/knowledge/legacy-findings.md` and the owner's ordered checklist in `docs/ROADMAP.md`.

### Changed

- `legacy/` and its tooling exclusions are removed; release `v0.28.0` holds the snapshot (D181).
- `starlette` 1.10, `cryptography` 50 and `soupsieve` 4.1 replace versions with published
  advisories.

## [0.28.0] - 2026-11-16

Session 19: the owner watches, steers and stops the bot from Claude, Telegram or a daily
dashboard, and the bot deploys, updates and rolls back unattended on a small Linux machine.

### Added

- The MCP cockpit (`obliskiq cockpit serve`): 21 tools behind a bearer token, `/healthz`,
  `/dashboard`; it opens no brokerage session and reads the service's board (D178).
- The Telegram bot: status, positions, intents, theses, questions, settings, `/set`, `/deposit`,
  `/withdraw`, `/answer`, `/confirm`, `/pause`, `/kill`; free text through CommandParser's grammar.
- Settings: `obliskiq settings set|diff|history`, remote changes that only tighten risk or stay in
  bounds, every change audited and applied at the next cycle boundary (D176, D177); `obliskiq pause`.
- The daily dashboard and the board after each digest; `obliskiq dashboard` and `obliskiq health`.
- `obliskiq preflight --full`: the read path, the venue, a whatif never placed, a Telegram test.
- The deployment image (Ubuntu 26.04, Python 3.14, Java 11, the Gateway inside, D175), built in PR
  CI and published for amd64 and arm64 on each release; units, backup, restore, `update.sh` with
  rollback, and `docs/DEPLOY.md`.

## [0.27.0] - 2026-11-15

Session 18a: the thesis book's capital follows H13 on its own record, the weekly forecast panel
produces its forecasts, and the promotion gate reads the broker session's re-logins.

### Added

- H13's record: the thesis book and its matched twin after tax at liquidation, x_m on the book's
  recorded capital, the looks at month 6k per record, source, analyst segment and conviction,
  each recorded once (D173).
- The thesis book's live share from H13's looks (exploration share, steps, back to shadow), and
  a held-back source or conviction applied on the live account; an H13 section in the monthly
  report.
- The weekly forecast panel's producer on the analyst's model and budget, once per ISO week,
  with its calls costed against the LLM budget (D174).
- The broker session's alerts in the store; L1's "every daily reset re-logged" is measured (D172).

## [0.26.0] - 2026-11-15

Session 18: the system measures itself under one locked pre-registration, and capital and the
live levels follow that measurement.

### Added

- `research/preregistrations/scoreboard.md` (#71) and its lock: ρ = 0.25 estimated from history;
  forward grading under D62 with minimums in effective observations (D169).
- Forward grading of every layer's calls (signals, patterns, theses per source and analyst
  segment, the weekly panel by rank IC), Brier and reliability, calibration for sizing and
  empirical-Bayes component weights.
- Monitoring of each active layer against its twin (gap and twin boundaries, monthly looks,
  alpha spending) with a freeze or a return to shadow; the pattern lifecycle shadow → active.
- The live allocation rule (`capital/allocation.py`): first shares, steps at looks, the thesis
  book's exploration share, every change audited (D171).
- Performance (TWR, the references, each sleeve's profit, realised tax) and TCA (arrival, fill,
  cost model by venue, order type and quote status).
- The promotion gate L0–L3: `obliskiq promotion status|drill`; a live level needs its passed
  verdict, profile `live` and the owner's command (D170).
- `obliskiq scoreboard grade|report|month|unfreeze`; weekly and monthly reports, written and
  summarised to Telegram after the digest.

## [0.25.1] - 2026-11-15

Owner ruling: Session 24 is not run and no price history is bought for the Hunter's test (D168).

### Changed

- ROADMAP: Session 24 recorded as not run; Sessions 18 and 26 read it.
- Session 18's precondition names the record.

## [0.25.0] - 2026-11-15

Session 29: a thesis, bullish or bearish, can be held as a long call or a long put, and each
option is graded beside the same thesis in its underlying.

### Added

- `obliskiq idea add --as shares|option|auto`: a target below the invalidation is a long put or
  nothing; `auto` takes the option when the options sleeve's gates pass, otherwise the
  instrument (DECISIONS D167). The analyst's drafts are `auto`.
- The link from a thesis to the options sleeve: one block in whole contracts inside the pool and
  the friction gate, entered through the pre-trade gate; exits by the thesis's levels and
  horizon, the mandatory close, a confirmed zombie and the scaled exit; the penalty ledger
  written by the fills, the reviews and the book's qualifying gains.
- Each option's twin in the underlying at the base size; the digest and `idea show` give
  premium at risk, the penalty balance and the record per direction. H8 is in the registry
  with its forward grading rule.

### Changed

- Migration 016 rebuilds `theses` (what an idea may be, and is, held as) and adds
  `thesis_options`; existing theses are held as shares.

## [0.24.0] - 2026-11-14

Session 28: the engine proposes its own theses from dated facts, and writes a second opinion on
the owner's; both are graded forward.

### Added

- The fact sheet (`grid/facts.py`, `obliskiq llm facts`): one point-in-time text of numbered,
  dated, statused lines from the measurement store and the sources, with no account figure
  (DECISIONS D166).
- The Analyst (`llm/analyst.py`, DECISIONS D165): drafts checked one by one and handed to the
  thesis book's intake as source `analyst`; a second opinion on each owner idea, stored with it,
  Brier-graded and shown in the digest and `idea show`; every call stored per segment.
- The service runs `compute all` and then the analyst once a day after New York's close;
  `obliskiq llm analyst` runs it by hand.

### Changed

- The extractor and the analyst share one monthly LLM budget; `llm status` shows both segments.

## [0.23.0] - 2026-11-14

Session 25: a falling managed book freezes its own new buys and then stands itself down to
shadow, selling nothing.

### Added

- The book's breakers (`decision/breakers.py`, DECISIONS D163–D164): each cycle stores the
  managed book's value and the equity reference's; the day's last cycle's is the close, and a
  value read inside the day never raises a peak. Both measure the book's fall, the owner's flows
  neutralised, beyond the reference's over the same days.
- Rolling month (lite's `portfolio_circuit_breaker` keys: 15 %, 30 days, 2 observations): the
  core's rebalancer and the thesis book make no buy while it is tripped or unreadable; sales
  are unchanged.
- Hard (`hard_drawdown_pct`, 25 %): the mode is forced to shadow and the trip latched until
  `obliskiq breakers reset`; an upgrade is refused meanwhile.
- The digest, `obliskiq status` and the run log's `breakers` step show each breaker's state,
  `n/a` below the minimum observations.

### Changed

- A stand-down to shadow holds when the store cannot record it: the `FORCED_SHADOW` file keeps
  the mode at shadow until the owner's next upgrade.

## [0.22.0] - 2026-11-13

Session 23: before any purchase, the owner learns which price history the Hunter's test would
need, what it costs, and that no test in its sequence can be expected to decide.

### Added

- `obliskiq research power` reports, for a cross-section test that states the net effect the
  literature supports (`supported_effect` with its source), the probability of a sufficient
  outcome at it, and names each test below `research.decision.min_sufficient_probability`
  (0.5, DECISIONS D154).
- `research/reports/hunter-feasibility.md`: vendors of US prices that keep delisted companies
  and of option history, with prices and licences read 2026-11-13; the SEC's free filings,
  measured; the universe floors computed from the account; power before data for the Hunter's
  fixed sequence. Its recommendation: do not buy (DECISIONS D162).

## [0.21.0] - 2026-11-13

Session 27: the owner hands the engine an idea with one command; the engine judges it at one
gate, trades it in shadow or on paper inside its rails and grades it.

### Added

- `obliskiq idea add|list|show|withdraw`. An idea names its instrument, what is expected, a
  target, an invalidation and a horizon, with a conviction; one that lacks any of them is refused
  with the reason and not stored.
- The thesis book (`engines/thesis`, `decision/rebalance_thesis.py`): a deterministic gate with
  reason codes, at most `thesis.max_positions` slots in order of arrival, conviction sizes inside
  the position cap, the thesis's own exits (target, invalidation, horizon, a stop resting at the
  invalidation) and a grade for every closed thesis, per source and conviction. With no idea the
  book holds nothing.
- H13 is pre-registered and locked (`research/preregistrations/thesis-book.md`): how the book's
  forward record steps its capital on the live account or returns it to shadow.
- A stock candidate outside `config/universe.yaml` is resolved through IBKR's contract search
  when its thesis needs it, pinned, and described to the order path, the eligibility policy and
  the tax book.
- The digest shows the open theses, each withheld idea with its reason, and the graded record.

### Changed

- In shadow and paper the thesis book takes `thesis.capital_share` (a tenth) of investable
  capital from the satellite's budget, so the reserve's budget there is 85 % (DECISIONS D159).
- A decision cycle has a fifth step, `thesis`, between `rebalance` and `execute`.

### Fixed

- A sell could never be simulated in shadow: the pre-trade gate counted it against the broker's
  position, which holds no simulated fill. It is now counted against the shadow book's own fills.

## [0.20.2] - 2026-11-13

Session 22: a fresh process can place an order on paper, and the owner has one command list from
the order test to `serve`.

### Fixed

- The order client reads the live orders once per brokerage session before the read that
  counts: IBKR's first answer after a login is not a complete snapshot, and the pre-trade gate,
  the cOID lookup and the reconciliation refused it (DECISIONS D158). A failed pre-read, or a
  second read that is still incomplete, places nothing.

### Added

- `obliskiq preflight --paper-order-test` prints the `snapshot` flag of the session's first two
  live-orders reads; `obliskiq intents list --history` prints each intent's recorded history, a
  declined warning in IBKR's own words among it.
- docs/RUNBOOK.md: one ordered list for the owner, from the paper order test and the execution
  test through the history the reserve's trend brake reads and the reserve's paper cycle to
  `serve` and the ten shadow days.

## [0.20.1] - 2026-11-10

The thesis book's instruments, bearish views and options, from the owner's questions.

### Changed

- The thesis book takes any eligible instrument, and a bearish view is a defensive instrument
  or a long put; its position count grows with capital by configuration.
- A thesis may be held as a long call or put, paid from the book's capital inside the option
  budget and graded beside its underlying (DECISIONS D157); Session 29 builds the link.
- Session 27 resolves an instrument outside the universe file before it trades.

## [0.20.0] - 2026-11-10

An owner ruling and a challenge review: the engine trades written ideas of its own and the
owner's and grades them, and a test is run only for the outcome that funds.

### Added

- The thesis book in the plan: at most eight positions on written ideas from the LLM analyst
  and the owner, one deterministic gate, capital by the forward record (DECISIONS D156).
- Sessions 27 (thesis book, with `obliskiq idea add`) and 28 (LLM analyst); H12 and H13 in the
  registry.

### Changed

- A test is not run when its probability of a sufficient outcome, at the effect the literature
  supports, is below 0.5; θ is never raised to meet it (D154, amending D150).
- The Hunter's stock test starts with one composite, H12, measured against its own universe;
  tiers and single hypotheses follow in a fixed sequence (D154, amending D153).
- Capital steps beyond 50 % count live-account months only (D155, amending D149).
- Sessions 22 to 26: the conversion's `o10164` gets an owner, the run's place and the data's
  licence are stated, and dividends, splits and mergers reconcile without the owner.

## [0.19.1] - 2026-11-10

An owner ruling: the Hunter hunts on every size and instrument, and the aspiration is 50 % a
year or more.

### Changed

- The Hunter's universe is stocks of any size; each hypothesis is tested on the whole universe
  and by pre-registered size tier, and long options enter through H8 and the sleeve (DECISIONS
  D153, amending D148 and D60's figure).
- Sessions 23, 24 and 26 read D153: size tiers are counted, powered and registered as tests.

## [0.19.0] - 2026-11-09

Owner rulings and the build path: growth first, the Hunter as the return engine, and a shorter
road to a bot that trades and a test that can say yes.

### Changed

- The reserve runs `D50`, global equity with the trend brake, by the owner's ruling in
  `config/owner.yaml`; the drawdown point of D88 and D91 is withdrawn (DECISIONS D147).
- The Hunter is a systematic book of small- and micro-cap stocks; the event sleeve and the LLM
  layer wait for evidence (D148). Its capital is automatic: 50 % on a sufficient test, then to
  100 % by a live rule (D149).
- The session order: 22 to 26, then 18, 19 and 20; Sessions 15, 16, 17's rest, 19a and 21 run
  on a condition (D150). Prompts for Sessions 22 to 26 in `docs/SESSION_PROMPTS.md`.
- `AGENTS.md`: build for evidence, short records, effort by risk, Dependabot in the maintenance
  session; the coverage floor is fixed (D152).
- `docs/ROADMAP.md` holds the latest log entries and "Where the evidence stands"; older entries
  are in `docs/archive/ROADMAP_LOG.md`.

### Added

- H3, H10 and H11 as ideas in `research/pattern_registry.yaml`.

## [0.18.0] - 2026-10-25

Session 13, the core engine: the variants Session 4c registered, built from configuration on the
rules research tested, with A (the owner's point) by default. The live core and the simulator
share one mechanism, and a parity test holds them to the same targets and trades. Rebalancing is
cash first, sells only beyond the outer band and is tax-aware. Each role's fund comes from the
vehicle selector.

### Added

- `engines/core/` (DECISIONS D140): the core's rules (role targets, the trend scale, the outer
  band, losses-first sales, held costly reductions), the risk balance and equity overlay, whole-unit
  delta trades with one buy scale, the ten registered variants, month-end history from the market
  store, and `plan_portfolio` → `TargetPortfolio` (`domain/core.py`) with its trigger (start, band,
  cash, hold), each role's status and reason, and the trades withheld with why.
- `decision/core_vehicles.py` (D143): each role's primary from the vehicle selector and its swap
  partner when the variant trades tax-aware; held vehicles kept, closed when no longer proposable,
  and sold when no role names them.
- `decision/rebalance_core.py` (D142, D145): the core's rebalancer over the engine's target
  portfolio, under the live guards (identity, venue, working intents, reservations, the two-month
  rule, the minimum trade, the commission, spendable cash), without stops.
- `capital/core_value.py` (D146): the core's `StrategyValue`; the reservation planner measures a
  core position's overweight against the core's last target portfolio.
- `orchestration/correlations.py`: the selector's tracking and the partners' correlations read
  from the research store once a day.
- Config: `core.variant` (A), `core.cash_role`, `core.environments`, `core.risk`, `core.bands`,
  `core.tilt`, `core.tax_aware` and `core.variants`, held to the pre-registration by a test (D141).
- `quant/trend.py`: `trend_measures` and `settled`; `BaseRates.per_base_on`; `TaxHooks.basis`.
- Tests: the parity test against the simulator, every variant's acceptance on the shipped universe
  for a small and a large account, the risk budget against skfolio (a test-only dependency, kept
  out of the package by an import contract) and the legacy optimiser's still-valid cases.

### Changed

- `research/strategies.py`'s `CoreStrategy` runs on `engines/core`'s rules and adds only
  total-risk scaling; `research/simulate.py` sizes its trades with `engines/core/trades.py`.
- The service confirms every vehicle a core role may hold at start; the digest and the plan show
  the core's variant, trigger, trend date and each role's status.
- docs/RUNBOOK.md: the core's live paper cycle replaces Session 6's.

### Removed

- The Session 6 skeleton: `core.skeleton_targets`, `decision/rebalance_basic.py` and
  `trading.inner_band` (the core's bands are `core.bands`).

## [0.17.0] - 2026-10-24

Session 12, the engines and the gates: the option surface per underlying, the options sleeve
behind its activation condition (it runs in shadow and logs its would-be entries), the FX,
commodity and equity-risk engines, the candidate gates composed once, and the commodity curve's
contango check for futures-tracking products.

### Added

- `decision/gates.py` (DECISIONS D139): `CandidateGates`. One composition of instrument, tenor,
  catalyst buffer, mandatory close, liquidity, smile, concurrency and pool gates, plus the entry
  gates (position size, payoff ratio, entry range, theta budget). Each refusal has a reason code.
  An untested gate is never a passed one.
- `grid/option_surface.py` (D136): per underlying and tenor, the implied vol at the money and at
  each wing's |delta|, skew, theta share and liquidity, plus the IV percentile and term slope, as
  measurement leaves; `surface_view`.
- `engines/options_sleeve/` (D135, D138):
  - the penalty ledger: pooled budget, penalty booked at detection, recovery on qualifying
    realised gains, reconciled on close;
  - the strike-smile N(d₂) zombie test over consecutive reviews, and the theta budget;
  - date rules from the last tradable session;
  - the concurrency cap and the minimum premium;
  - the three-legged activation condition with its friction gate;
  - the shadow log.
- `engines/fx/`: base rates from the macro board, the four-way decomposition (local and base,
  nominal and real), the depreciation and inflation flags, and the carry-illusion test, as leaves
  of each grid market.
- `engines/commodity/`: curve shape and wrapper choice, positioning, cycle percentile and
  inventory against its seasonal band, as leaves of each futures root. `CurveContangoCheck` for
  the `eu_priips` policy (D137).
- `engines/risk/`: volatility-scaled and trailing stops on ATR, the averaging-down rule and the
  pre-earnings decision.
- Migration `012_engines.sql`: the `market` and `commodity_root` entity kinds, plus
  `option_positions`, `option_ledger`, `zombie_observations` and `option_shadow_entries`.
- `obliskiq compute` gains `surface`, `fx`, `commodity` and `sleeve`; `all` runs eight steps.
- Config: `config/defaults/{options,risk,fx,commodities}.yaml` with lite's values, lite's
  remaining `tenor` keys, `liquidity.spread_waiver_min_open_interest`, the entry discipline's
  top-decile rule and `grid.option_surface`.
- `docs/knowledge/commodities.md`, condensed from lite's commodities reference.

### Changed

- The census runs the candidate gates over the sleeve's candidates and reports `viable`, `thin`,
  `untested` or `no_data`. Its step is ok only when viable. It takes the pool from a caller that
  read the account; offline, the pool's gates are untested.
- Candidates skip a chain older than `grid.freshness_days.option_chain`, and a surface that old
  leaves the IV-percentile gate untested.
- `Smile.iv_at_delta`; the grid's skew and term-structure cells take any chain source;
  `measured_session` takes an optional indicator.

## [0.16.0] - 2026-10-23

Session 11, the measurement store and its views: one long-format store of every measured leaf,
with the equity grid, the macro board, four ranked views, the cross-asset correlation matrix and
the census read from it; the session's implied-vol solve; a HAR-RV realised-vol forecast and
per-instrument overnight-gap distributions with earnings flagged. Compute touches no network.

### Added

- Migration `011_measurements.sql` and `store/measurements.py` (DECISIONS D130): one row per
  entity, leaf and session with its status (`ok | n/a | stale | inapplicable`), reason and reason
  code, `n_obs`, window, units, source, the weakest market-data status behind it and the
  SHA-256 of its inputs; `CHECK`s refuse an incoherent row.
- `grid/`: frames (bars, release-dated macro, FX, CPI year on year, positioning, chains); the 15
  indicator families with their 45 leaves per cell, lite's estimators (Parkinson, Garman-Klass
  with the restated-open refusal, close to close) and window honesty; per-input freshness and the
  macro blanket; the equity grid (market × sector) and the macro board (region × asset class,
  D131) builders and views; four ranked views with trajectories; the cross-asset correlation
  matrix keyed on legs with its norms and shifts; family reach and the census.
- `grid/iv_session.py`: the session's implied-vol solve on chains priced without vols, written
  to the snapshot's own column with its method; degraded runs counted.
- `grid/har.py` and `grid/gaps.py` (D132, D133): HAR-RV by numpy least squares at 21 and 63
  sessions, and overnight-gap quantiles with and without earnings, as instrument leaves.
- `obliskiq compute <solve-iv|measure|rankings|census|all>` under one run record, with
  `--as-of` and `--dry-run`; the compute import contract covers `orchestration.compute`, and a
  test runs it with network sockets refused.
- `config/defaults/grid.yaml` (lite's `grid` and `census` values) and
  `config/defaults/screen.yaml` (lite's two IV-percentile bounds); `smile.skew_delta`,
  `smile.term_structure` and `numerics.implied_vol.solve.risk_free_series`.

### Changed

- The macro board's labels are a closed vocabulary bound to their asset class and series count,
  and an asset class the code cannot read is refused (`schema_universe.BOARD_LABELS`).
- `us.credit` reads BAA10Y and `us.vol_index` VIXCLS over VXVCLS (`config/universe.yaml`).
- A collector's snapshot re-upsert keeps the session's solved implied vol.

## [0.15.0] - 2026-10-23

Session 10, macro, positioning, insiders and events: every source besides IBKR declared with what
consumes it and how its rows are dated, and the ones a hypothesis, a Hunter component, a view or a
safety rule consumes collected point in time; the single-stock halt feed in the calendars; the
catalyst calendar; source health and schedules; a minimal EventExtractor that starts H7's clock.
H7 was pre-registered in its own pull request (#46) before any extractor run.

### Added

- `config/sources.yaml` (DECISIONS D124): providers with their consumers, activation condition,
  release-date policy, schedule and staleness window; 74 macro series, 11 CFTC contracts, curated
  prediction markets, GDELT queries, news feeds, the halt feed and the catalyst calendar. A
  backtest read refuses a series without a defensible release date.
- `data/macro/`: FRED and ALFRED (`output_type=4`, vintage windows, `value_vintage`), the ECB and
  the SDMX decoder, EIA v2, ONS, StatCan, the BoJ, the BIS and the Fed's excess bond premium, with
  units and frequency guards and per-target refetch windows.
- `data/positioning/` (D126): the CFTC's annual archives and Socrata; net non-commercial share of
  open interest, its percentile with warm-up and velocity, dated by release.
- `data/insiders/` (D126): SEC Form 4 collected forward from EDGAR's daily index, one parser for
  any research loader, cluster inputs by filing date.
- `data/events/` (D127): Polymarket and Kalshi snapshots with velocity; GDELT's whole UTC days and
  Welford pulse with warm-up; RSS, RDF and Atom feeds stored raw and deduplicated, an issuer
  filing's press release read from EDGAR; VADER's fallback tone; Yahoo earnings dates
  (research-grade); the catalyst calendar.
- `calendars/halt_feeds.py` and `data/halts.py` (D125): Nasdaq Trader's trade halts as instrument
  incidents through `Calendars.accept_incidents`, read by the heartbeat, the last state kept and
  restored, repeated failures alerted.
- `data/runner.py` (D129): any built source run by name, its run recorded as its health (ok,
  stale, failing); source jobs `source:<id>.<n>` at each source's scheduled moments.
- `llm/` (D128): the EventExtractor over one configured provider, the `ExtractedEvent` schema,
  escaped template-string prompts and their hash, one retry then fail closed, the monthly budget,
  every call stored append-only; run after each news source and by hand.
- `research/preregistrations/llm-events.md` and its lock: H7 as a forward test (`kind:
  forward_test`); H6, H7 and H9 in the pattern registry.
- Commands: `obliskiq sources list|health|run|backfill|catalysts`, `obliskiq llm status|extract`;
  `obliskiq status` and the heartbeat file report each source's health.
- Migration `010_sources.sql`; `GEMINI_API_KEY` in `.env.example`, read by the name
  `config/llm.yaml` gives (`Environment.named_secret`).

### Changed

- XNYS takes the single-stock halt feed beside XNAS (`venues.yaml`).
- `util/yahoo.py` holds `yahoo_symbol`, shared by the research loader and the earnings collector.
- The CFTC's archive needs a named user agent (`sources.user_agent`); EIA's weekly stocks are
  dated ten days after the week, not lite's three.

## [0.14.1] - 2026-10-23

The owner's ruling on swap partners (DECISIONS D123).

### Changed

- `config/owner.yaml`: `vehicles.swap_partners.same_index: true`. A swap partner may track the
  same index as the vehicle it replaces when it comes from another issuer; the expert default
  stays off. World equity gains a partner (SPPW and XDWD).
- MASTER_PLAN §11 records the ruling; §4, §5.4 and the glossary describe a partner accordingly.

## [0.14.0] - 2026-10-22

Session 9, broker capabilities and the vehicle selector: what the Web API can do per asset class
and venue, recorded as configuration and read by a gate; two to five confirmed UCITS candidates
(ETCs for gold) for each of the core's nine roles; the selector that turns an exposure into ranked
eligible vehicles with reasons; swap-partner groups. No IBKR call from the session: the readings
are the owner's paper run and lite's, and the probe is a command for the deployment machine.

### Added

- `config/defaults/capabilities.yaml` and `decision/capabilities.py` (DECISIONS D119): search,
  quote, order (whatif), order types and algos per asset class and venue, each verified only on
  the Client Portal route; the selector refuses a vehicle whose search, quote or order is not
  verified; trading permissions held where a preview was accepted.
- `execution/capability_probe.py` and `obliskiq universe capabilities [--probe]`: the readings,
  and on the deployment machine a whatif-only probe of every check that prints what to record.
- `core.roles` (D121): the nine roles of Session 4c's variants with the research series each is
  measured on; 30 more universe instruments, among them the EUR-hedged classes IWLE, IBC5 and
  IBB1 as distinct vehicles, confirmed on the issuers' pages and justETF, conids pinned by ISIN;
  Xetra's ETF segment `IBIS2`.
- `decision/vehicle_selector.py` (D120): gates (tradable, mandate, eligibility, qualification
  rules for further types, hedged classes, capability) and a ranking on all-in cost, tracking,
  liquidity, tax, currency, trading window and market data, weighted by `vehicles.ranking`.
- `decision/swap_partners.py` (D122): partners from another issuer, on another index unless the
  owner enables `vehicles.swap_partners.same_index`, above `min_correlation`.
- `quant/tracking.py` and `research/tracking.py`: monthly return correlations in the base currency,
  point in time, over `vehicles.correlation`.
- `obliskiq universe vehicles <exposure> [--primary SYMBOL]`.
- `es.yaml: retained_income` (LIRPF art. 94): an accumulating class defers the tax on what it
  retains; the tax policy describes it.
- `docs/knowledge/ibkr-capabilities.md` and `docs/knowledge/universe-sources.md`.

### Changed

- `es.yaml: swap_partner.differ_in_index` is false: the law requires another issuer (RIRPF art.
  8); a different index is the owner's default in `vehicles.swap_partners.same_index` (D122).
- The skeleton's role `euro_govt_bonds` is `euro_govt_intermediate`; IBGM fills it.
- An ETC is taxed as a debt security (`SecurityKind.BOND`).
- Italy's transaction-tax note cites Legge 199/2025's official text; the rate stays unentered.

## [0.13.0] - 2026-10-22

Session 8, the universe and the market-data collectors: a global universe in which any instrument
can be data and only eligible ones can be bought, stock candidates for every grid cell, venue
profiles, the `eu_priips` eligibility policy and the collectors, scheduled per venue after its
close. No IBKR call from the session; the holdings files and the research history were loaded live.

### Added

- `config/universe.yaml` (DECISIONS D112): lite's universe ported whole, with roles, attributes
  (domicile, UCITS, KID, share class and hedge, fee, lot, inception, ISIN, issuer, replication) and
  exposures (core roles, grid cell, macro board), IWDA, EMIM and IBGM, and the sixteen iShares US
  country funds; the loader merges it and the schema refuses an incomplete grid or macro board.
- `jurisdiction/eligibility_eu_priips.py` (`eu_priips`, D113), selected by `es.yaml` and read by
  pre-trade: eligibility computed from the attributes, options on ineligible ETPs with the
  mandatory close, a `ContangoCheck` that fails closed until Session 12, corporate bonds off;
  leveraged and inverse products rejected at ingestion (`universe_rejections`).
- Venue profiles (D114): listing currencies, trading permission and board lot per venue with
  sources; venue XTAE and ten IBKR codes; `market_data.feeds` and `owner.yaml: market_data.plan`.
- `data/market/` (D115, D116): the universe sync, the daily-bar backfill, underlying snapshots
  judged against the plan, the option-chain collector (surfaces stored forward) and the curve
  collector, with per-target retry, step deadlines and run records; the service's collection job
  per venue after its close (`collectors.schedule`, `collectors.step_deadline_seconds`).
- `data/candidates.py` (D117): stock candidates per grid cell from iShares holdings files and IBKR
  scanner runs, matched across listings, point in time, with every cell covered or its gap
  declared; resolved and pinned on demand.
- Migration `009_universe.sql`: rejections, holdings files and lines, scanner rows, candidate
  resolutions, and the chain row's `multiplier`.
- `obliskiq collect <universe|candidates|backfill|snapshots|chains|curves|daily>`,
  `obliskiq universe validate|pin` and `obliskiq research data load-universe` (D118).

### Changed

- `UniverseDirectory` replaces `ConfiguredDirectory`; tax facts come from the universe's
  attributes; `EligibilityVerdict` loses its skeleton field; `config validate` builds the
  eligibility policy as it does the tax policy.
- `tenor.entry_dte_min` and `entry_dte_max` (lite's 90 and 200); `venues.<MIC>.settlement_sessions`
  may be unknown.

### Removed

- `config/defaults/eligibility.yaml` (the skeleton allowlist), `SkeletonEligibility` and
  `ConfiguredDirectory`.

## [0.12.1] - 2026-10-21

T1's second day on the deployment machine, recorded. No source change; one comment in
`config/defaults/ibkr.yaml` brought up to date.

### Changed

- `docs/knowledge/ibkr.md`: the second day's unattended login and read-only preflight passed under
  WSL2 Ubuntu 26.04.1 with Java 11, so T1's two-login criterion is met; Java 21 and Java 25 each
  passed the same preflight once; `--paper-order-test` placed no order (Xetra and the NYSE were
  outside their windows; on ASX the first live-orders read of a session lacked `snapshot: true`).
- `docs/ROADMAP.md`: the live verification queue settles the second-day login and Playwright 1.64
  rows, re-dates the Java row and adds the first-read snapshot row; a follow-up for the snapshot
  pre-read before the order test is rerun inside both windows.
- `ibkr.gateway.java_major_versions` stays `[11]`: 21 and 25 need a second day (DECISIONS D96).

## [0.12.0] - 2026-10-21

Session 7, capital, cash flows and tax: the bot knows how much it manages, plans for deposits and
dated withdrawals the moment they are announced, asks the owner before cutting a protected
position, and keeps tax lots on the live path. No IBKR account call from the session.

### Added

- `capital/`: managed and investable capital behind one reader (`CapitalReader`): a capped book
  kept as its own account that follows its returns and the owner's flows, the whole account as
  the NAV, investable capital net of unmanaged holdings and open reservations (DECISIONS D106);
  `capital.budgets` and `capital.satellite_ceiling` (`SleeveBudgets`); external holdings with
  `obliskiq holdings external add|list|remove`, stale after `positions.external_data_stale_days`.
- The cash-flow ledger (migration `008_capital.sql`): deposits, withdrawal reservations,
  withdrawals and adjustments; `obliskiq cash deposit|reserve|withdrawn|cancel|classify|list`,
  each echoing what it would do and recording nothing without `--confirm` (D107); deposits
  deployed in tranches (`capital.deployment.tranche_days`).
- The reservation planner, the cycle's `reserve` step: the cash line first, then sales by tax,
  trading and strategy cost, settled per venue before the due date (`settlement_sessions` with
  sources in `venues.yaml`), paced by expected return through `StrategyValue` (D108); the plan in
  the digest.
- Owner questions (`obliskiq questions list|answer`): proceed, postpone, reduce, after year-end
  and a later date, the default applied at the deadline, alerted when asked and when expired
  (D109).
- Tax on the live path (`tax/book.py`): the heartbeat applies each paper or live fill to the lot
  engine at its trade date's rate (`fx_rates`), persisting lots, open loss windows and the ledger
  with the fill; currency lots under `tax.currency_gains`; incomplete fills alerted;
  `obliskiq tax report --year` (CSV, not tax advice) (D110).
- The time-weighted return over the NAV rows with flows neutralised (`capital.twr`), in the
  digest (D111).
- Config: `capital.budgets`, `satellite_ceiling`, `deployment`, `reservations`, `planner`,
  `pacing`, `questions`, `twr`; `positions.external_data_stale_days`; each venue's
  `settlement_sessions` and its source; `eligibility.skeleton_tax_facts`; `tax.currency_gains` in
  `es.yaml`; the exit reason `withdrawal`.

### Changed

- Reconciliation explains cash by fills and the owner's recorded flows; a change neither
  explains is a pending cash event that freezes new buys until the owner classifies it (D107).
- A capped book's cap is where it starts, no longer its ceiling; an inactive sleeve's budget stays
  in the core, so the skeleton's core targets 95 % of the book (D106).
- The rebalancer spends nothing reserved or not yet released, sells nothing while a reservation is
  short, and never buys back a loss inside its two-month window (D108, D110).
- `config/jurisdictions/es.yaml`: the US treaty's 15 % withholding confirmed in the BOE's text;
  `costs.yaml`: Spain's 0.2 % transaction tax confirmed in Ley 5/2020's BOE text.

## [0.11.0] - 2026-10-20

Session 6, the walking skeleton: the system runs end to end, schedule → targets → intents →
execution → reconciliation → digest, with a deliberately trivial static book. No IBKR call from
the session; the live paper cycle is a command list for the owner (`docs/RUNBOOK.md`).

### Added

- `obliskiq serve` (`orchestration/`): one asyncio service with a heartbeat, four decision cycles
  a trading day anchored to venue sessions through the calendars (Asia, Europe, US, US-late) and a
  daily digest; run records in `runs` and `run_steps` (lite's sequence and run log); recovery from
  the run log under a single-process lock (dead runs closed as `interrupted`, intents looked up by
  cOID, recent missed cycles caught up); graceful SIGTERM; an injectable clock; the keepalive and
  the kill switch's sweep; IBKR's trading schedule as the calendars' cross-check; an automatic
  downgrade to shadow after repeated failed cycles (DECISIONS D102).
- `obliskiq run-cycle --mode shadow|paper [--dry-run]`, `status`, `intents list [--all]`,
  `holdings list|assign <conid> <owner> --reason`.
- `capital/`: `capital.mode: whole_account | cap` with `cap_base` (D104).
- `core.skeleton_targets` and `decision/rebalance_basic.py`: three of variant A's roles in UCITS
  funds (IWDA on the LSE in USD, EMIM and IBGM on Amsterdam), traded toward their targets with an
  inner band, whole units, a minimum trade never below the commission floor and the cash floor;
  each conid confirmed through IBKR's contract search at every start (D104).
- The NAV writer: lite's `store/nav.py` and `collect/nav.py`, the only code that writes
  `nav_history` (migration `007_service.sql`).
- `reporting/`: the Telegram notifier (log otherwise), alerts sent once while their condition
  holds with a durable state file, the run summary and the daily digest with venue badges (D105).
- Health: the heartbeat file and the optional `OBLISK_HEALTH_PING_URL`.
- `docs/RUNBOOK.md`: shadow, paper, stop, recover, the digest, and stopping the bot before a
  Claude session with live IBKR checks; Session 6's live paper cycle for the owner.
- Config: `runtime`, `capital`, `core`, `trading`, `reporting`, `paths.heartbeat_file`,
  `paths.alert_state`, `paths.service_lock`; the exit reason `rebalance`.

### Changed

- A shadow limit order fills at the touch once its limit reaches it, and is repriced and given up
  on the real clock; the cost model's friction prices a fill only without the touch (D103).
- A book under `capital.mode: cap` converts its shortfall alone (D104).
- IBKR's warning text is kept with each reply in the intent's history and a declined warning's
  alert (D101's open question).
- A Gateway repair deferred by the re-login interval leaves the session lost until its deadline:
  reads fail at once without repeating the alert, and the keepalive logs in again after it (D105).
- Every command that opens a brokerage session takes the service lock (D102).

## [0.10.1] - 2026-10-20

The execution test's first live findings (owner run on the paper account, Gateway transport).

### Fixed

- The pre-trade gate and `--execution-test` previewed a conversion with a whatif carrying
  `isCcyConv`/`fxQty`, which IBKR answers with HTTP 503: every conversion was refused
  (`whatif_refused`). The preview is now the equivalent plain limit order on the pair, in units
  of its base currency (`execution/fx.py: preview_terms`); the conversion itself is placed as
  before (DECISIONS D101).

### Changed

- `docs/knowledge/ibkr-orders.md`, `docs/ROADMAP.md`: the live findings (whatif of a conversion,
  `o10164` on a conversion, an `Inactive` order that could not be cancelled) and their follow-ups.

## [0.10.0] - 2026-10-20

Session 5, execution mechanics: an intent becomes a funded, patiently priced, protected and
reconciled position, resumable after a crash. No IBKR call from the session: its live steps are
`obliskiq preflight --execution-test` for the owner to run on the machine.

### Added

- `execution/currency.py`, `execution/fx.py`: the currency manager. Buys in a foreign currency
  are funded by one limit-capped conversion per currency and batch (`isCcyConv`, `fxQty`), with a
  buffer, a minimum size and repatriation of the excess (DECISIONS D98).
- `execution/pricing.py`: an IBKR algo with a limit cap where enabled and offered, else a patient
  limit inside the mid repriced toward the touch; the cost model is given the listing venue.
- `execution/protective.py`: protective stop-limits resting GTC, placed after fills, resized,
  verified each heartbeat, cut to the position, raised by roll-ups and repriced through a gap;
  the limit offset from volatility and gaps (D99).
- `execution/executor.py`: the cycle (sync, settle exits, expire, follow fills, reprice or give
  up inside the window, retry at the next window, stage, fund, place, protect, repatriate,
  reconcile) and `resume` by cOID after a restart; shadow intents checked and simulated (D100).
- `execution/reconcile.py` and `obliskiq reconcile run|accept --reason`: orders, trades,
  positions and cash per currency against the store and the last green settled run; drift and
  partial data freeze new risk.
- `obliskiq preflight --execution-test [--finish]` (`execution/live_test.py`): a conversion, a buy
  at the touch with its stop, IBKR's reporting lag, and after a restart the sale.
- Gate reasons `conversion_pair`, `reconciliation_frozen`, `currency_cap`, `exposure_unreadable`;
  alert kinds `stop_missing`, `stop_gapped`, `conversion_failed`, `reconciliation_drift`,
  `resume_unresolved`.
- Migration `006_execution.sql`: the intent's protective spec and the append-only
  `reconciliations` table. Config: `execution.currency`, `pricing`, `protective`, `reconcile`,
  `positions.max_single_foreign_currency_pct` (lite), `ibkr.preflight.execution_test`;
  `costs.yaml`'s `spot_fx` row.
- `docs/DECISIONS.md` D97–D100; `docs/knowledge/`: conversions, attached orders and stops at IBKR,
  the European SmartRouting rows and the spot-FX commission, T1's first day.

### Changed

- The gate clears a conversion on its own path (cash it converts from, the
  single-foreign-currency cap) instead of refusing it (`conversion_unavailable` is gone), checks
  a reducing stop-limit against its intent's protective spec (replacing
  `execution.pretrade.protective.max_limit_offset_fraction`) and holds a triggered stop's
  reprice to the collar or the owner's emergency limit (off).
- Every order routes SMART, and the European commission rows price IB SmartRouting (0.05 %,
  lower minimums) instead of direct routing (D97).
- The skeleton allowlist's FCX is conid 7089, as IBKR's contract search resolved it in T1.
- `docs/MASTER_PLAN.md` §5.12: attached orders are probed before they are adopted (D99).

## [0.9.4] - 2026-10-19

D96 amended after its proposer's review. Documents only; no IBKR call.

### Changed

- `docs/DECISIONS.md` D96: green Dependabot patch and minor updates are merged at a session's
  start; a major one needs its changelog read and the paths CI fakes checked; Playwright, the
  Gateway archive and Java also need a read-only preflight on the machine. XSHG, XBOM and XSES
  carry no instrument, so reading closed past 2026 is accepted and Session 8 covers any venue it
  admits. T1's failure path is fixed before the first login.
- `docs/SESSION_PROMPTS.md` §A.5: the Java side test reads a copy of `config/` through
  `OBLISK_CONFIG_DIR` (`config/owner.yaml` is tracked); after a locked username or a refused
  password no side run happens until T1 has passed on Java 11; "If a step fails" lists the next
  step for each failure, a manual Gateway login first when the password is accepted without a
  session.
- `AGENTS.md`: the merge rule's major-version and runtime cases point to D96.
- `docs/ROADMAP.md`: the calendars row and follow-up moved to Session 8; a live-queue row for the
  manual login.

## [0.9.3] - 2026-10-19

Dependency currency, at the owner's request: the newest stable release by default, and every pin
a registered exception with a reason, a review date and an exit (DECISIONS D96). No IBKR call.

### Changed

- Dependencies: Playwright follows its newest release (`>=1.64,<2`; 1.64.0 locked); Dependabot's
  minor and patch updates (numpy 2.5.4, pydantic 2.14.1, hypothesis, pre-commit, ruff 0.17) and
  `astral-sh/setup-uv` 10.3.0 are merged.
- `ibkr.gateway.java_major_versions` stays `[11]`, as an exception: its comment and
  `gateway_java.py`'s docstring and refusal no longer claim that Java 11 logs in where Java 21
  does not. Session 3's readings do not separate the two.
- `docs/SESSION_PROMPTS.md` §A.5 (T1): Ubuntu 26.04 LTS on x86_64, the JDKs 11, 21 and 25,
  `playwright install --with-deps chromium`, and a Java 21 and 25 side test on both days.
- `AGENTS.md`: a session starts by merging the green Dependabot pull requests.

### Added

- `docs/DECISIONS.md` D96: the rule, the register of pins, the Java evidence re-read, the
  deployment OS and Python 3.15.
- `docs/knowledge/runtimes.md`: Python, Java, Ubuntu, Playwright and uv releases and support
  windows, with sources; `docs/knowledge/ibkr.md`: the Gateway archive's Java facts.
- `docs/ROADMAP.md`: dated follow-ups (Python 3.15, uv, cryptography 50, the calendars, the Java
  list) and two live-queue rows for T1.

## [0.9.2] - 2026-10-18

Session 4e, follow-up: the scope of the total-risk verdict, after an outside review. No IBKR call
and no new run.

### Changed

- `docs/DECISIONS.md` D95 states what the test does not show:
  - adaptation in general: only total-risk scaling of fixed bases was tested, and D89 stands;
  - that estimation cannot add growth: B-fast rules out half a point a year, not every effect;
  - a breach probability free of its resampling model: 3.7–22.0 % for the candidates across the
    registered block lengths, and A's 0.0 % is no path in 5,000, not zero risk;
  - the whole managed book.
- `docs/MASTER_PLAN.md`: a blend with a multi-year window was not tested; the adaptation row
  says what 4e found and that the other mechanisms are untested.
- `docs/ROADMAP.md`: two owner follow-ups, the next adaptation test and a check of the whole
  managed book against the owner's point.

## [0.9.1] - 2026-10-18

Session 4e, last part: the total-risk verdict. The locked pre-registration `core-risk-scaling`
ran once after an exploration on its development window (DECISIONS D95). No IBKR call.

### Added

- `research/reports/core-risk-scaling.md`: three total-risk specifications against static A,
  2004–2026 after costs and Spanish tax, on daily closes. E-fast +1.56 % a year
  [−2.07 %, 4.58 %], E-blend +1.34 % [−2.54 %, 4.82 %] and B-fast +1.33 % [−1.79 %, 4.13 %]:
  each inconclusive (sign uncertain, low power) and outside the owner's point (30 % reached on
  16–22 % of 20-year paths). Against their declared twins, E-fast and E-blend are inconclusive
  and B-fast is insufficient (−0.51 %, [−1.23 %, 0.21 %]). The owner's point still resolves to A.
- `research/reports/core-risk-scaling-exploration-20261018T141123Z.md`: the exploration on
  2001–2004, labelled never evidence.
- `research/preregistrations/core-risk-scaling.lock`.
- `research/pattern_registry.yaml`: E-fast and E-blend `tested`, B-fast `retired`.
- `docs/DECISIONS.md` D95.

### Changed

- `docs/SESSION_PROMPTS.md` and `docs/MASTER_PLAN.md`: the core engine (Session 13) does not
  scale total risk; 4e found no specification sufficient.

### Fixed

- A development run's report says that robustness and the long history are not run there, and
  the breach table names a path shorter than the owner's horizon. The forecast check notes that
  a moving-block interval can sit beside the mean on a short sample.

## [0.9.0] - 2026-10-18

Session 4e, Step 2: the harness for scaling total risk, merged before the pre-registration.
No IBKR call.

### Added

- `quant/covariance.py`: an EWMA, a window and their blend, Ledoit–Wolf shrinkage toward a
  declared target for weighted observations, and a prior in equivalent observations.
- `research/daily.py`: a study's daily history on its calendar, paths of whole months with their
  days, daily marks and drawdown statistics.
- The `total_risk` strategy, its declared twin, `study.twins` and secondary `comparisons`.
- Pre-registration fields: `marks`, `owner_point`, `breach_horizons_years`,
  `bootstrap.sensitivity`, `forecast_check`, `long_history` and `development`.
- `research/forecast.py`: the forecast check, never an outcome.
- `research/long_history.py`: the long-history check.
- Reports: comparisons, the owner's point, block lengths and their sensitivity, the forecast and
  long-history checks.
- `docs/DECISIONS.md` D94.

### Changed

- A candidate outside the owner's point cannot be sufficient (label `outside the owner's point`).
- D92 rule 3 is refused at validation for a total-risk study.
- `core.tilt` and `core.tax_aware` are needed only by the strategies that use them.
- The simulator's weight quantum is 1e-24.
- `obliskiq research power` prints each comparison.

## [0.8.6] - 2026-10-18

Session 4e, Step 1: the data checks, before the harness. No IBKR call.

### Added

- Research datasets `kf_developed_daily` (Ken French's developed markets and the US bill, daily
  from July 1990) and `aqr_century_market` (AQR's equity-index and fixed-income market returns,
  monthly from July 1926).
- `research/explore/risk_scaling_data/`: the checks of every series Session 4e reads, and their
  output of 2026-10-18.
- `docs/DECISIONS.md` D93: the sources, the daily grid, the span and the long histories, chosen
  on the checks alone.
- `docs/knowledge/research-sources.md`: the formats of the two new files and the daily continuity
  of the core's proxies.

### Changed

- The Ken French loader reads daily tables (eight-digit stamps); the AQR loader reads text dates
  as month/day/year (`date_format`) and skips empty cells; a stamp that names no date is refused.

## [0.8.5] - 2026-10-18

Session 4e decided on the objective, at the owner's request. Documents only; no code or
configuration changed. No IBKR call.

### Added

- `docs/DECISIONS.md` D92: an adaptation is sufficient on after-tax growth against static A at the
  owner's point, a forecast's accuracy being a check; total-risk scaling is tested first, without
  the trend tilt and beside its declared twin; a pre-registration whose candidates read a lookback
  uses blocks of at least twice it with a sensitivity over block lengths; the breach is also
  measured on the longest history the candidates allow.

### Changed

- `docs/SESSION_PROMPTS.md`: Session 4e becomes total-risk scaling (study `core-risk-scaling`);
  Session 13 reads its report and uses `quant/covariance.py` to scale total risk.
- `docs/MASTER_PLAN.md` §5.4 (adaptation, covariance), §5.9 (block length), §10 (Session 4e) and
  §11 (row 18); D89 points to D92.
- `docs/ROADMAP.md`: Session 4e's row, the owner's follow-ups, the log entry.
- `research/reports/global-data-audit.md`: what Session 4e gathers first.

## [0.8.4] - 2026-10-18

The owner's point on Session 4c's frontier. Documents only; no code or configuration changed.
No IBKR call.

### Added

- `docs/DECISIONS.md` D91: the 30 % tolerance reached on at most 5 % of 20-year paths, which
  resolves to A, the static risk balance; Session 13's precondition is met.

### Changed

- `docs/MASTER_PLAN.md` §11, `docs/SESSION_PROMPTS.md` (Sessions 4e and 13), `docs/ROADMAP.md`
  and `research/reports/drawdown-tolerance-implications.md` record the point; D88 says that D91
  sets what it left open.

## [0.8.3] - 2026-10-17

The owner's drawdown tolerance and adaptation requirement, D80's data limitation narrowed, a desk
audit of global data, and a new research session for adaptive risk estimation. Documents and one
exploration script; no code or configuration changed. No IBKR call.

### Added

- `docs/DECISIONS.md` D88 (a 30 % drawdown tolerance on the value the bot manages, over a very
  long horizon, measured from a peak taken once a day at the last cycle's NAV, neither a
  guaranteed maximum loss nor an order to sell, with its probability and how that probability is
  stated open; optional exposure caps by asset class;
  the option budget and penalty unchanged), D89 (adaptation as a requirement, earned by test one
  mechanism at a time) and D90 (D80's limitation holds for 4c's proxies only).
- `research/reports/global-data-audit.md`: where the research leans on US data, the criteria for
  a region to add information, the blocks and variables a global adaptive core needs, with
  sources, spans, costs and gaps.
- `research/reports/drawdown-tolerance-implications.md` and
  `research/explore/drawdown_horizon/horizon.py`: what the open probability and horizon imply.
- `docs/SESSION_PROMPTS.md`: Session 4e, adaptive risk estimation.
- `docs/knowledge/research-sources.md`: the sources the audit probed.

### Changed

- `docs/MASTER_PLAN.md`: adaptation in §1 and §5.4, the covariance line, optional caps in §2,
  breaker thresholds apart from the tolerance in §5.11, Session 4e in §10, §11's owner decisions
  and open items.
- `docs/SESSION_PROMPTS.md`: Sessions 13, 17 and 21 after D88–D90.
- `docs/ROADMAP.md`: Session 4e, the owner's follow-up, the log entry.

## [0.8.2] - 2026-10-17

A documentation review at the owner's request, after Session 4d: the documents that steer later
sessions now agree with each other and with the code. Documents only; no code or configuration
changed. No IBKR call.

### Changed

- `AGENTS.md` and `README.md` describe the core as the variant the owner picks from Session 4c's
  frontier, and the transports as the Gateway for paper and OAuth for live (DECISIONS D42, D60);
  the README's status lists what is built.
- `docs/SESSION_PROMPTS.md`: no subagents in §B and §C (the owner removed `.claude/agents/`);
  the opening count of sessions; Session 6's skeleton roles; Sessions 10 and 15 after Session
  4d's verdict; the feature-session template's path to weight follows D62, D65 and D66.
- `docs/MASTER_PLAN.md`: the two references can be the owner's pick from the frontier (§5.4);
  no selection hypothesis is sufficient yet (§5.5); Session 3 built both transports (§10).
- `docs/DECISIONS.md`: D5, D9 and D12 name the entries that superseded them, D22 is marked
  withdrawn, and D61 cites the right entry for the pricing of both legs.
- `docs/ROADMAP.md`: T1's status; the review's log entry.
- `docs/knowledge/README.md` lists every research source.

## [0.8.1] - 2026-10-17

Session 4d, last part — the first selection verdict. The locked pre-registration
`selection-country-momentum` ran once on its confirmation sample, after an exploration on its
development sample (DECISIONS D87). No IBKR call.

### Added

- `research/reports/selection-country-momentum.md`: H1, the top third of MSCI ACWI countries by
  12-1 momentum held through UCITS, against every member equally, 2008–2026 after costs and
  Spanish tax: −1.04 % a year, interval [−3.76 %, 1.39 %], insufficient at theta 2 %. H5, the
  same group with a trailing volatility stop: −5.46 % a year, [−7.92 %, −3.92 %], insufficient
  and negative. The report gives survivorship by year, every portfolio before and after tax,
  the excess year by year, robustness, the placebo and selection across trials.
- `research/reports/selection-country-momentum-exploration-20261017T174052Z.md`: the exploratory
  run on 2001–2007, labelled never evidence.
- `research/preregistrations/selection-country-momentum.lock`.
- `research/pattern_registry.yaml`: H1 and H5 `retired` with their results, H2 and H4 `idea`
  with the data they need; a test keeps its entries well formed.

### Changed

- `docs/SESSION_PROMPTS.md`: Session 8 no longer builds a universe for Session 4d's hypothesis
  first.

## [0.8.0] - 2026-10-17

Session 4d, second part — the harness for the chosen selection hypothesis. A selection signal is
tested as a cross-section, and the simulator carries a protective stop for H5. The
pre-registration and its run follow in their own pull requests. No IBKR call.

### Added

- The cross-section study kind (`kind: cross_section`, DECISIONS D85): members of a universe over
  stated spans, a member the vendor does not serve named without a series and counted as lost to
  survivorship on every date; the universe and the momentum top group (enter within the top
  fraction, kept within a wider one, a lagged signal as the placebo), trading only what changes
  and reset to equal weights once a year; each portfolio simulated with costs and tax and
  liquidated; each test the Fama–MacBeth series of the candidate's monthly excess log return,
  its mean with a block-bootstrap interval and Newey–West beside it, the sign in each subperiod,
  the break-even cost multiplier and the placebo; exploration on the development sample and the
  confirmation run on the later one. `research/cross_section.py`, `research/cross_section_report.py`,
  `research/preregistrations/TEMPLATE-cross-section.md`.
- A trailing volatility stop in the simulator (`Simulator.run(..., stop=StopRule)`, D86): watched
  on daily closes between rebalance dates, filled at the first close at or below it, so a gap is
  borne in full.
- Datasets for the MSCI standard country indices, net total return in EUR, of the 51 countries
  in MSCI ACWI since 2001 that MSCI serves.

### Changed

- `obliskiq research power`, `run` and `data coverage` read either kind of pre-registration.

## [0.7.3] - 2026-10-17

Session 4d, first part — the selection data audit. Before any pre-registration, the data each
batch-1 selection hypothesis would stand on are measured, and the hypothesis is chosen by them
(DECISIONS D84). No IBKR call.

### Added

- `research/reports/selection-data-audit.md`: point-in-time sources, spans, the share of each
  universe lost to survivorship by year, independent observations and the effect detectable at
  power 0.8 for H1, H2 and H4. Free prices miss most insider-purchase events and most stocks of
  the early years, so H2 and H4 are not evaluable with free data; MSCI's country indices lose at
  most 4.1 % of the countries in MSCI ACWI on a date, so H1 (country momentum through UCITS) is
  chosen, with H5 beside it. The report states what would make H2 and H4 evaluable and its cost.
- `research/explore/selection_audit/`: the scripts that measured it (exploration, never evidence).

### Changed

- `docs/knowledge/research-sources.md` records the SEC insider data sets, the SEC ticker list and
  XBRL frames, Yahoo's behaviour with delisted and reused symbols and its throttling, MSCI's
  country indices and index search, and Tiingo's public ticker list.

## [0.7.2] - 2026-10-17

Session 4c, last part — the core verdict. The locked pre-registration `core-allocation` ran
once more after the fix in 0.7.1 (DECISIONS D83), on the same inputs. No IBKR call.

### Added

- `research/reports/core-allocation.md`: the nine candidates against buying and holding a global
  equity fund after Spanish tax, 2005–2026. Every candidate is inconclusive (sign uncertain, low
  power), as the pre-registered power predicted. The report also gives every portfolio before
  and after tax and year by year, the frontier of median after-tax growth against drawdown
  breach for the owner's choice, robustness, selection across trials and the descriptive
  structure check.

### Changed

- `research/reports/README.md` states how reports are named and lists the reports.

## [0.7.1] - 2026-10-17

Session 4c, second part: the fix between the confirmation run that was not evaluable and its
repeat (DECISIONS D83), and the pre-registration's lock. No IBKR call.

### Added

- `research/preregistrations/core-allocation.lock`: the pre-registration's SHA-256 and the
  commit that merged it, written with `obliskiq research lock`; a test checks every locked
  pre-registration against its lock and the constants hash its prose states.
- Reports count the sales not made because their costs would exceed what they raise, on the
  historical path and on the bootstrap paths, for each portfolio.

### Fixed

- A sale whose costs would exceed what it raises (a minimum commission on a few units) is not
  made: the units stay held and count as nothing at the horizon. The simulator used to stop the
  run, so one resampled path made a whole confirmation run not evaluable (D83).
- A report whose pre-registered frontier the bootstrap never reached says so, instead of saying
  that none was pre-registered.

## [0.7.0] - 2026-10-17

Session 4c, first part — the harness for the core verdict. A pre-registration now tests several
candidates against one reference (one test each, Bonferroni across them), the core's variants
are strategies of the harness, and the report states a frontier of after-tax growth against
drawdown. The pre-registration and its one run follow in their own pull requests. No IBKR call.

### Added

- Research vendors MSCI (end-of-day index levels), the ECB Data Portal and the Bundesbank, and
  two derived series computed from stored ones: an overnight-rate accrual (EONIA, then the euro
  short-term rate) and a constant-maturity zero-coupon bond (DECISIONS D78). Migration 005 widens
  the vendor list. Datasets for MSCI World and Emerging Markets in EUR, EONIA and the euro STR,
  German Federal zero-coupon yields at 4, 5, 16 and 17 years, the euro cash index, 5- and 17-year
  zeros, TIP, IEF, GLD, CRSOX and the Ken French market and bill as public at the month's close.
- `quant/risk_budget.py`: long-only risk budgeting by cyclical coordinate descent on the convex
  problem (the legacy `_risk_parity` fixed), tested against closed forms and an independent
  Newton solve. `quant/trend.py`: momentum over cash and a moving average with hysteresis and a
  scale floor (D80).
- `research/strategies.py`: `banded_weights`, `risk_balance` and `equity_overlay` as one core
  strategy — static weights by role, wide bands, the trend tilt with freed weight to cash,
  tax-aware execution (a costly trend reduction held, losses taken, swap partners on a purchase
  that would defer a loss) (D80).
- `research/structure.py`: a pre-registered pre-tax check of the tilt on the longest history,
  descriptive (D79).
- The study and report: several candidates, the runs before tax, the frontier with its
  resolution to the simplest portfolio the bootstrap cannot tell apart from the best, the
  aspiration as a distance, static weights, a year-by-year table and taxes by year, power before
  data per candidate (D79). `research.workers` shares the bootstrap's paths among processes
  without changing the result (D81).
- A pre-registration's fields `candidates`, `roles`, `core`, `frontier`, `aspiration`,
  `structure`, `power.by_candidate`, each instrument's `expense_ratio` and each strategy's
  `simplicity`; `trial_budget` may be 0.

### Changed

- The simulator gives a strategy a `Book` (values, the investable value after tax owed and the
  lot engine's answers), indexes each series once and keeps prices, month-end closes and trend
  states per panel (D81).
- `obliskiq research power` prints each candidate's standard error, power and detectable effect;
  `research run` records one trial per candidate and prints each candidate's outcome.
- The lot engine's trial copy is built field by field; `LotEngine.basis` and
  `LotEngine.purchase_defers_loss` answer without a trial.
- MASTER_PLAN §5.4: the registered variants hold static weights from a declared covariance;
  Session 13's prompt follows (D80, D82).

### Fixed

- A part sale of a lot whose units all carry a deferred loss could leave a rounding excess of
  replacement units that the lot's own invariant refused; they are capped at the units left
  (D81).
- Target weights are rounded down to a quantum at which they add up exactly, so a Decimal
  residue can no longer sum them above 1 (which the simulator refuses as leverage), and a unit
  count within a residue of a whole number is that number, so a position kept at its weight is
  not sold by one unit.
- A trend reduction's tax is priced on its sales together (`LotEngine.trial_tax`), so a loss on
  one vehicle offsets a gain on the other as the year would.
- The structure check annualises a subperiod over the months it holds; the report prints a grid
  value with the digits it was written with (2.5 %, not 2 %).

## [0.6.0] - 2026-10-17

Session 4b — Research harness. One harness whose output can move capital, under every rule of
`src/`: point-in-time research history, a monthly walk-forward simulator that prices costs and
Spanish tax with the code the live path will use, the statistics and decision rule of DECISIONS
D62–D63, the trial registry and the pre-registration lock, and reports that say sufficient,
insufficient, inconclusive or not evaluable with what they cannot conclude. No IBKR call was
made and no real-data study was run (Sessions 4c and 4d).

### Added

- `tax/` and `jurisdiction/`: the `TaxPolicy` protocol beside `EligibilityPolicy`; `es_irpf`
  (FIFO, conservative homogeneity, the two-month rule with deferral and release, offsets and a
  four-year carry-forward, the 2025–2026 savings scale with its tax years, payment by 30 June of
  the next year, withholding and the foreign-tax credit, switches and swap partners) and the
  `generic` template, selected by `config/jurisdictions/es.yaml`, which carries every value with
  its source; the lot engine with `tax_cost`, `wash_sale_conflict` and `harvestable_losses`;
  the tax ledger; the `TaxLot` domain and `tax_lots` table. `docs/knowledge/tax-es.md` cites the
  article and an official source per rule (not tax advice). A test keeps every tax constant out
  of code.
- `research/data.py`: the research store (`paths.research_database`, migration 004:
  `research_series`, `research_history` with vintages, `research_trials`) and loaders for
  yfinance end-of-day prices, the Ken French and AQR libraries, FRED and ALFRED and the ECB
  reference rates, each series with its vendor, download stamp, content hash, availability kind
  and bias notes; conversion to the base currency; coverage and survivorship reports. Loaders
  are tested on recorded fixtures (`tests/fixtures/research/`).
- `research/simulate.py`: delta execution, the cost model on every leg on the listing venue,
  the lot engine, tax paid at its payment date and at the terminal liquidation, fail-closed on
  a missing price, rate or cost.
- `research/stats.py`, `research/decide.py`: log growth of liquidation value, drawdowns and
  breach probabilities, a seeded block bootstrap, Newey–West, Fama–MacBeth, power and the
  detectable effect, n_eff from a panel, the deflated Sharpe, Bonferroni intervals, the
  break-even cost multiplier; the D62 rule, its labels and power beside it.
- `research/registry.py`, `research/prereg.py`, `research/study.py`, `research/report.py`: the
  trial registry with the trial budget, the lock verified against git, a portfolio comparison
  with a paired bootstrap and robustness, and the Markdown report.
- `obliskiq research data load|coverage`, `research power`, `research run [--explore]` and
  `research lock`.
- `research/preregistrations/TEMPLATE.md` with every field of D63, `research/explore/README.md`
  and `research/reports/`.
- IBKR's fixed commissions for shares, ETFs and ETCs on Xetra, the LSE, Euronext Amsterdam and
  Paris, Borsa Italiana and SIX (`fraction_of_value` schedules); a UCITS order is priced and
  filled in shadow.
- Dependency: `yfinance>=1.7,<2` (DECISIONS D72).

### Changed

- `config validate` builds the tax policy the profile selects, so missing tax data fails at
  load.
- Import contracts: the live decision path never imports research or the research store;
  research never imports execution or the broker.

## [0.5.1] - 2026-10-16

Design review (owner request): evidence before machinery. A red-team of the plan against the
code and the legacy evidence, challenged twice by two other reviewers, recorded as DECISIONS
D60–D71. Process and documents only: no runtime code changes; `pyproject.toml` and `uv.lock`
carry only the project's own version, 0.5.0 → 0.5.1, which the release workflow publishes.

### Changed

- MASTER_PLAN: the objective is the after-tax log growth of liquidation value within the
  owner's drawdown limit, tax simulated as it arises, with an equity reference and a 60/40
  scored under the same rule; research reports a frontier and the owner's tolerance picks the
  variant (§1, D60); every capability runs under a computed activation condition, never a NAV
  threshold (§2, D66); the core's variants, including an equity-dominant one, are compared
  after tax on that frontier (§5.4); the research pipeline has a protocol, registered
  combinations and a decision rule with four mutually exclusive outcomes (§5.9, D62–D64);
  LLM-derived evidence is forward only, with a minimal extractor from Session 10 (§5.10, D70);
  sizing uses a gap-adjusted loss and protective exits handle gaps without market orders
  (§5.11, §5.12, D67); currency gains enter the tax ledger (§5.16, D69); capital follows
  research evidence and live results are monitored through a twin (§5.19, D65); the
  transport's fallback is open again (§7, D68); the session sequence (§10).
- SESSION_PROMPTS: T1, the owner's first run on the deployment machine (§A.5); new Sessions 4b
  (research harness, with the tax engine and European commissions), 4c (core verdict), 4d
  (first selection hypothesis) and 19a (capacity and scale, built before 1.0.0); Session 14
  absorbed into 4c; Sessions 5–13 and 15–21 adjusted (D61–D71).
- ROADMAP: the new sequence, the design-review log, live checks for attached orders, the
  reporting lag and stop-limits through a gap, and T1 as the first live run.
- AGENTS.md: the research harness's rules, and software tests are not evidence of returns.

## [0.5.0] - 2026-10-16

Session 4a — Pre-trade rails. The pre-trade gate replaces Session 4's refuse-everything gate:
no order reaches the broker unless every check passes, and every refusal carries a reason code.
No IBKR call was made (the paper Gateway login does not complete from a cloud container); the
paper order test is built and tested against the fake broker and queued VERIFY-LIVE.

### Added

- `execution/pretrade.py`: the gate, still the only issuer of a clearance. It works from the
  stored intent and checks, in three stages that each report every failure: the intent and the
  write asked for; the paper guard, the mode, the kill switch, the instrument, prohibited
  products, buy-side eligibility (the mandatory close of an option on an ineligible ETP),
  approval and the calendars' act-now view (an option also inside the windows its venues share,
  date-critical inside its mandatory-close window); the broker reads, the quote policy and the
  collar (a protective stop against its spec); and, in one store transaction with the
  clearance, the holdings registry, no short (I2), the cash in the order's currency against
  every open commitment and the floor, no borrowing by the whatif's own cost, and the caps. 42
  reason codes (`Reason`), each tested with its positive control. A clearance carries the
  order's notional and expires with the earliest quote it rests on.
- Class by effect (I3): an order that reduces risk waives exactly the kill switch, the caps,
  the order count, buy-side eligibility, the cash check and approval. An option close refused
  for want of a real-time quote alerts the owner.
- `execution/exposure.py`: the position (the lower of the broker's read and the store's after
  every reported fill) and every sell that could still reach the broker, in any process.
- `execution/exits.py`: the exit coordinator (I5). An exit's other checks pass before its
  protective stop is cut; the stop is restored (modified back, or placed again) when the exit is
  refused, cancelled or expires; a failed restore alerts and is retried.
- `execution/flatten.py` and `obliskiq flatten --confirm`: closing orders for every managed
  position, at the bid, through the coordinator; they pass with the kill switch on.
- `execution/approvals.py` and `obliskiq approvals list|approve|reject`: the approval queue, off
  by default, per sleeve (`execution.approval.sleeves`).
- `execution/paper_test.py` and `obliskiq preflight --paper-order-test`: per configured
  instrument, the contract confirmed by search, rules, algos, a quote, a whatif, then one buy
  that cannot fill, its status, its replies and the cOID in the live orders, and a cancel.
- `execution/account.py` (the gate's broker reads), `execution/instruments.py` (the instrument
  directory and the prohibited categories), `execution/runtime.py` (the order path a command
  opens).
- `jurisdiction/eligibility.py`: the `EligibilityPolicy` protocol and the skeleton policy, which
  `config/jurisdictions/es.yaml` selects until Session 8.
- Migration `003_pretrade.sql`: `approvals` (append-only) and `stop_resizes`.
- `config/defaults/instruments.yaml` (lite's `instruments` keys and `tenor.mandatory_close_trading_days`),
  `config/defaults/eligibility.yaml` (the skeleton allowlist), and `execution.pretrade`,
  `execution.approval`, `execution.flatten` and `ibkr.preflight.paper_order`.
- The fake broker serves what the gate reads (session, accounts, positions, ledger, snapshots,
  rules, algos, contract search); the order rig carries the gate over test instruments.

### Changed

- Policy factories take the configuration as well as the profile (`PolicyRegistry.resolve`).
- The ledger's cash balances carry IBKR's rate to the base currency; a whatif names the currency
  of its amounts.
- An import contract keeps `jurisdiction` away from the broker, the network, the store and
  execution.

## [0.4.0] - 2026-10-15

Session 4 — Order path, kill switch and modes. Everything at and below the broker-write
boundary, locked behind a pre-trade clearance whose gate still refuses every intent (Session 4a
builds its checks), so no order can reach the broker yet. No IBKR call was made: every order
shape is VERIFY-LIVE.

### Added

- Order domain (`domain/orders.py`): intents with uuid7 ids, order terms whose every price
  policy carries a limit (a plain market order cannot be expressed), the pre-trade clearance
  bound to an intent, an action and the terms' digest, broker orders, fills, positions, cash
  balances, holding assignments, mode changes and kill-switch records.
- Migration `002_orders.sql` and `store/orders.py`: intents, an append-only event history,
  clearances spent once, broker orders, fills, account reads with position and cash snapshots,
  the mode audit, the kill-switch flag and the holdings registry; `store/worker.py` runs the
  store on one thread for async callers.
- IBKR order client (`ibkr/orders.py`, `ibkr/order_decode.py`): whatif, an idempotent placement
  (the cOID looked up in a complete live-orders snapshot and the trades before anything is
  sent), the warning loop under a reply policy, modify, cancel, status, live orders, trades,
  conversion fields, the cOID short form, and the reset of suppressed warnings.
- `execution/`: the intent state machine with property tests, lite's order discipline, the
  quote policy per asset class and the collar, the reply policy (`o354` only under the quote
  policy and inside the collar; unknown warnings declined, cancelled and alerted), modes with
  audited upgrades and automatic downgrades, the kill switch (file and database flags, a sweep
  that cancels what adds risk and keeps the sells that reduce it), the fail-closed pre-trade
  gate, the clearance ledger, the write boundary (mode, paper guard, kill switch, clearance) and
  shadow fills priced with the cost model.
- `obliskiq kill on|off|status` (`kill on` works even when the configuration does not load) and
  `obliskiq mode show|set`.
- `config/defaults/execution.yaml`: lite's `discipline` keys the order path reads, and
  `execution` (modes, orders, reply policy, quote policy, collar, kill switch).
- The stateful fake broker and order rig in `tests/support/`, guard tests (only the gate
  constructs or records a clearance; only the order client spells the write endpoints and only
  the write boundary places or modifies; only limit-capped order types are reachable; the
  order path's state reads are the listed ones) and `docs/knowledge/ibkr-orders.md`.
- Schema triggers: a clearance is spent once and never changed or deleted; an intent's identity
  never changes.
- Adversarial tests (`tests/unit/test_breaker_*.py`, a property file) against the clearance
  lock, class by effect, the kill switch, the reply policy, modes and the state machine.

### Changed

- `BrokerSession.request(..., retry=False)` sends a write at most once.
- The transport is readied (an OAuth token renewed) before a request takes its pacing slot, and
  a re-arm stops at the first request the transport cannot sign (DECISIONS D53).
- `/iserver/account/orders`, `/trades` and `/pnl/partitioned` each have a rate group at one
  request per 6 s.
- `run_read_only` takes a login driver; it is tested end to end through the transport it builds.
- The magic-number guard requires every numeric constant in `execution` and `decision` to be a
  listed protocol fact (DECISIONS D50).

## [0.3.2] - 2026-10-12

Sessions read what their work needs, when it needs it (DECISIONS D43); Session 4 is split into
Sessions 4 and 4a (D44). Process and documents only; no runtime code changes.

### Added

- `make prompt S=<id>` prints the common header and one session's prompt. Tests cover the
  extraction (4 versus 4a, 1 versus 10, unknown and missing ids) and check that every line
  range a prompt pins in `legacy/` covers whole sections.

### Changed

- AGENTS.md: "Read first" reads by section; a new "Context budget" (legacy per deliverable,
  frozen ranges for prose and YAML, code by symbol, money-path mechanics read at the source,
  no polling, read once); the paper Gateway login is not attempted from a cloud container; the
  reviewer reads its own diff; the environment's GitHub tools stand in for `gh`.
- `.claude/agents/`: `explorer` cites `path:start-end` ranges and never stands in for
  money-path source; `port-checker` and `reviewer` read `MANIFEST`, `DECISIONS` and
  `MASTER_PLAN` by section.
- SESSION_PROMPTS: Session 4 becomes Session 4 (order path, kill switch and modes, behind a
  fail-closed pre-trade clearance) and Session 4a (pre-trade rails, approval queue, `flatten`,
  paper order test). The pre-trade clearance is specified as five invariants with their tests
  (the gate; no short against every sell that could still reach the broker; class by effect
  with a fixed list of waivers; a kill switch that works when everything else fails; no exit
  leaving a position unprotected); later prompts pin frozen legacy ranges; §B asks for auto
  mode and a fresh session for follow-ups. MASTER_PLAN §10 and the ROADMAP follow the split.

## [0.3.1] - 2026-10-12

Paper runs use the Gateway; OAuth is the live account's (DECISIONS D42).

### Changed

- The `oauth` transport refuses any profile but `live`, as the Gateway refuses `live`; the
  refusal comes before any credential is read, so a paper run never looks for an OAuth key
  file. `obliskiq preflight --read-only` prints `refused: …` (exit 1) for such a combination.
- `Environment` no longer checks that the OAuth key paths exist when it loads; the live OAuth
  transport looks for them and refuses a missing file by name.
- AGENTS.md, MASTER_PLAN §5.12, `.env.example` and SESSION_PROMPTS §A: cloud environments hold
  the paper Gateway login only, never OAuth keys.
- `docs/knowledge/ibkr.md`: the second Gateway attempt from a cloud container, and its likely
  cause (the outbound address changes per connection).

## [0.3.0] - 2026-10-12

Session 3 — IBKR read path. Read-only: no order endpoint is touched.

### Added

- `ibkr/transport/`: one transport interface with two implementations chosen by
  `OBLISK_IBKR_TRANSPORT` — OAuth 1.0a (ported from lite: DH prepend, signed big integer, the
  live-session-token signature check, renegotiation before expiry) and the Client Portal Gateway
  (pinned archive, a per-install `localhost` certificate pinned by the client and the browser,
  a Java-version gate, a headless paper login with Playwright, re-login on session loss; refuses
  profile `live`).
- `ibkr/session.py`: the request pipeline with re-arm on 401 and on the lost `/accounts`
  precondition, re-authentication, no retry on 403, jittered backoff with `Retry-After`, the
  tickle keepalive, competing-session and session-loss detection with an alert hook.
- `ibkr/ratelimit.py`: sliding windows per endpoint group below IBKR's published caps, a global
  window, a concurrency cap, per-group pauses and circuit breakers.
- `ibkr/errors.py`: errors classified by body, each with its retry advice.
- `ibkr/client.py`: portfolio (accounts, positions, ledger with the NAV in base currency only,
  cash per currency), snapshots with the settle loop and declared-unit decoding, history with a
  probe-chunked walk, contract search with the declared-venue tie-break, contract info, strikes,
  futures ladders, bond filters, funds, trading rules, algos, the trading schedule and the
  scanner; `ibkr/identity.py` (conid, venue and currency pinned; ambiguity refused; corrections
  supersede); `ibkr/guard.py` (the account must be listed and, under paper, paper-prefixed).
  The endpoint groups refuse every read until the guard has passed; incomplete position and cash
  reads raise rather than return short; snapshot field ids follow IBKR's field table where
  lite's differed (DECISIONS D37, D41).
- IBKR's trading schedule as a calendar `ScheduleSource` (`ibkr/schedule_source.py`).
- `obliskiq preflight --read-only`; without credentials it prints "no credentials" and exits 2.
- `config/defaults/ibkr.yaml`, `config/defaults/http.yaml`, `paths.ibkr_gateway`,
  `OBLISK_IBKR_GATEWAY_JAVA_HOME`; `docs/knowledge/ibkr.md`; IBKR fixtures with a sidecar note.
- Dependencies: `cryptography`, `playwright` (1.56).

### Changed

- `RetryPolicy.from_settings` and a public `retry_after_seconds` in `util/http.py`.

## [0.2.0] - 2026-10-09

Session 2 — Store, calendars and numerics. No broker access yet.

### Added

- `domain/`: frozen, `extra="forbid"` base models with no NaN or infinity and UTC-only
  datetimes — `Instrument`, `Bar`, `Snapshot`, `ChainRow`, `MacroObservation`, `Venue`,
  `Phase`, `Incident`, `SessionObservation` — and the market-data-quality helper.
- `store/`: SQLite with WAL, foreign keys and a busy timeout; a forward-only migration runner
  that checksums each script, applies it atomically and refuses edited, missing,
  out-of-order or transaction-controlling migrations; `001_core.sql` with the final table
  shapes; repositories whose every read — `COUNT(*)` included — takes a required keyword
  `as_of`, with macro series aligned on release date; row mappers that raise on a stamp they
  cannot parse.
- `calendars/`: UTC interval algebra; library-backed, synthetic and uncovered schedules with
  seasonal closes and lunch overrides; the seven-phase session model with transitions; manual
  incidents that can block and never open, with a loader that fails closed; and the
  `Calendars` facade — `venue_status` (planning view), `tradability` and `tradable_windows`
  (act-now view), `common_windows` for options, `last_tradable_session`, `session_before`,
  `common_sessions_between`, `last_completed_session`, `coverage` — with a schedule
  cross-check that alerts on a disagreement and blocks only date-critical orders.
- Configuration: `config/defaults/venues.yaml` (27 venues, the IBKR exchange-code map,
  synthetic calendars, lunch breaks, seasonal closes, order offsets, incident grace),
  `store.yaml`, `numerics.yaml`, `smile.yaml`, `liquidity.yaml`, `costs.yaml`, and
  `config/manual-incidents.example.yaml`.
- `quant/`: a numpy-only Black–Scholes–Merton engine with admissibility checks, a convergence
  mask, OTM-twin implied-volatility solving and a vega guard; the smile hygiene and
  strike-smile helpers; descriptive statistics; Newey–West, Benjamini–Hochberg, Spearman,
  Brier and moving-block-bootstrap inference with every threshold a required argument; and
  a `Decimal` cost model — commission schedules per venue, asset class and currency
  (including the bond schedules), transaction taxes by issuer country, and the friction
  tiers — that reports `no_schedule` or `tax_unknown` rather than a guess.
- Tests: calendar cases for both daylight-saving changes, the Tokyo and Hong Kong lunch
  breaks, the Hong Kong half day, the US post-Thanksgiving half day, Good Friday and Easter
  Monday, synthetic venues, incidents, source disagreement and option expiry; a golden
  snapshot of 23 venues on nine dates; migration failure branches on file databases;
  point-in-time reads; Hypothesis properties (put-call parity, implied-volatility round trip,
  price monotone in volatility, Newey–West at least the independent standard error, interval
  algebra, store round trips); a guard against hardcoded trading times.
- Import contracts: `domain` is a leaf; `store`, `calendars` and `quant` are mutually
  independent; `calendars` never reaches `ibkr`, `httpx` or `store`.
- `docs/knowledge/calendars.md` and `docs/knowledge/costs.md`.

### Changed

- Dependencies: `numpy` and `exchange-calendars` (pandas only transitively); no scipy — the
  normal CDF is `0.5 * erfc(-x / sqrt(2))`.
- The unread-config-key guard reads keyed mappings (`KEYED_MAPPINGS`) and list records; the
  exact-leaf tests of Session 1 became "every leaf has a source"; `settings show` shortens
  long values.
- Tooling: Hypothesis profiles (`ci` is derandomised), a narrow warning filter for a numpy
  deprecation inside `exchange-calendars`, a per-file `ARG002` ignore for tests, and
  `.gitattributes` fixing LF endings for migrations.

### Fixed

- Behaviour that the legacy code got wrong and the port does not repeat, each recorded in
  `docs/DECISIONS.md` (D24–D32): a clock difference of wall times across a daylight-saving
  change; a manual-incident loader that dropped every manual incident after one typo; a commission
  estimate that never charged the per-share fee on equities; an open-interest gate that
  passed when the figure was missing; an unbounded `COUNT(*)` that saw rows from the future.

## [0.1.0] - 2026-10-09

Session 1 — Foundation. No trading logic yet.

### Added

- The design documents: `docs/MASTER_PLAN.md`, `docs/SESSION_PROMPTS.md` and `AGENTS.md`
  (loaded through `CLAUDE.md`), plus `docs/DECISIONS.md`, `docs/ROADMAP.md` and
  `docs/knowledge/README.md`.
- A read-only snapshot of the three legacy repositories under `legacy/` — ObliskIQ-lite-MCP
  @ `b1ebd49`, Inversor-Inteligente @ `68280e1` (the MASTER_PLAN §6.2 paths) and
  market-pulse-bot @ `900dbf4` — with `legacy/MANIFEST.md` listing every file's source,
  commit, licence, target and action. Legacy agent instructions are renamed so no tool
  loads them.
- The Python 3.14 scaffold: `pyproject.toml` (AGPL-3.0-or-later), `uv.lock`, the `obliskiq`
  package with one documented package per area of the plan, a `Makefile`
  (`setup`, `check`, `test`, `fmt`, `lint`, `types`, `imports`), ruff, `mypy --strict`,
  pytest with a coverage floor, pre-commit hooks and import contracts (the LLM layer cannot
  reach decision, execution or the broker; compute cannot reach the broker, httpx or
  execution; nothing imports `legacy/`).
- Foundation modules ported from ObliskIQ-lite-MCP with their tests: the error hierarchy,
  structured logging (JSON or text, UTC), tolerant numeric coercion, UTC time helpers and
  the HTTP retry loop.
- The environment loader: every credential and deployment location the plan names, with
  every key, token, account id and personal identifier held as a secret that never reaches
  a repr, a log line or an error message.
- The configuration system: expert defaults in `config/defaults/`, the owner's panel in
  `config/owner.yaml`, merged into one validated model that remembers where every value
  came from and fails with plain-language, file-and-key messages; the `es` jurisdiction
  profile and the policy registry that resolves a profile's policies; an append-only,
  hash-chained, lock-protected settings-change audit log.
- The command line: `obliskiq config validate` and `obliskiq settings show`, with
  `--config-dir` and `--env-file`.
- Guard tests: every config key has a consumer, no committed secrets or personal data, no
  magic numbers in decision paths, packaging, the environment template, the CHANGELOG
  section for the current version, the workflows and the legacy snapshot.
- CI (`ci`: `make check` on uv-managed Python 3.14), automatic releases from this file,
  weekly grouped Dependabot updates and the pull-request template.
