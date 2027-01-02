# Runbook

How to run ObliskIQ on the deployment machine: in shadow, then on the IBKR paper account; how to
stop it, recover it and read what it tells you. The design is `docs/MASTER_PLAN.md` §5.14; why the
service works as it does is `docs/DECISIONS.md` D102–D105. Commands run from the checkout with
`uv run obliskiq …` (or `obliskiq …` inside the environment).

## What runs

`obliskiq serve` is one process that runs until it is stopped:

- a **heartbeat** every 5 minutes: it works the open orders (reprices, fills, retries), checks the
  protective stops, reconciles with the broker, rewrites the health file and pings
  `OBLISK_HEALTH_PING_URL` when set;
- four **decision cycles** each trading day, each an hour after a venue's open (Tokyo, Xetra, New
  York) and one an hour before New York's close: the core engine's target portfolio is compared
  with the book and its trades become orders;
- the **daily digest** half an hour after New York's close;
- each **data source** besides IBKR at the moments `config/sources.yaml` gives it (the macro
  series, the CFTC's positioning, SEC Form 4 filings, prediction markets, GDELT, the news feeds,
  earnings dates), each run recorded as the source's health; after each news run the
  **EventExtractor** reads the new items, when `GEMINI_API_KEY` is set;
- the **halt feed** (Nasdaq Trader) every 5 minutes, in the heartbeat: a halted instrument of the
  universe is not traded until it resumes; its venue and the venue's other instruments are.

Times follow each venue's own calendar, daylight saving and holidays included
(`config/defaults/runtime.yaml`). The **core** runs the variant `core.variant` names
(`config/owner.yaml` sets D50, world equities with a trend brake, on paper and live; DECISIONS D232).
While the trend is down as little as a quarter of it stays in equities and the rest waits in a
money-market fund. Each role is held in the fund the vehicle selector ranks first
(`uv run obliskiq universe vehicles <role>` shows the ranking).
The core trades when it starts, when a role leaves its outer band (the only time it sells), and
when the book holds cash beyond its targets of at least the minimum trade. A role without a
vehicle that may be bought keeps its weight in cash; the digest names it and says why.

Only one obliskiq process may talk to the broker. `serve`, `run-cycle`, `preflight`, `reconcile`
and `flatten` take a lock in the data directory; while the service runs, the others refuse.
`status`, `intents list`, `holdings`, `mode` and `kill` read the store only and work beside it.

## Before the first start

1. The machine has passed T1 (`docs/SESSION_PROMPTS.md` §A.5): the Gateway logs in unattended and
   `uv run obliskiq preflight --read-only` passes.
2. `.env` at the checkout's root (from `.env.example`): `OBLISK_IBKR_PROFILE=paper`, the paper
   account id (`DU…`), `OBLISK_IBKR_TRANSPORT=gateway`, the paper username and password,
   `OBLISK_DATA_DIR`. Optional: `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` (without them every
   message goes to the log), `OBLISK_HEALTH_PING_URL` (a healthchecks.io check, say). The data
   sources: `FRED_API_KEY`, `EIA_API_KEY` and `SEC_USER_AGENT` (a contact string SEC requires);
   without one, the source or the feeds that need it report the missing variable as a failure. `GEMINI_API_KEY` starts the EventExtractor, and
   with it the clock of hypothesis H7 (`research/preregistrations/llm-events.md`); without it the
   news items wait.
3. `config/owner.yaml`: how much the bot manages. The default is a capped book of 1,000 euros; a
   paper account holds about a million, so keep a cap there:

   ```yaml
   capital:
     mode: cap
     cap_base: "800"
   ```

   Then `uv run obliskiq config validate`.

## Where the bot lives

The checkout, `.env`, `OBLISK_DATA_DIR` and any OAuth key file stay on the machine's own disk,
outside any folder a cloud service syncs (OneDrive, Dropbox, Google Drive, iCloud) and, under
WSL2, inside the Linux home (`~`), not under `/mnt/c`. A synced folder uploads every key and
keeps old copies; a sync client or a Windows drive can corrupt the open database and break the
service lock. Broker commands print a warning on paper and refuse to start on live (D252).

If a checkout is in OneDrive, move it inside WSL:

```
# stop the service first, then:
git clone https://github.com/Almoon-D/ObliskIQ ~/ObliskIQ
cp /path/to/old/checkout/.env ~/ObliskIQ/.env
cp /path/to/old/checkout/config/owner.yaml ~/ObliskIQ/config/owner.yaml
mkdir -p ~/obliskiq-data && cp -a "$OBLISK_DATA_DIR"/. ~/obliskiq-data/
# in ~/ObliskIQ/.env set OBLISK_DATA_DIR=/home/<you>/obliskiq-data
cd ~/ObliskIQ && uv sync && uv run obliskiq reconcile run && uv run obliskiq serve
```

A copy of `.env` in a synced folder leaks even when no bot reads it: delete it and its version
history (OneDrive web, the file's "Version history"), and replace what it held that grants access or
spends money: the Telegram bot token (BotFather `/revoke`), the LLM API keys, the FRED and EIA keys
and the IBKR paper password.

## Run in shadow

Shadow is where a deployment starts: orders are simulated with the cost model and never sent
(a buy in dollars waits in shadow unless the account already holds dollars: shadow converts
nothing).

```
uv run obliskiq mode show                          # execution mode shadow
uv run obliskiq run-cycle --mode shadow --dry-run  # the plan; nothing written or sent
uv run obliskiq serve                              # runs until SIGTERM or Ctrl-C
```

Leave it under the deployment's units so it restarts after a reboot and updates with a rollback:
`docs/DEPLOY.md` (one image, `obliskiq.service` and `obliskiq-cockpit.service`). There every
command below runs as `sudo obliskiq <command>`, in a one-off container of the running image.

The owner's commands from afar (the MCP cockpit, Telegram), your settings (`obliskiq settings
set|diff|history`, applied at the service's next cycle boundary) and the pause (`obliskiq pause
on|off|status`: the cycles stop deciding, the protective exits and the brokerage session stay)
are `docs/DEPLOY.md` §6.

## Move to paper

L1 of the promotion ladder (MASTER_PLAN §5.19) asks for ten trading days of clean shadow first.
`obliskiq promotion status` reads it: each criterion met, not met or unmeasured. The broker
session's re-logins are not recorded yet (Session 18a), so L1 reads "not met" until then; the
upgrade to paper is your command whatever the verdict, and the verdict is written in its audit row
(DECISIONS D170).

```
uv run obliskiq promotion status                    # the gate's verdict on paper
uv run obliskiq run-cycle --mode shadow --dry-run   # still sensible?
sudo systemctl stop obliskiq.service                # the lock: stop the service first
uv run obliskiq mode set paper --reason "start paper trading"
uv run obliskiq run-cycle --mode paper --dry-run
uv run obliskiq run-cycle --mode paper              # one real paper cycle, supervised
uv run obliskiq status
sudo systemctl start obliskiq.service
```

`run-cycle --mode` must name the mode the store holds; it refuses otherwise.

## The scoreboard, drills and the live levels

After the digest the service grades every layer's calls; the first digest of a week writes the
weekly report (`<data dir>/reports/`) and sends its summary, the first digest of a month runs the
month's monitoring looks and capital allocation and sends the monthly report. The idea ledger
is graded with the digest too: it says "too few" for each group until about two years of ideas.
By hand:

```
uv run obliskiq scoreboard grade                      # every layer's forward record
uv run obliskiq scoreboard ledger                     # every idea's record, traded or not (H14)
uv run obliskiq scoreboard report weekly --send       # or monthly
uv run obliskiq promotion status                      # the next level's criteria
uv run obliskiq promotion drill kill passed --detail "set, entries refused, cleared"
uv run obliskiq scoreboard unfreeze <layer> --reason "what the investigation found"
```

Record each drill in paper as you run it (`breaker`, `kill`, `cash_flow`): L2 needs the latest of
each passed in paper. L2 also needs `capital.cap_base`, the capital you name for real money, to
open one normal idea: `capital viability` says how much that takes. Below the next level, `promotion
status` lists what an idea of the AI needs before real money buys it, each `met`, `NOT MET` or `UNTESTED`:
an exam its model passed, eight weeks of its ideas on paper, and a normal idea that costs 1 % or less to buy
and sell at your account's size. Until all three are met it waits; your own ideas ask for none.

Eight weeks on paper are 40 clean trading days, in a row or not. A day counts when the decisions of
Europe and New York ran and the bot was there from the first of them (an hour after Xetra opens) to the
day's report (half an hour after New York closes), but for an hour at most. A day the machine was off
adds nothing and takes nothing. Only a serious fault of the bot starts the count again: it fell or hung
with the machine on, a decision broke on an error of its own, or the account did not square by its doing.
`promotion status` gives the count, the days left out with why, and the last fault.

- **Before you switch the machine off, stop the service** (Ctrl-C, or close its terminal). Without it the
  witness shows that the machine went off under a healthy bot, but a stop you asked for leaves no doubt.
- **Run the breaker drill first:** tripping the hard breaker stands paper down, and the 40 days count
  from your return to paper.
- **On the live account the 5 days are in a row:** leave the machine on that week.

## Prepare real money

Nothing here trades: the live account's store starts in shadow, which sends no order. Real money has
a store of its own, started from the paper account's (DECISIONS D246). The paper bot goes on as it is,
and its store is only read.

```
uv run obliskiq live start --to ~/obliskiq-live              # what would go and what stays
uv run obliskiq live start --to ~/obliskiq-live --confirm    # create it
```

Then write a settings file for the live account (`live.env`, never in the repository) with
`OBLISK_DATA_DIR` on that directory, `OBLISK_IBKR_PROFILE=live`, the live account's id and OAuth keys,
its own `OBLISK_OWNER_FILE` (where `capital.cap_base` is the money you name) and a Telegram bot of its
own, so that each message says by its chat which account it is about. The kill switch and the pause are
each bot's own too. The commands on the live account take that file with `--env-file live.env`:

```
uv run obliskiq --env-file live.env serve                    # in shadow, beside the paper bot
uv run obliskiq --env-file live.env promotion status         # what real money still lacks
uv run obliskiq live evidence --to ~/obliskiq-live           # on the paper account's settings: read its record again
```

**What the account already holds.** Before its first trade, enter each purchase of a fund, share or
foreign currency the bot may also trade, or the tax record will not know what it cost. The figures are in
IBKR's statement: units as the account shows them today, what they cost in euros with fees, the day:

```
uv run obliskiq --env-file live.env tax opening add --conid 78999785 --quantity 20 --cost 1800 \
    --bought 2024-06-03 --note "statement of 2024"           # without --confirm it only shows the effect
uv run obliskiq --env-file live.env tax opening add --currency USD --quantity 500 --cost 460 \
    --bought 2025-02-03 --note "statement of 2025" --confirm
uv run obliskiq --env-file live.env tax opening list         # and `tax opening cancel <number>`
```

To correct one, enter the right one and then cancel the wrong one: once something was sold, the record
refuses to be left without what was sold.

Real money needs the paper account's record passed and read in the last 30 days, five clean trading
days of shadow on the live account and a named capital that opens one normal idea. An upgrade to
live-small or live is refused unless `promotion status` passes for that level and the profile is
`live` (OAuth, never from a cloud session); it is still your command
(`obliskiq mode set live-small --reason ...`).

**After a stand-down to shadow** (the hard breaker, three failed cycles) the bot sells nothing and
keeps the stops. Look at why, reset the breaker if it tripped (`obliskiq breakers reset`), and after one
clean whole trading day `mode set` takes you back to the level you were in. The three months of
live-small start again.

## The off-hours alarm (owner, on the machine; off until you turn it on)

It watches SPY, XDWD and what the bot holds while their markets trade, about 09:00 to 02:00 in Madrid on
weekdays. A sharp fall seen twice stops new buys until that market's next close. It never sells, and it sees
nothing while the service is off (DECISIONS D225).

```
uv run obliskiq settings set market_alarm.enabled true --reason "watch outside hours" --confirm
uv run obliskiq alarm status                                        # the last look and what is stopped
uv run obliskiq alarm resume --reason "I looked at it" --confirm    # end the stop before the close
uv run obliskiq settings set market_alarm.enabled false --reason "..." --confirm
```

The service takes the setting at its next cycle. After turning it on, read `alarm status` before 15:30 and
after 22:00 in Madrid on two days: `calm` means it has prices to watch; `blind` says why it has none.

## A share that splits

The bot sees it, puts its purchases, levels and stops on the new shares and tells you. While a price has
jumped and IBKR has not said why, it leaves that share alone, one session at most. Only a change that is no
split it knows (a merger, a part of the company set apart) waits for you:

```
uv run obliskiq splits list                      # the splits recorded and the shares left alone
uv run obliskiq splits settle 355720826 3:2       # three new shares for every two old ones
uv run obliskiq splits settle 355720826 same --confirm    # the shares are the ones they were
```

Look first at the position in IBKR: how many shares there were and how many there are. Add `--confirm` to
record it; it cannot be undone. All are safe beside the running service.

## Stop

- **Stop the service**: `sudo systemctl stop obliskiq.service` (SIGTERM). The job in hand
  finishes, the health file says `stopped`. Resting orders stay at IBKR: day limits expire at the
  close, protective stops (the core carries none) keep resting.
- **Kill switch**: `uv run obliskiq kill on --reason "…"` blocks every order that adds risk at
  once, even with the configuration broken; the running service's sweep cancels working buys and
  conversions within seconds and keeps protective exits. `kill off --reason "…"` lifts it.
- **Flatten**: `uv run obliskiq flatten --confirm` sells every managed position. It is separate
  from the kill switch and needs the service stopped (the lock).

## Recover

The service recovers by itself when it starts: runs a killed process left open are marked
`interrupted`, every order that may be at IBKR is looked up by its id (a crash never orders twice),
and a cycle missed in the last two hours runs at once; an older one is recorded as missed. The data
a machine that was off did not read (sources, collections, the compute step, the analyst) is read
late, the newest run of each, one at a time and clear of the cycles: leave it on about an hour.

Every message the bot sends is made twice (`reporting.language`: `es`, or `en` for one text only):

- **Telegram** gets a few lines in Spanish: what happened, whether money moved and what to do.
- **The record** keeps the English original with every detail, and beside it what Telegram got:
  `owner-messages.jsonl` in the data directory, one line per message (`at`, `subject`, `body`,
  `told`, `delivered`), and the service's log. `delivered` is false when Telegram refused it.

To read about a message from Telegram, search the record for its title:
`grep "Una posición está sin protección" "$OBLISK_DATA_DIR/owner-messages.jsonl" | tail -n 1`. The
`subject` of an alert ends with the kind this table lists.

| You see | Do |
|---|---|
| `status` shows the heartbeat STALE | The service is down or hung: `sudo systemctl status obliskiq.service`, its journal (`sudo journalctl -u obliskiq.service`), then restart it. |
| `reconciliation drift` (digest, alert) | New buys are frozen. `uv run obliskiq reconcile run` (stop the service first) shows the findings. If IBKR is right (a dividend, a manual trade), `uv run obliskiq reconcile accept --reason "…"`, with `--not-the-bots` when the bot did not cause it (a merger, a transfer; trades by hand it sees by itself): a difference accepted without it starts the clean days again. If you forgot it, accept again with it. Explain cash with `cash classify`, not with an accept. A currency below zero is a debt: one the bot can convert (`execution.currency.pairs`) has to be covered; in any other the acceptance lasts until the debt grows. |
| `service.fell` | The bot ended or hung with the machine on, and nobody asked it to. Positions keep their stops at IBKR. It is running again when you read this; the clean days start again. Report it with the log of that hour. |
| `reconciliation incomplete` | IBKR's data was partial; the next heartbeat retries. If it persists, check the Gateway. |
| a plan or an order says `no reconciliation has run yet` or `the latest green reconciliation … is … old` | New risk waits for a green reconciliation at most 15 minutes old (`execution.reconcile.max_age_seconds`). The service reconciles every heartbeat and before a cycle that finds none, so this lasts one heartbeat after a start; if it persists the heartbeat is failing: read `status`. Sells and stops are never frozen. |
| `session.reauthentication_failed` | The Gateway could not log in again (after IBKR's daily reset, say). Protective stops rest at IBKR, so this costs cycles, not protection. Check the Gateway's log; the keepalive retries once its re-login interval passes. |
| `session.competing_session` | Another login took the paper username: stop it (a Claude session, a browser). |
| `service.downgraded` | Three cycles in a row failed; the mode is shadow. Read the run log (`status`, the digest's errors), fix the cause, then `mode set paper` again. |
| `breaker.frozen` | The managed book fell more than 15 % beyond global equity within a month: new buys are frozen and those waiting at IBKR are cancelled while that holds; sales and stops go on, and nothing is sold for it. `status` shows the fall and the limit. Look at what fell (a holding, a price, a fill) before anything else. |
| `breaker.hard_tripped` | The book fell more than 25 % beyond global equity from a daily close: the mode is shadow and stays there. Nothing was sold. Find the cause, then `uv run obliskiq breakers reset --reason "…" --confirm` and `mode set paper`; the hard breaker and the loss brake measure again from the closes after the reset. If the alert says the `FORCED_SHADOW` file holds the mode, the store could not record the change: repair the store first; the next `mode set` removes the file. |
| New ideas enter at half size, or none does (the digest and `breakers status` say so; no alert) | The ideas themselves lost 10 or 20 % from their best close: a fall of the reserve or of the market is not counted. Nothing was sold. It eases as they recover. With no idea open they cannot, so after a 20 % loss only `breakers reset` lets new ones in: look first at what went wrong with the closed ones. |
| `breaker.unreadable` | The book's value could not be read, IBKR showed an order's shares without its trade or the reverse (it clears once both agree; a `reconciliation drift` beside it says what to do), or its last daily close is more than five days old (the service was down, or was in another mode): new buys wait until the next close is recorded at the day's last cycle. |
| `ObliskIQ market alarm` (no alert kind) | An index or a holding fell sharply from its last close. New buys (or the buys of that holding) are stopped until the time the message gives, and end by themselves. Nothing was sold. `alarm status` shows what it read; `alarm resume` ends it before. |
| `shares.doubt` | A price jumped as a split makes it, and IBKR's history does not say so yet: that share is neither bought nor sold until it does or its session closes. If the alert says the history was restated by no split the bot knows, look at the position in IBKR and say what happened: `splits settle` (above). |
| `shares.ended` | The simulated book held a contract that no longer exists: IBKR retired it (a merger, a company replaced by another) or the option expired. It was let go at the last price it had, and its idea closes. Nothing to do. |
| `market_alarm.blind` | No index has had a reliable price for two hours while its market trades: a fall would not be seen. Nothing is stopped for it. `alarm status` says why for each one. |
| `order.cancel_failed` | A brake tripped and a buy already at IBKR could not be cancelled: it may still fill. The next cycle tries again. If it repeats, cancel it in IBKR yourself. |
| `order.book_cash_negative` | The managed book spent more than its own cash (interest counted as its own and later moved out, say). It buys nothing until a sale or a deposit brings it back; sales and stops go on. Check `uv run obliskiq cash list`: a flow counted in the book that is not its own is corrected with `cash reclassify`. |
| `service.stuck_intent` | An order with no answer, or open past its expiry. `uv run obliskiq intents list`; compare with IBKR's open orders; `reconcile run`. |
| `service.target_unconfirmed` | IBKR does not confirm a core fund's conid (it resolves to another, or is not found): that fund is never bought, and the role uses the next-ranked vehicle or keeps its weight in cash. Report it; the conid in `config/universe.yaml` needs a correction (a corrected pin supersedes the old conid). |
| `order.warning_declined` | IBKR asked to confirm a warning the reply policy does not confirm; the order was cancelled. The alert and `intents list --all --history` carry IBKR's own words. |

## Read the digest

- **Mode, kill switch, reconciliation**: what may trade, and whether new risk is frozen.
- **NAV**: the account's net liquidation value, read once a day, and the time-weighted return
  over the last `runtime.status_report_days` with your deposits and withdrawals neutralised.
- **Book**: managed capital, then each role: what is held, its share, its target and what the plan
  does now (`hold`, `buy`, `sell`, `skip` with why).
- **Intents, fills**: today's orders and executions (`simulated` in shadow).
- **Runs, errors**: today's cycles; an `error`, `partial` or `interrupted` run is listed with the
  step that failed.
- **Venues**: 🟢 regular, 🔵 auction, 🟣 extended hours, 🔘 lunch, ⚫️ closed, ⚪️ no session today;
  a venue that should trade but cannot: 🚨 incident, ♦️ inconsistent schedule, 🔶 IBKR's schedule
  disagrees, ❔ not covered.
- **Health and open alerts**: the last heartbeat, the broker session, the last cycle, and the
  conditions still holding (each was sent once when it began).
- **Thesis book**: its capital, each open idea with what the plan does (`enter`, `hold`, `exit`,
  `close`, or `wait` with the reason it is withheld), the ideas that ended today and why, and the
  record of the closed ones for the book, each source and each conviction level.
- **Withdrawals, questions, unexplained cash**: each open reservation and how it is met, the
  questions waiting for your answer, and any cash change the bot could not explain (new buys are
  frozen until you classify it).

The subject line counts what needs attention; "nothing needs attention" is a full digest with no
failure in it, never an empty one.

## Money in and out, questions, tax

None of these opens a brokerage session, so all are safe beside the running service, except `tax
rebuild --confirm`, which needs it stopped. Each one that records something first says what it would
do; add `--confirm` to record it.

```
uv run obliskiq cash deposit 1237.57                    # money you added
uv run obliskiq cash reserve 1000 --by 2026-11-15 --reason "car"   # money you will take out
uv run obliskiq cash list                               # R<n> reservations, F<n> flows, E<n> events
uv run obliskiq cash withdrawn R1                       # you took the reserved money out
uv run obliskiq cash cancel R1                          # no longer needed
uv run obliskiq cash classify E1 interest --outside-book   # explain a cash change the bot froze on
uv run obliskiq cash reclassify F2 interest --outside-book   # correct a flow the broker shows
uv run obliskiq questions list                          # what the bot needs you to decide
uv run obliskiq questions answer 3 postpone             # by its deadline, or the default applies
uv run obliskiq holdings external add --broker DEGIRO --symbol VWCE --quantity 10 \
    --currency EUR --value 1100                         # a holding at a broker with no API
uv run obliskiq cash classify E4 dividend --in-book --withheld 1.50 --country US   # with the tax kept at source
uv run obliskiq tax report --year 2026 --out tax-2026.csv   # not tax advice
uv run obliskiq tax rebuild --reason "trades of a test"  # a paper account's record, worked out again
```

The tax record of a real account counts every trade in it, yours included, because the law does; it
does not see what you hold at other brokers. That of a paper account counts the bot's trades alone.
`tax rebuild` works a paper record out again from the recorded trades and shows what would change; it
refuses a real one.

Dividends and interest count in the tax record once classified. Without more, the amount that arrived is
the income and its day the one the cash showed it. If the source kept tax, say how much (`--withheld`, or
`--gross` for the amount before tax) and which country (`--country US`); if it was paid another day,
`--paid-on 2026-12-30`. IBKR's activity statement has all three. `cash reclassify` with the same words
corrects one already recorded. Interest you pay, and tax kept in a charge of its own, lower nothing: the
report lists them as not counted.

`cash classify` asks whose money it is when the bot manages a capped book. `--outside-book`:
interest on the account's own cash, or a dividend or fee of something the bot does not hold.
`--in-book`: a dividend or fee of something the bot holds, or money you give it. If in doubt,
`--outside-book`: it never adds to what the bot may spend.

Correcting a flow (`cash reclassify`, `cash cancel`, a deposit recorded late) also corrects the
daily closes behind the growth and the breakers, so it reads as neither a loss nor a gain. It
releases no tripped breaker: that takes `breakers reset`.

A reservation lowers what ideas may use at once. Its money stays invested in the reserve until two
weeks before the date (`capital.reservations.raise_days`); the bot then raises the cash, and asks
before selling a protected position. Without an answer by the deadline, the withdrawal wins. If the
market falls meanwhile, the amount is still met: more of the reserve is sold.

## Your ideas (the thesis book)

None of these opens a brokerage session, so all are safe beside the running service. An idea is
judged at the service's next cycle; with no idea the book holds nothing.

```
uv run obliskiq idea add FCX --expect "copper tightens as mines close" \
    --target 60 --invalidation 38 --horizon 2027-06-30       # a symbol of config/universe.yaml
uv run obliskiq idea add SGLD --bearish --expect "equities fall" \
    --target 400 --invalidation 300 --horizon 2027-03-31     # a bearish view: a defensive instrument
uv run obliskiq idea add --stock NVDA --expect "..." \
    --target 220 --invalidation 150 --horizon 2027-06-30     # a US stock on the SEC's listings
uv run obliskiq idea isin T3 US67066G1040                    # its ISIN by hand, if it waits for it
uv run obliskiq idea add --candidate jp:toyota_motor --isin JP3633400001 --expect "..." \
    --target 4000 --invalidation 2500 --horizon 2027-06-30   # a share of a holdings file
uv run obliskiq idea add SPY --bearish --as option --expect "US equities fall" \
    --target 420 --invalidation 530 --horizon 2027-03-15     # its own fall: a long put or nothing
uv run obliskiq idea add SPY --as auto --expect "..." \
    --target 600 --invalidation 470 --horizon 2027-01-15     # a call if the sleeve's gates pass
uv run obliskiq idea list                                    # open ideas (--all: every idea)
uv run obliskiq idea show T1                                 # one idea, its log and its grade
uv run obliskiq idea withdraw T1                             # before its first fill only
```

- **What an idea needs.** The instrument, what you expect and why, a target price, an
  invalidation price (what proves it wrong) and a horizon. Without one of them it is refused and
  nothing is stored. The target lies above the invalidation: the book never shorts. Prices are in
  the instrument's own currency.
- **Options.** `--conviction high` or `max` multiplies the size (1.5 and 2 times a normal idea)
  inside the position cap. `--entry-max` enters only at or below a price. `--enter-by` is the last
  day to enter; without it the idea may be entered for `thesis.entry_window_days` (20).
- **A US stock** on the SEC's latest listings is named by its ticker (`--stock`; the stock
  screen must have run once). In shadow it trades at once; on paper and live it needs its ISIN,
  by which the tax lots are kept. The service finds it by itself in the funds' reports to the SEC
  and checks it with IBKR (DECISIONS D248). When it cannot, the idea waits with `no_isin` and says
  which check failed; `idea isin` gives it by hand, while the idea is still a candidate, and always
  wins. `idea show` says the ISIN kept and who states it.
- **A share of a holdings file** is named by its stock candidate's key (the holdings files
  `obliskiq collect candidates` reads) with its ISIN, which the tax lots are kept by. The service
  resolves it through IBKR's contract search at its next cycle. A fund, ETF or ETC enters through
  a reviewed entry in `config/universe.yaml`, because its eligibility is judged on its declared
  attributes.
- **What happens next.** The gate judges it: the mandate, eligibility, liquidity, the caps, the
  ratio of the target's gain to the invalidation's loss (at least `thesis.min_gain_to_loss`; in a
  currency expected to lose ten points a year or more, also after that loss), a free slot. A
  refusal is final and says why; anything else withholds the idea, with the reason in the digest,
  until its entry window ends. Once approved its text never changes. It leaves at its target, its
  invalidation or its horizon; on paper a stop rests at the broker at the invalidation. A closed
  idea is graded against what it wrote.
- **Capital.** In shadow and on paper the book hunts with `thesis.capital_share` of investable
  capital (1 in `config/owner.yaml`: all of it, less the cash floor), an eighth of it for a
  normal idea. Capital no thesis holds waits in the reserve; when an approved idea needs more
  cash than is free, the reserve sells for it pro rata and the idea enters at a later cycle. A
  fund whose loss the two-month rule would defer is sold last on paper, where a loss is no tax, and
  never with real money (DECISIONS D248). On the live account the book's share is the
  capital allocation rule's and at most half of the account (`capital.satellite_ceiling`, H13's own
  limit; DECISIONS D232).
- **What a currency may lose.** `uv run obliskiq currencies` lists every currency's inflation and
  interest rate, what it is expected to lose against the euro in a year, and what its interest leaves
  in euros, open and hedged. `--currency TRY --yield 0.38` weighs one yield (a Turkish bill at 38 %).
- **What your account can buy.** `uv run obliskiq capital viability` (add `--capital 5000` for
  another size) says, for real money: how large an idea is, how many shares it buys, what buying
  and selling them costs, and the smallest account at which a normal idea opens. It reads the
  store alone. Real money refuses an idea whose round trip costs more than 2 % of it
  (`thesis.max_round_trip_cost`), or that nobody can price; shadow and paper trade it anyway, and
  the weekly report says how many real money would have refused (DECISIONS D216). It also shows the
  larger account at which a normal idea costs 1 % or less, which the ideas of the AI wait for.
- **What crossing the market costs.** `uv run obliskiq capital spreads` (or with symbols: `capital
  spreads SPPW FCX`), with the service stopped and the exchange open, shows the gap between bid and
  ask of each instrument now, or why its quote is not trusted and the assumed cost stands
  (DECISIONS D224). It only reads.

## The stock screen (owner, once)

Free US stock data, collected forward for the thesis book's untested stock screen (DECISIONS
D180). It needs `SEC_USER_AGENT` (a contact string the SEC asks for) in the env file and no
broker session, so it can start before the paper login exists. Start it once by hand, then
`serve` runs it on schedule:

```
uv run obliskiq sources run stock_listings && uv run obliskiq sources run stock_fundamentals \
    && uv run obliskiq sources run stocks_abroad && uv run obliskiq sources run stock_bars
uv run obliskiq sources run stock_isins    # the ISINs: some 440 MB, one to three minutes
uv run obliskiq sources health      # the five of them
```

- **What runs.** The SEC's listing snapshot and the SIC of 600 new companies a day, its XBRL
  frames, and Yahoo's bars of 1,500 names a run, four runs a day: every name about once a day,
  each read catching up every session since the last.
- **Shares abroad** (DECISIONS D241). `stocks_abroad` downloads the iShares funds' holdings files
  once a week and reads Yahoo's annual accounts of 600 names a run, two runs a day: the first pass
  takes five runs, and each name is read again a month later. The markets are
  `stocks.abroad.exchanges`. The sheet says how many names of each currency it ranked. An idea of
  yours names one by Yahoo's symbol: `idea add ... --stock 7203.T`. Its ISIN is found as a US one's is; Hong Kong's
  and Singapore's lists already give it.
- **London and Tel Aviv** (DECISIONS D250) are quoted in pence and agorot. The bot shows and takes
  every price in pounds and shekels, your `--entry-max` included. On paper and with real money it buys none
  until a round trip there squared (section F, "Shares in pence").
- **The ISINs** (DECISIONS D248). `stock_isins` downloads, once a quarter, what every fund registered
  with the SEC holds. A new quarter appears some weeks after it ends; until then a run finds nothing new.
- **Korea, Taiwan, India, Brazil and China** (DECISIONS D244). `stocks_abroad` also reads Hong Kong's list of
  lots (and Singapore's) once a week and the accounts of the companies with a line in New York; `sources run fred` reads the
  Taiwan dollar. `uv run obliskiq universe lines TSM --usd 5000` prices each line of a company, those in Europe too, and says why a
  home share is not bought; without a name, a row for each. The ratios (`stocks.receipts`) are kept by hand:
  when one changes, the name leaves the screen until the ratio and `read_on` are written again.
- **What it shows.** The digest's thesis book carries one line: names listed, names that left
  the listings since the first snapshot, the screen's status. A name's first read loads 400
  days of bars, so the screen is `immature` only until the first pass has read its names,
  about a day; then the analyst's fact sheet carries its top names, each labelled
  untested. For twelve months the sheet also says that the industry trend counts only the
  names listed when the collection began (DECISIONS D190). It sizes nothing and no gate reads
  it.
- **`stock_bars` failing with `throttled`.** Yahoo answered nothing for too many names in one
  run: nothing is recorded about them and the next run asks them first. One name answering
  nothing is `unresolved` in its run's detail, never a delisting.

## The events (owner, once)

What the SEC's filings say is happening to a listed name, dated, on the analyst's fact sheet
(DECISIONS D189, D200). Same `SEC_USER_AGENT`, no broker; `serve` runs it after each New York
close. Start it once by hand after the stock screen:

```
uv run obliskiq sources run sec_filings
uv run obliskiq sources health      # sec_filings
```

- **What runs.** EDGAR's daily form index of each weekday of the last 30 days not yet read: listed
  names' 8-Ks with their items, every registration form and pricing
  prospectus; then up to 20 new prospectuses of listed issuers, read for an IPO's price,
  shares and shortest stated lock-up.
- **What it shows.** The digest's `events` line; on the sheet, the events of names passing the
  floors, newest first, and lock-ups ending in the next 30 days. Results dates and index
  changes have no free source: one `no_source` line each. The dossier reads the candidate's
  latest 10-K, 10-Q and recent 8-Ks. Nothing here sizes or gates anything.

## The analyst's models and budget (owner, on the machine)

The analyst runs as segments side by side (`config/llm.yaml`, DECISIONS D188, D198): `lite`
(Gemini Flash-Lite for both passes), `mid` (Flash-Lite scans, Gemini Flash writes the theses)
and `strong` (Flash-Lite scans, Anthropic's Claude Fable writes them). Each is graded in the idea
ledger; only the trading segment's theses may take a slot (`lite` as shipped). A segment whose
provider has no key makes no call and says so in the digest.

1. **Anthropic's key** (for `strong`). At console.anthropic.com, *API keys*, *Create key*. It is
   billed apart from any Claude subscription. Add one line to `.env` at the checkout's root:
   `ANTHROPIC_API_KEY=<the key>`. `GEMINI_API_KEY` serves `lite` and `mid`.
2. **The monthly budget**, in US dollars over every model (5 as shipped). A call whose worst
   case would pass the budget, or its segment's share of it (`lite` 20 %, `mid` 30 %, `strong`
   40 %), is not made. With `strong` on, 30 is a reasonable start (one Fable dossier can cost
   up to about 0.70):
   `uv run obliskiq settings set llm.budget.monthly_usd 30 --reason "three analyst segments"`,
   read the preview, then the same line with `--confirm`. From Telegram it may only be lowered
   or restored up to 5.
3. **Restart the service** so it reads the key: stop `serve` (Ctrl+C in its window, or
   `sudo systemctl restart obliskiq.service` under the supervisor) and start it again.
4. **Check**: `uv run obliskiq llm status` prints each segment's models, prompt hash, calls,
   drafts this week and spend against its share; `uv run obliskiq llm analyst` runs every
   segment once now.
5. **The trading segment** changes only when the ledger says one has earned it:
   `uv run obliskiq settings set llm.analyst.trading_segment <name> --reason "<why>"`, then
   `--confirm`. It is audited; nothing changes it on its own.

## The analyst's replay (owner, on the machine)

The replay (H15, `research/preregistrations/analyst-replay.md`, DECISIONS D191, D199) runs the
`lite` and `mid` segments on 86 Monday sheets after their models' training cutoff and 86
before it, rebuilt from the SEC and Yahoo as they stood on each date, and grades every call at
once. It keeps its own store (`replay.sqlite3` in the data directory), never touches the
forward record, the broker or a gate, and does not disturb `serve`. **Its second run waits** for
Session 37's result (DECISIONS D212), and `probe` and `run` refuse to ask until it is registered
again with the real cutoff of `mid`'s model (D221): do nothing here until a session says so. It
needs `SEC_USER_AGENT` and `GEMINI_API_KEY` in `.env` (both already there for the stock screen and
the analyst).

0. **Only after the void run of 2026-11-30** (DECISIONS D202): with the service and any replay
   stopped, set the old store aside so the replay starts clean, then do steps 2 to 5 again (the
   cap stays):
   `mv "$OBLISK_DATA_DIR/replay.sqlite3" "$OBLISK_DATA_DIR/replay-void-20261130.sqlite3"`
   (with the data directory your `.env` names, if the variable is not set in the shell).
1. **The cap**, in US dollars over the whole replay (0 as shipped, so nothing is asked until
   you set it). The commands refuse a step whose worst case would pass it and say how much it
   needs; the worst case is about 150 to 190, what it spends is far less (most scans name few
   candidates):
   `uv run obliskiq settings set llm.replay.max_usd 200 --reason "the analyst replay (H15)"`,
   read the preview, then the same line with `--confirm`.
2. **Load** (an hour or more; no cost): `uv run obliskiq research replay load`. It reads the
   SEC's quarterly indexes, its ticker file, each company's SIC, the bulk company facts (over a
   gigabyte, downloaded once into the data directory) and Yahoo's closes. Run it again if it
   stops: every finished step is kept.
3. **The memory probe** (paid, small): `uv run obliskiq research replay probe`. It asks each
   model whether a stock rose after a date; a quarter it remembers is trimmed from the verdict.
4. **The replay** (paid): `uv run obliskiq research replay run`. It can be stopped (Ctrl+C) and
   started again; a sheet stopped half-way is recorded `interrupted` and never paid twice. When
   the provider refuses (Google's free tier has a daily quota), `probe` or `run` stops and says
   so: run it again the next day and it resumes where it stopped.
5. **The report**: `uv run obliskiq research replay report` writes
   `research/reports/analyst-replay.md` and prints it; `uv run obliskiq scoreboard ledger`
   shows the replay beside the forward ledger. Paste both into a Claude session.

The report proposes, it never changes: which segment trades, and which lose their budget share,
stay the owner's command (`llm.analyst.trading_segment`, step 5 above).

## The analyst's exam (once, at no cost)

The exam (H19, `research/preregistrations/analyst-adds-recent.md`, DECISIONS D221) asks two models
which companies will beat the median one, on 58 past dates, 29 of them after both models' training
cutoff, and reads whether their answers hold something the simple facts they are shown do not. The owner
approved it **only at no cost** (2026-12-24): a session runs it from the cloud on Google's free plan,
which allows 20 requests a day to Gemini Helium, so it lasts about eight days. It shares the replay's
store, loader and cap, and touches neither the forward record, the broker nor a gate. It needs
`SEC_USER_AGENT` and `GEMINI_API_KEY`.

1. **Load** (no cost), only into a store that holds nothing yet: `uv run obliskiq research replay load`
   (an hour or more; run it again if it stops).
2. **The size of it** (no cost): `uv run obliskiq research replay rank --cost`. The first time it draws
   the names of the 58 dates, about a quarter of an hour; it asks the models nothing. It prints the
   calls left and the most they would cost at the paid price: USD 47.3.
3. **The plan of the key**, before every stretch: a request to a model the free plan does not serve
   (`gemini-3.1-pro-preview`) has to be refused with HTTP 429 naming a `free_tier` limit of 0. Any other
   answer means that the key may be charged: stop, and ask the owner.
4. **The cap**, above the figure of step 2:
   `uv run obliskiq settings set llm.replay.max_usd 50 --reason "the exam (H19)"`, then the same line
   with `--confirm`. A cloud session sets it in a copy of the owner's file that `OBLISK_OWNER_FILE`
   names, never in the repository. It counts every call at the paid price, though the free plan
   charges nothing.
5. **The exam**, once a day until it is over: `uv run obliskiq research replay rank`. When the day's
   requests end it stops and says so; the next day it goes on where it stopped, and no answer is asked
   for twice. The day ends at midnight in California (09:00 in Madrid). No segment of the bot uses
   either model, so the exam takes none of its requests. It shows no result before the last question. At
   the end it writes `research/reports/analyst-adds-recent.md` and prints it.
6. **Back to zero**: `uv run obliskiq settings set llm.replay.max_usd 0 --reason "the exam is over"`,
   then the same line with `--confirm`.

The report gives each model one of three readings, fixed before any answer: go on, stop or cannot
tell. "Cannot tell" says nothing against a model. It proposes and never changes anything
(ROADMAP, "What the first verdict decides"). `rank --report` writes it again at no cost.

**Recording it.** The session that merges the report writes each model's reading in the exam's entry of
`research/pattern_registry.yaml`, with the model's id as the calls were made to it and the estimate the
report gives. The bot reads it there before real money buys an idea of that model; θ it takes from the locked
registration, and an entry it cannot read counts as no exam at all (`scoreboard/exams.py`, DECISIONS D234).
The figures here are only an example:

```yaml
    outcome:
      read_on: 2027-01-05
      models:
        gemini-3.5-flash-lite: {reading: cannot_tell, estimate: 0.004}
        gemini-helium: {reading: go_on, estimate: 0.031}
```

## The exam on companies' filings (two readings, at no cost)

The exam (H20, `research/preregistrations/analyst-reads-events.md`, DECISIONS D235) shows a free model what a
company has just filed on a special situation (a buyback, insiders buying, a sale, a merger) and asks how likely
its share is to beat its industry over the next thirteen weeks. A session runs it from the cloud, **free or not at
all**: it refuses a model with a price, and `llm.replay.max_usd` stays at 0. It uses the store the H19 exam leaves,
with its closes, and touches neither the forward record, the broker nor a gate. It needs `SEC_USER_AGENT`,
`GEMINI_API_KEY` and about 6 GB of disk.

1. **After H19.** Nothing is asked until H19's entry in `research/pattern_registry.yaml` has its outcome: both use
   the same free key. The command refuses before that; `--load` does not ask, so it can run at any time.
2. **Load** (no cost): `uv run obliskiq research replay read --load`. It brings the SEC's, FINRA's and Yahoo's files
   up to yesterday (about 4 GB the first time, only what is new later), fixes the events of each part whose dates are
   over and reads the filings to show. Count on an hour and a half: an hour for the closes of some 6,800 shares and
   half an hour for the filings. Run it again if it stops: what it has read is kept. **At the earliest on 7
   January 2027** for the first reading: the SEC posts a quarter's insider trades about a week after it ends, and the
   command says which file it waits for. Once a part is fixed it never changes.
3. **The calls a day**: `uv run obliskiq research replay read --allowance`. It sends up to 100 requests that Google
   refuses as malformed, answers none and charges nothing for, and keeps the daily limit it finds. They spend that
   day's calls, so the questions start the next day. Under 100 a day the exam is not run and the owner is told.
4. **The questions**, once a day until none is left: `uv run obliskiq research replay read` (`--minutes 50` to stop
   it in time). About 2,450 in all for the first reading, one filing each, four seconds apart at least: 80 a day end
   it by 8 February, and a later end only makes the reading later. When the day's calls end it stops and says how
   many are left; a call Google refuses stays pending, and no answer is asked for twice. The day ends at midnight in
   California (09:00 in Madrid). It never shows a result.
5. **The first reading**, companies of all sizes, **from 8 February 2027**: `--load` once more, for the closes, then
   `uv run obliskiq research replay read --report`. It refuses before that day, while a filing is still to be asked,
   or without the closes of the thirteen weeks. It makes the reading once, writes
   `research/reports/analyst-reads-events.md` and prints it. It says nothing by size of company.
6. **The second reading**, small companies alone, **from 7 July 2027**: `--load` from about 7 April, when the first
   quarter's insider trades are out, then steps 4 and 5 again. Only the events filed since November are asked.

Keep the replay's store between the two readings: the fixed events, the answers and the closes of shares that Yahoo
drops meanwhile live only there. The files under `reading/` can be read again.

The report gives each reading (go on, stop or cannot tell), what it does not say, and how the filings the model
likes best did against the world fund, in euros and after costs, twice: the best fifth of the whole window, as H20
registered it, and those picked with only what was known on their day, a list that could have been bought
(`research/preregistrations/analyst-reads-events-forward.md`, DECISIONS D242). It proposes and never changes anything.

**Recording it.** As with H19, the session that merges the report writes the reading in the exam's entry of
`research/pattern_registry.yaml`, by group and with both comparisons with the fund. "Go on" opens nothing for real
money unless `beats_fund` (H20's own) and `beats_fund_known_then` (chosen on their day) are both `true`; without the
two the entry cannot be read, which counts as no exam. The figures here are only an example:

```yaml
    outcome:
      groups:
        all:
          read_on: 2027-02-08
          models:
            gemma-4-31b-it:
              {reading: go_on, estimate: 0.12, beats_fund: true, beats_fund_known_then: false}
```

## The analyst's first share on paper (owner, on the machine)

One idea of the analyst from its draft to its grade, with nothing typed on the way (DECISIONS
D248). First, once, with the Gateway logged in and the service stopped:

```
uv run obliskiq sources run stock_isins
uv run obliskiq universe contract AAPL MSFT 7203.T
```

The second only reads. Its first line says whether IBKR's contract search reads ISINs; under each
share, `ISIN … : the contract search answers this contract`, or why it has none. If the first line says
`answers none of`, paper still buys, with the ISIN the funds state, and real money waits: paste the output
into a Claude session either way.

Then the service does the rest. `uv run obliskiq idea list` names the analyst's ideas, and `uv run
obliskiq idea show T<n>` prints one's log. A US share takes about a day and a half; each step and the line that
proves it:

| Step | When (Madrid) | The line |
|---|---|---|
| The draft | about 4:30 | `intake (analyst): handed in by analyst` |
| The contract | the next cycle, 10:00 | `resolved (thesis book): pinned to conid …` |
| The ISIN | 16:30 | `resolved (thesis book): ISIN … (… filers in the funds' reports to the SEC …)` |
| Its price history | the night | until then `withheld …: liquidity_unmeasured`; after it, that reason is gone |
| The funding sale, when cash is short | the next 16:30 | `state …: approved at …: the gate passed; the reserve sells …`, then `order …: the reserve's funding sale` |
| The entry and its conversion | that cycle, or 21:00 after a funding sale | `order …: entry of …`; `intents list --all` shows the buy and, when dollars were short, the conversion |
| The stop | the heartbeat after the fill | `intents list` shows a `SELL` of the same units, its stop at the invalidation |
| The fill | the next cycle | `state …: its entry filled`; `holdings list` shows the share as `satellite` |
| The exit | at the target, the invalidation or the horizon | `order …: exit (…)` |
| The lots | the heartbeat after the exit | `uv run obliskiq tax report --year 2027 --out tax-2027.csv` has its sale |
| The grade | the cycle after the exit | `state …: closed by …`, and `grade: …` at the end of `idea show` |

An idea that stops at a step says why in its last `withheld` line; paste it. To see the whole way without waiting
for a target, hand in an idea of your own on a liquid share whose target and invalidation lie near its price.

## Before a Claude session with live IBKR checks

IBKR allows one brokerage session per username. A Claude session that logs in to the paper
account (a preflight, a paper order test) takes the session over from the running service
(`compete`), and the service takes it back at its next keepalive: each breaks the other's work
mid-order. The service lock only guards processes on this machine. So before such a session:

```
sudo systemctl stop obliskiq.service
```

and tell the session the bot is paused. Start the service again when the session is done.

## From the order test to the reserve on paper (owner, on the machine)

One list, in order: the paper order test, the execution test, the history the reserve's trend
brake reads, the reserve's supervised paper cycle, then `serve` under the supervisor for the ten
shadow days that open paper (MASTER_PLAN §5.19, L1). The ROADMAP's live verification queue calls
part A "T1 (the paper order test)" and part D "the core's live paper cycle".

Rules for every step:

- The service is stopped (`sudo systemctl stop obliskiq.service`) until part E, and no Claude session
  is logged in to the paper username.
- `preflight`, `collect`, `run-cycle` and `reconcile` each log in once: leave ten minutes between
  the starts of two of them. A locked username or a refused password ends the day's logins.
- Keep each command's printed report and its log (JSON lines on stderr) together. Reports mask
  the account id; before pasting anything else, replace it with `DU*******`, and paste no
  balance beyond what a report prints.
- A step that does not match its expected output is pasted as it is. Do not repeat it, and do
  not go on to the next part.

### A. The paper order test, inside both order windows

On a day Xetra and the NYSE are both open, between 16:00 and 17:15 Madrid time: the NYSE's order
window opens 30 minutes after its open and Xetra's closes 15 minutes before its close
(`calendars.order_offsets`).

1. `uv run obliskiq mode set paper --reason "T1 paper order test"` prints the change to `paper`.
2. `uv run obliskiq preflight --paper-order-test`. Expect `Every step passed.` under these lines:
   - `mode: paper`;
   - `reconciliation: green`: the test reconciles before it places, because an order that adds
     risk needs a green reconciliation at most 15 minutes old
     (`execution.reconcile.max_age_seconds`). Any other status stops the test with its findings;
   - EXV1 (Xetra, euros): `identity`, `algos`, `quote`, `whatif`, `pre-trade: cleared`,
     `place: placed` with the ids of IBKR's replies, `cOID: listed as order_ref`, `status`, and
     `cancel: … then Cancelled`;
   - FCX (NYSE, dollars): `identity`, `algos`, `quote`, `whatif`, then
     `pre-trade: refused by the cash check, as expected` (the account holds no dollars);
   - `live orders: the `snapshot` flag of this session's first reads: <first>, then true`. The
     first is the pre-read's flag (`absent` on 2026-10-21); the second must be `true`, or the
     reconciliation is `incomplete` and nothing was placed.

   Paste the whole report, and from the log the two lines `live orders pre-read` and
   `live orders, the read after the pre-read` with their `snapshot` values.
3. `uv run obliskiq mode set shadow --reason "T1 paper order test done"`.
4. The Java 21 and 25 side runs of SESSION_PROMPTS §A.5 item 6, each ten minutes after the
   previous login: a second day adds those versions to the Gateway's list. Paste each masked
   report with its `java -version`.

### B. The execution test

The same day or a later one, inside the NYSE's order window (16:00 to 21:45 Madrid time). It
converts 100 euros into dollars, buys FCX's size increment at the touch and protects it with a
stop-limit (`ibkr.preflight.execution_test`). The dollars a test buys are yours, not the managed
book's: what is left of them stays in the account until you convert it in IBKR (DECISIONS D220).

5. `uv run obliskiq mode set paper --reason "execution test"`.
6. `uv run obliskiq preflight --execution-test`. Expect `mode`, `reconciliation: green` (the
   test reconciles first, as the order test does), `FCX identity` and `(a) conversion whatif` to
   pass, then `(a) conversion: filled`, `(a) both balances`, `(c) attached orders: not probed`,
   the `(b)` lines (the buy, its fill, the stop placed and listed) and the `(d)` lines (how long
   IBKR took to show the fill in the live orders, the trades and the positions). With the dollars
   already in the account the conversion is `skipped`. After `[FAIL] (a) conversion` the test
   stops; the line quotes IBKR's own text. Paste the whole report.
7. `uv run obliskiq intents list --all --history` (no login). Paste the conversion's intent and
   its history lines: any question IBKR asked is there in its own words.
8. Ten minutes later, `uv run obliskiq reconcile run`. Expect `green`. If it is not, paste the
   findings, do not `reconcile accept`, and run it again the next trading day. Part D needs a
   green run first, because drift freezes new buys.
9. Only if step 6 reached the `(b)` lines: the next trading day, inside the NYSE's window,
   `uv run obliskiq preflight --execution-test --finish`. Expect the stop still listed after the
   restart, the sale, and the position and the stop gone. Paste the report.
10. `uv run obliskiq mode set shadow --reason "execution test done"`.

### C. What the reserve needs on the machine

The reserve runs `core.variant: D50`: two roles, world equities and cash. Its trend brake reads
the daily bars below; without them it says `untilted` and holds equities whole.

- **The market store's daily bars** (`engines/core/history.py`): 13 month-end closes of the
  equity vehicle and of the cash vehicle (`core.tilt`: 12-month momentum against the month
  before it), each the last bar at most 7 days before its month end
  (`research.simulation.max_price_age_days`). Today the vehicles are SPPW or XDWD and XEON, all
  on Xetra in euros. The collectors' backfill holds two years of bars
  (`collectors.backfill.window_years`). A vehicle in another currency would also need the ECB's
  rate series (`uv run obliskiq sources run ecb`).
- **The research store** (`orchestration/correlations.py`): each candidate's tracking of its
  role's series and the swap partners' correlation. Without it the selector ranks without
  tracking and the reserve has no swap partner.

11. `uv run obliskiq collect universe --venue XETR`, then ten minutes later
    `uv run obliskiq collect backfill --venue XETR` (read-only). Expect `universe: ok`, then
    `backfill: ok`, each ending `run: ok`. Paste both.
12. `uv run obliskiq research data load-universe` (Yahoo; no login, a few minutes). Expect
    `loaded N of N listings`. Paste that line and any listing it names as failed.
13. `uv run obliskiq universe vehicles world_equity` and `uv run obliskiq universe vehicles cash`
    (no login). Expect a number on each `tracking` and `liquidity` line where they said
    `unmeasured`, and under `swap partners of SPPW` either XDWD with its correlation or the
    reason it is not one. Paste both.
14. Optional, after New York's close: `uv run obliskiq collect daily` (every venue and step,
    read-only, up to two hours). It is the collectors' live round of the verification queue;
    paste its step lines.

### D. The reserve's paper cycle

One supervised paper cycle under a managed-capital cap of a few hundred euros, the cap this test
is allowed. Inside Xetra's order window (09:30 to 17:15 Madrid time), after a green
`reconcile run`.

15. `config/owner.yaml`: `capital: {mode: cap, cap_base: "800"}`; `uv run obliskiq config
    validate` passes.
16. `uv run obliskiq mode set paper --reason "reserve paper cycle"`.
17. `uv run obliskiq run-cycle --mode paper --dry-run`: the plan, nothing written or sent.
    It shows `variant D50: start`, then each role with its fund, its target and why. No role
    says `IBKR did not confirm`; a role that does needs its fund pinned first (the checklist's
    step 5). Under an 800-euro cap the minimum trade is 50 euros, so the plan buys
    only the roles whose target is worth at least that and at least one unit, and says why for
    each of the others. Paste the plan.
18. Ten minutes later, `uv run obliskiq run-cycle --mode paper`: the buys, in euros, so no
    conversion comes first. Paste the output.
19. Ten minutes later, `uv run obliskiq run-cycle --mode paper` again: it reprices or fills,
    registers the holdings to the core and reconciles. Paste the output.
20. `uv run obliskiq status`, `uv run obliskiq holdings list`, `uv run obliskiq intents list
    --all --history`, and ten minutes later `uv run obliskiq reconcile run`. Expect
    `reconciliation: green`, the holdings owned by `core`, and each intent `filled` or still
    working. Paste all four.
21. With Telegram set, `uv run obliskiq serve` until the digest, then stop it with Ctrl-C. The
    digest comes half an hour after New York's close: 22:30 Madrid time, or 21:30 while New York
    is on summer time and Madrid is not. Without Telegram the digest is in the log. Paste the
    digest.
22. `uv run obliskiq mode set shadow --reason "reserve paper cycle done"`.
23. Paste parts A to D into a short session: *"Record T1's order test, the execution test and
    the core's live paper cycle per SESSION_PROMPTS §A.5."*

### E. `serve` under the supervisor, and the ten shadow days

24. `uv run obliskiq mode show` says `shadow`. Deploy the units (`docs/DEPLOY.md` §5, and §11
    for the data of the T1 setup).
25. Each trading day, for ten in a row, after the digest:
    - `uv run obliskiq status`: `mode shadow · kill switch off`; the heartbeat under ten minutes
      old, not `STALE`, `ok`; `reconciliation: green`; `open intents: 0`; `open alerts: 0`; no
      run marked `!`.
    - The digest's subject says `nothing needs attention`.
    - `sudo journalctl -u obliskiq.service --since yesterday | grep reauthenticat`: one
      `reauthenticated` after IBKR's daily reset, and no `reauthentication_failed`.

    A day that fails any line starts the count again: L1 asks for ten consecutive trading days
    with no unhandled error, a clean reconciliation, no stuck intent and every daily reset
    logged in again unattended. Keep each day's `status` output.
26. After the tenth clean day, "Move to paper" above: `serve` then runs the reserve on paper.
    Paste the ten `status` outputs into the session that records the promotion.

### F. One product bought and sold back (paper)

Shows each kind of product the bot trades goes through the whole order path, without touching
the idea ledger. Service stopped, mode `paper`, the last `reconcile run` green, inside the product's market hours.
It pays its commissions from the managed book, and the currency it buys for the trade stays in the account.

- `uv run obliskiq preflight --round-trip CONID` buys one unit of a product listed in
  `ibkr.preflight.round_trip.conids` at the touch and sells it straight back.
- `uv run obliskiq preflight --round-trip CONID --option call` (or `put`) does the same with one
  long option on a conid of `round_trip.option_underlyings`: the first expiry 20 to 75 days out,
  at the strike nearest spot.

Expect `Every step passed.` It needs a quote `execution.paper_quote_policy` accepts before it buys;
on a fresh delayed one the sale's limit is the lowest the collar allows. Its intents carry the
reason `round-trip test`. A sale that does not fill is cancelled and the unit stays held; sell it
with the next run or in the portal.

**Shares in pence.** Until the bot has bought and sold one there on paper, it asks IBKR to buy no share quoted in
pence (London) or agorot (Tel Aviv). Run `--round-trip 140148322` (Vodafone, 9:30 to 17:15 Madrid) and
`--round-trip 160213127` (Teva, about 9:30 to 16:00 Madrid, less on a Friday). Then compare each trade in the portal
with the quote of that minute: one share of Vodafone costs about a pound, not 100 and not 0.01. If the price, the cash
and the commission agree, write in `config/owner.yaml`, for the currency that passed:

```yaml
execution:
  pricing:
    confirmed_fractions: [GBP, ILS]
```

The step fails by itself, with nothing bought, when IBKR's preview values the order in another unit (`price_unit`).

## Session 9's capability probe (owner, on the machine)

Reads what the Web API can do per asset class and venue on the paper account: a search, a
snapshot, the contract rules, the algos and a whatif preview per check. Nothing is placed: the
preview is the only order endpoint it calls, and the paper guard refuses it on an account without
the paper prefix. A preview needs a bid, so run it while Europe and New York are both open (15:30
to 17:30 Madrid time); ASX's check reports no bid then and is read in its own session.

1. The bot paused (see "Before a Claude session with live IBKR checks").
2. `uv run obliskiq universe capabilities`: the readings recorded today, and which venues the
   vehicle selector may propose.
3. `uv run obliskiq universe capabilities --probe`: one block per check, with the account masked.
4. `uv run obliskiq universe vehicles world_equity` (and any other role): the ranking as the
   recorded capabilities stand.
5. Paste the masked output into a short session: *"Record Session 9's capability probe per
   SESSION_PROMPTS §A.5."* The readings enter `config/defaults/capabilities.yaml` and
   `docs/knowledge/ibkr-capabilities.md` by a reviewed change; the probe writes nothing itself.

## Session 10's sources (owner, on the machine)

Reads the sources besides IBKR once by hand, so their first state is known before `serve` runs
them on schedule. No broker session is opened; it can run beside the service.

1. `uv run obliskiq sources list`: every source, its consumers, how its rows are dated, and the
   condition a declared one waits for.
2. `uv run obliskiq sources run all`: each built source once (a few minutes; GDELT paces itself).
   Then `uv run obliskiq sources health`: every source `ok`, or the reason it is not.
3. `uv run obliskiq sources catalysts`: the central-bank and release dates ahead, with the
   earnings dates labelled research-grade.
4. With `GEMINI_API_KEY` set: `uv run obliskiq llm extract` once, then `uv run obliskiq llm
   status` (the items waiting, the month's spend against `config/llm.yaml`'s budget, the prompt
   hash H7 is bound to, the analyst's segment). `uv run obliskiq compute all`, then `uv run
   obliskiq llm facts` prints the analyst's fact sheet and `uv run obliskiq llm analyst` runs it
   once: its drafts become candidate theses (`obliskiq idea list`), its opinions show in `obliskiq
   idea show`. The service runs both each night, 6 h 15 min and 6 h 30 min after New
   York's close (about 04:15 and 04:30 in Madrid), once the night's data is in.
5. Paste the masked output of steps 2 and 4 into a short session: *"Record Session 10's source
   runs per SESSION_PROMPTS §A.5."* GDELT and the first extraction close their VERIFY-LIVE rows.
