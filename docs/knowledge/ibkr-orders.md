# IBKR Client Portal Web API — orders

The order endpoints as IBKR documents them and as ibind implements them. No order has been
placed through ObliskIQ yet: T1's paper order test (2026-10-20) stopped before its first order
(docs/knowledge/ibkr.md, "T1"). Every line is `[DOC <date>]` (IBKR's reference) or
`[ibind 0.2.2]` (read in its source), and every shape the code relies on is
`VERIFY-LIVE(paper order test)` until the paper order test and Session 5's execution test run on
the machine. Tags as in `README.md`.

## Sources

- IBKR Web API reference, `.md` form of each page, fetched 2026-10-13:
  `endpoints/orders/{place-order, place-order-reply-confirmation, preview-order-what-if-order,
  modify-order, cancel-order, suppress-messages, suppressible-message-ids, order-error-details,
  cash-quantity-orders-in-the-web-api, respond-to-a-server-prompt}` and
  `endpoints/order-monitoring/{live-orders, order-status, order-status-value, trades}` under
  <https://www.interactivebrokers.com/docs/web-api/v1/>.
- Read 2026-10-20 for Session 5: the place-order reference's field list (`cOID`, `parentId`,
  `isCcyConv`, `fxQty`), the whatif page, IBKR's order-types page for stop-limit orders, and
  IBKR Campus's tutorial "How to Code a Currency Conversion Order in the Web API" (published
  2021-10-08, modified 2025-02-12).
- ibind 0.2.2 (Voyz/ibind, Apache-2.0): `ibind/client/ibkr_client_mixins/order_mixin.py` and
  `ibind/client/ibkr_utils.py` (`QuestionType`, the message-id map, `handle_questions`,
  `OrderRequest` and its field mapping). Read as a reference, never a dependency.

## Endpoints

| Call | Endpoint | Body / query | Answer |
|---|---|---|---|
| Place | `POST /iserver/account/{accountId}/orders` | `{"orders": [order]}` | `[{"order_id", "order_status", "encrypt_message"}]`, or a warning, or `{"error"}` (HTTP 200) |
| Reply | `POST /iserver/reply/{replyId}` | `{"confirmed": true\|false}` | as Place; may carry a further warning |
| Preview | `POST /iserver/account/{accountId}/orders/whatif` | as Place | `amount`, `equity`, `initial`, `maintenance`, `position` blocks, `warn`, `error` |
| Modify | `POST /iserver/account/{accountId}/order/{orderId}` | one order (not wrapped), mirroring the original | as Place |
| Cancel | `DELETE /iserver/account/{accountId}/order/{orderId}` | — | `{"msg", "order_id", "conid", "account"}` or `{"error"}` |
| Live orders | `GET /iserver/account/orders` | `filters`, `force` | `{"orders": [...], "snapshot": bool}` |
| Status | `GET /iserver/account/order/status/{orderId}` | — | one order's state |
| Trades | `GET /iserver/account/trades` | `days` (at most 7) | list of executions |
| Reset suppressed | `POST /iserver/questions/suppress/reset` | — | — |

[DOC 2026-10-13] [ibind 0.2.2]

- **Pacing.** `/iserver/account/orders`, `/iserver/account/trades` and
  `/iserver/account/pnl/partitioned` are paced at one request per 5 s (docs/knowledge/ibkr.md,
  "Pacing"); each has its own rate group at one per 6 s (`config/defaults/ibkr.yaml`). The
  placement path (`/iserver/account/{id}/orders`) has no endpoint limit of its own and is
  paced by the global window. [DOC 2026-10-12]
- **Preconditions.** `/iserver/accounts` before modify and cancel; a `/iserver/marketdata/
  snapshot` of the instrument before a whatif. [DOC 2026-10-13]

## The order body

Fields ObliskIQ sends (`ibkr/orders.py: order_body`), from the reference and ibind's mapping
[DOC 2026-10-13] [ibind 0.2.2]:

- `acctId`, `cOID`, `side` (`BUY`/`SELL`), `tif` (`DAY`, `GTC`, `IOC`; `OPG` is never sent: no
  auction orders), `outsideRTH: false`.
- `conid`, or `conidex` (`"<conid>@<exchange>"`) to route to one venue. ibind refuses both in
  one order; the reference's example carries both. ObliskIQ sends `conid` for `SMART` and
  `conidex` otherwise. VERIFY-LIVE(routing by conidex).
- `orderType`: only `LMT` and `STOP_LIMIT` are ever built. IBKR's order-types page gives the
  Web API's stop-limit as `STP LMT` [DOC 2026-10-20]; ibind and the reference's modify example
  use `STOP_LIMIT`. VERIFY-LIVE(stop-limit orderType spelling). A stop-limit carries `price` (the
  limit) and `auxPrice` (the stop). An IBKR algo is `LMT` with `strategy` and
  `strategyParameters` (from `/iserver/contract/{conid}/algos`), capped by `price`. The
  reference also lists `MKT`, `STP`, `MIDPRICE`, `TRAIL`, `TRAILLMT`; none can be expressed.
- Size: `quantity`, or `cashQty` (money; stocks, forex and crypto only; a stock order rounds
  down to whole shares and is rejected below one share; stocks accept `cashQty` since
  2026-03-27).
- **Fractions of a share: not through this API** [DOC 2026-12-24]. IBKR's FAQ "Is fractional
  trading available for the API?" says it is supported over FIX/CTCI "but not via API at this
  time"; the Web API's changelog says the Gateway was updated "to correctly block LITE account and
  Fractional order submissions" from 2026-10-30; `cashQty` rounds a share order down to whole
  shares. So no order with a fractional quantity can be placed, and with no fractional position a
  resting stop on one does not arise. IBKR's own apps trade fractions of over 10,500 US shares and
  ETFs and of eligible Canadian and European ones. ObliskIQ sends whole shares only; nothing is built for fractions.
- **Currency conversion:** an ordinary limit order on the spot pair, in `quantity`. IBKR's own
  flag for it is refused. See "Currency conversion" below.
- `manualIndicator` and `extOperator` are required for futures and futures options only (CME
  Rule 536-B); ObliskIQ never trades either and sends neither.

## The cOID

- `cOID` is "an arbitrary string" the client chooses; live orders and trades return it as
  `order_ref`; the order-status endpoint does not return it. [DOC 2026-10-13]
- A cOID already used is refused with `Order couldn't be submitted: Local order ID=… is already
  registered` — the text ibind matches. [ibind 0.2.2] The place-order reference says a cOID
  must be unique for 24 hours [DOC 2026-10-20]. VERIFY-LIVE(duplicate cOID refusal and its
  window).
- No maximum length is documented. ObliskIQ sends the 36-character uuid7 and keeps a
  deterministic short form ready (`execution.orders.coid_max_length`).
  VERIFY-LIVE(cOID length).

## Currency conversion

**What ObliskIQ sends** (`ibkr/orders.py`, DECISIONS D237): an ordinary `LMT` order on the spot pair
(`conid` 12087792 is EUR.USD, `secType` `CASH`), `quantity` in whole units of the pair's base, routed
`SMART`, `tif` `DAY`, its limit inside the pair's collar. Buying the pair sells its quote currency for
its base; selling it sells the base for the quote. Seen on paper [OBS 2026-12-28 CP paper], 100 EUR
each way, limits 0.2 % through the quote:

- Both filled at once, a SELL at 1.06805 and a BUY at 1.06820. The trade's `size` is in the base and
  its `price` is the rate; `exchange` is `IDEALPRO`.
- The acceptance carries `order_id`, `order_status` `PreSubmitted` and, below EUR 20,000,
  `warning_message` `"399"` with the odd-lot text: a notice, not a question to confirm.
- Live orders list it with `secType` `CASH`, `orderType` `Limit`, sizes in the base, and
  `timeInForce` `CLOSE` for a `DAY` order.
- Only the two currencies' cash moved (SELL: EUR -101.85, USD +106.81). The commission is reported in
  the quote currency (2.00) and taken from the account's base (1.85 EUR).
- The positions read held no row for the pair about 3 s after each fill. The trade's own `position`
  field (`-100`, then `0`) counts the pair's trades and is no holding.
- The whatif takes the same order (112.35 USD, commission 1.78 EUR for 100 EUR) [CP ✓ 2026-10-20].
- The rules give `sizeIncrement` 1000 and `defaultSize` 20000, yet 5, 100 and 871 filled; the tick is
  0.00001; `cqtTypes` (cash-quantity order types) is empty.
- **Refused** with `FX trade would expose account to currency leverage` when the cash does not cover the
  order [OBS 2026-12-24 CP paper]. Users of wertpapier-forum.de report the same on real
  accounts of IBKR Ireland's retail clients, who may convert only the cash they hold (read through a
  search result). VERIFY-LIVE(a conversion on the live account).
- **Which pairs fill** at EUR 100 to 7,700, limits 0.2 to 0.5 % through the quote [OBS 2026-12-23 to
  12-28 CP paper]. A conversion unfilled after `execution.currency.intent_ttl_minutes` is cancelled.

| Pair | Seen |
|---|---|
| EUR.USD, GBP, CHF, JPY, CAD, HKD | both ways, in under 4 s |
| EUR.AUD, SGD, ILS | both ways, in up to 20 s |
| EUR.NZD | both ways at 100 and 1,000, in up to 11 s |
| EUR.MXN | both ways at 100 and 1,000, in 10 to 33 s; on 24 December 100 not in 47 s |
| EUR.CZK, PLN | both ways at about 100, in up to 38 s; no venue of ours trades in them |
| EUR.NOK | not at 100; both ways at 1,000, in about 50 s and with one try in three left unfilled |
| EUR.CNH, DKK | never, in four and six tries at 18 to 1,000, 0.5 % through the quote included |
| EUR.SEK | 9 filled, 100 did not |

- An order far through a live quote may still rest `Submitted`; a wider limit did not help DKK or CNH.
  Whether that is the paper simulator or how IBKR routes odd lots is not known. EUR.SEK and EUR.DKK are
  listed all the same (DECISIONS D250): one that does not fill expires, costs nothing, and its buy waits.

- **No pair:** TWD, INR and BRL are in neither the euro's nor the dollar's list
  (`/iserver/currency/pairs`). KRW is listed, and a Korean purchase answered `Not allowed to open
  position in KRW` [OBS 2026-12-24 CP paper].
- **The commission's figure is in the pair's quote currency** and is about USD 2.00: JPY 325.98, HKD
  15.69, ILS 6.68, CHF 1.73, GBP 1.57 [OBS 2026-12-28 CP paper]. The euros pay it.
- **Without a conversion first, the paper account lends.** It is `INDIVIDUAL`, `STKNOPT`; its purchases
  of 24 December left TWD, KRW, INR and CNH below zero, and four days later they still were [OBS
  2026-12-28 CP paper]. Overnight to the 29th IBKR swept leftovers of up to about EUR 1 a currency, and
  INR -12.79 and SAR -0.07, but not TWD or KRW [OBS 2026-12-29 CP paper]. So IBKR's own conversion (docs/knowledge/costs.md, "AutoFX") cannot be
  tried there. TWD went from -15,505 to -12,355 with no trade of ours; why is not known.

**IBKR's own flag is refused.** The documents describe `isCcyConv: true` with `fxQty`, the amount
converted **from**: the page "Forex Cash Quantity Order" (added 2026-11-20) sends `price`, `side`,
`tif`, `fxQty` and `isCcyConv`; the place-order reference says `fxQty` goes "instead of quantity"; the
2025 tutorial sends `MKT` [DOC 2026-12-28]. On paper:

| Date | Sent with `isCcyConv` | Answer |
|---|---|---|
| 2026-10-20 | `fxQty` | question `o10164`, declined; left `Inactive`, its cancel refused |
| 2026-11-30, 12-01 | `fxQty` | `Order couldn't be submitted` |
| 2026-12-01, 12-07 | `fxQty` and `quantity` | filled: SELL 100 and 2,500, BUY 3,044 (after `o2137`) |
| from 2026-12-23 | `fxQty` and `quantity`, 16 pairs, both sides | `Order couldn't be submitted` |
| 2026-12-28 | `fxQty` alone; `quantity` alone; with and without `cOID`, `outsideRTH`; `DAY`, `IOC` | the same |

The refusal is HTTP 200 with `{"error": "Order couldn't be submitted"}`: no id, no question, nothing
listed. The whatif of a flagged order answers HTTP 503. `MKT` was not tried: ObliskIQ never sends it.
Why it stopped working is not known.

IBKR's spot-currency commissions (fixed, Tier I): 0.20 basis point of the trade value, at least USD
2.00 an order, charged in the base currency; a modified order counts as a cancellation and a
replacement for the minimum (docs/knowledge/costs.md).

## Lots

The rules' `sizeIncrement` is the exchange's lot in Tokyo (7203: 100) and Hong Kong (HSBC 400, the
fund 2800 500) and in Singapore (DBS says 10: shares above SGD 10 went from lots of 100 to 10 on
2026-10-05; its `defaultSize` still says 100). Elsewhere it does
not bind: Petrobras says 100 and one share was accepted, the currency pairs say 1000 and 5 filled
[OBS 2026-12-28 CP paper]. HKEX publishes the lot of every share, HSBC's 400 among them
(docs/knowledge/emerging-lines.md), and so does SGX, DBS's 10 among them (docs/knowledge/research-sources.md).

## Prices in a hundredth of the currency

London quotes many shares in pence and Tel Aviv in agorot. IBKR uses both units, by the call
[OBS 2026-12-24 CP paper, read 2026-12-28]:

| Read or sent | VOD | TEVA |
|---|---|---|
| `priceMagnifier` in the contract's rules | 100 | 100 |
| Snapshot's bid and ask, the order's limit, the order status's `average_price` | 127.40 (pence) | 13,350 (agorot) |
| The trade's `price` and `net_amount`, the cash that moves | 1.274 (GBP) | 133.50 (ILS) |
| The rules' `increment` | 0.0001 (GBP) | 0.1 (ILS) |

**The price increments are in the currency**, edges and steps alike, though the limit they bind is in the
fraction. IBKR's own gateway tells: on 2026-12-01 it took limits on Diageo (rule 1918) of 1800.0, 1800.5, 1999.5 and
2001.0 pence and refused 1800.2, 1800.3, 2000.4 and 2000.5 with error 110, which fits steps of 0.005 from GBP 10 and
0.01 from GBP 20 and no reading in pence [rust-ibapi's wire-facts, its pull request 1417; TWS API, paper]. Below
GBP 10 both readings give the same steps, so Vodafone cannot tell them apart. Teva agrees: its quotes of 24 December
stood 10 agorot apart, 0.1 ILS. The Client Portal route's own table is not seen whole:
VERIFY-LIVE(the price increments of a share in pence).

An instrument quoted in its own currency has no magnifier (IGLN, in USD; and London lists shares in pounds,
euros and dollars too), so the exchange does not tell the unit: the contract does.

The daily history is another matter. On the owner's connector VOD's daily bars come in pounds while its
snapshot is in pence, and TEVA's in shekels [MCP ✓ 2027-01-01]. What the Client Portal route serves is not
seen: VERIFY-LIVE(the unit of London's and Tel Aviv's bars on this route). Nor is the unit of the whatif's
`amount`, or of a position's `mktPrice` and `mktValue`, for such a share.

What ObliskIQ does (`ibkr/units.py`, DECISIONS D250): it reads the magnifier in the rules of every contract in
a currency of `ibkr.price_units.fractions`, divides the quote, takes the increments as they come, multiplies the
limit as the order is built, and sends nothing for a contract whose magnifier it could not read or is not the one declared. The unit
of the daily bars is measured against a quote, never assumed; between the two it refuses. `BrokerOrder.average_price`
stays as IBKR states it, in its own unit: nothing prices with it, trades do.

## Attached orders

[DOC 2026-10-20] `parentId` goes on the child of a bracket and must equal the parent's cOID; the
whatif endpoint "also supports bracket orders". How IBKR lists a child before its parent fills,
reports it and cancels it is not documented. ObliskIQ does not send attached orders (DECISIONS
D99). VERIFY-LIVE(a whatif of an entry with a child stop-limit).

## Protective stops (Session 5)

A protective stop is a `STOP_LIMIT` sell, `tif` `GTC` (DECISIONS D99). Live orders list "the
account's orders of the day"; whether a GTC order placed in an earlier session is listed, and
whether its status is readable by id (the status endpoint answers 503 for an order with no
cached information), is not documented. The heartbeat reads an unlisted stop's status after the
grace period and counts one it cannot read as missing. VERIFY-LIVE(a GTC stop in a later
session's live orders and status).

**A split cancels it.** "If a corporate action on a security results in a stock split (forward or reverse),
exchange for shares, or distribution of shares", its GTC orders are cancelled (IBKR's page on the
good-till-cancelled time in force, <https://investors.interactivebrokers.com/en/index.php?f=588>, read
through a search result: the page itself answered 403). The position has no stop from then until the bot
places one on the new shares; one that is still resting is cancelled first (DECISIONS D233).
VERIFY-LIVE(a protective stop on the morning of a split). [DOC 2026-12-25]

## Outside the regular session

- **A stop does not trigger there.** IBKR's "Stock Stop Order Disclosure" (IBKR Ireland, document 4783,
  updated 2021-01-20, as served by the broker Lynx): a simulated stop or stop-limit on a US share is triggered
  only while its primary exchange is open, in regular hours (9:30 to 16:00 in New York), with a valid bid and
  ask, by a last sale at or through the stop that is inside the consolidated quote or at most 0.5 % outside it,
  unless the customer asks otherwise. No execution is guaranteed. [DOC 2026-12-25]
- **On paper, one US share, SMART:** a limit with `outsideRTH: true` was placed, modified and cancelled outside
  hours; buys before the open never filled and a sale after the close filled in 90 s; market orders were
  refused; a stop-limit was accepted and did not trigger, with or without the flag, on quotes that did not
  move. [OBS 2026-12-24 CP paper]
- **What it costs.** The average quoted spread of very liquid US shares is 58.1 basis points after the close
  against 8.4 in the session; at an earnings announcement it goes from 5 to 60, and to 30 after 10 to 20 minutes.
  Prices adjust within seconds, and trading after the news at real spreads, or 5 to 10 s late, has earned nothing
  significant since 2016 (Christensen, Timmermann and Veliyev, arXiv 2601.08962). [DOC 2026-12-25]
- **A modified order counts as a new one** for the commission minimum on some venues, and so does one that
  rests overnight (IBKR's commissions page, read through a search result: the page itself answered 403). A
  reprice after a partial fill may pay the minimum again. [DOC 2026-12-25]
- ObliskIQ sends nothing outside the session (`outsideRTH: false`; DECISIONS D228).

## Warnings and replies

- A placement, modify or reply may answer with a warning:
  `[{"id": "<replyId>", "message": ["…"], "isSuppressed": false, "messageIds": ["o163"]}]`.
  The reference calls `messageIds` "internal use only"; ibind matches the message text instead.
  ObliskIQ decides by id and declines a warning that carries none. [DOC 2026-10-13]
- A warning must be answered **before any other request**: another order or request
  invalidates it, and confirming it afterwards times out with HTTP 503. After one confirmation
  further warnings may follow. `confirmed: false` declines and discards the order.
  [DOC 2026-10-13] [ibind 0.2.2] So ObliskIQ places one order at a time and decides from what
  the clearance recorded, reading nothing while a warning is open. Its own keepalive (`/tickle`)
  and the kill switch's sweep run beside a placement and could still invalidate a warning; the
  confirmation then fails and the outcome is reported as unknown. VERIFY-LIVE(whether a tickle
  invalidates an open warning).
- Suppression (`/iserver/questions/suppress`) accepts a warning automatically for every later
  order. ObliskIQ never suppresses; `OrderClient.reset_suppressed()` re-enables any a user
  suppressed, so no warning bypasses the reply policy. [DOC 2026-10-13]

### Message ids and the policy

From IBKR's suppressible-id list [DOC 2026-10-13]; the policy is `execution.reply_policy`.

| Id | Warning | Policy |
|---|---|---|
| `o163` | price exceeds the percentage constraint (3 %) | confirmed for a stop-limit only: drawn by a protective stop resting below the market [CP ✓ 2026-12-01] |
| `o354` | no market data | confirmed only under the quote policy and the collar (`execution/replies.py`) |
| `o382` | exceeds the tick size limit | declined |
| `o383` | size exceeds the size limit | declined |
| `o403` | will most likely trigger and fill immediately | declined |
| `o451` | value exceeds the total value limit | declined |
| `o2136` | mixed allocation | declined |
| `o2137` | closing quantity greater than the current position | confirmed for a conversion only: a BUY of EUR.USD larger than an earlier sell [CP ✓ 2026-12-07] |
| `o2165` | no fractions outside regular hours | declined |
| `o10082` | called bond | declined |
| `o10138` | size modification limit | declined |
| `o10151`, `o10152`, `o10288` | market, stop (market) and crypto market order risks | declined (never sent) |
| `o10153` | mandatory cap price | confirmed for any order |
| `o10164`, `o10223` | cash-quantity notices | confirmed for cash-quantity orders |
| `o10331` | stop order risks | confirmed for stop-limit orders |
| `o10332`–`o10335` | crypto, exercise, omnibus, rapid entry | declined |
| `o10336` | limited liquidity ("Confirm that you understand the risks of trading illiquid securities") | confirmed: every order is limit-capped [CP ✓ 2026-12-01, XUTD and TIUP] |
| `p6`, `p12` | multiple accounts; "Use the Price Management Algo?" | declined |
| `o0` | the stop-order warning in the reference's **modify** example | declined (unlisted) |

`o0` appears in the reference's modify example for the stop-order text that `o10331` carries
on a placement. If live modifies of a stop answer `o0`, every protective-stop modify is
declined until the policy changes. VERIFY-LIVE(warning ids on a stop-limit modify).

## Answers and errors

- **Refusals with HTTP 200:** `{"error": "We cannot accept an order at the limit price you
  selected…"}`, `Invalid order price fields`, `null time in force is not supported for this
  order`, `no sec defs returned for…` (bad conid). **HTTP 400:** malformed JSON, a field of the
  wrong type, an invalid side, an unknown order type, no conid. **HTTP 500:** invalid request
  content. [DOC 2026-10-13]
- ObliskIQ sends each write once and classifies what came back: not processed (circuit open,
  the transport could not sign, 401, 429), refused (an error body, 400, 403), or **unknown** (a
  5xx, a transport failure mid-flight, a body that is not JSON) — the order may exist, and the
  cOID is looked up before anything else (DECISIONS D47).

## Live orders, status and trades

- **Live orders** list the account's orders of the day (cancelled, filled, working), at most
  1000. `snapshot: true` marks a complete list; ibind notes the endpoint "requires a
  pre-flight request", and `force=true` clears IBKR's cache and returns an empty list for that
  call. The first answer after a login carried no `snapshot: true` [CP ✓ 2026-10-21,
  docs/knowledge/ibkr.md]. ObliskIQ reads the list once per brokerage session before the read
  that counts and treats a list without `snapshot: true` as incomplete: an absent cOID proves
  nothing, and the placement is refused. VERIFY-LIVE(the read after the pre-read carries
  `snapshot: true`; whether a re-armed session's first read lacks it too). Fields read:
  `orderId`, `order_ref`, `conid`, `side`, `secType` (`CASH` for a conversion), `orderType`,
  `status`, `totalSize`, `filledQuantity`, `remainingQuantity`, `avgPrice`, `timeInForce`.
  VERIFY-LIVE(live-orders shape, snapshot flag on the first call of a session).
  [DOC 2026-10-13] [ibind 0.2.2]
- **Order status** answers 503 for an order cancelled or filled before the session with no
  cached information; its side is `B`/`S`; it carries no cOID. [DOC 2026-10-13]
- **Trades**: the current day and six before it (`days` ≤ 7); `side` `B`/`S` (the reference
  also says "Buy or Sell"), `size` a number, `price` and `commission` text, `trade_time_r`
  epoch milliseconds, `order_ref` the cOID. [DOC 2026-10-13]
- **Status values** and how ObliskIQ reads them (`execution/boundary.py: state_for`):
  `PendingSubmit`, `PreSubmitted`, `Submitted`, `PendingCancel`, `PreCancelled`,
  `WarnState` → still working (an execution can still arrive while a cancel is pending);
  `Filled` → filled; `Cancelled` and `Inactive` → cancelled ("could occur unexpectedly when the
  destination has rejected your order"; `Inactive`: "rejected or canceled"). Any other status
  is read as working. A declined warning left a stop listed `Inactive`, and its cancel was
  refused [CP ✓ 2026-12-01]; the T1 conversion stayed `Inactive` unfilled likewise.
  [DOC 2026-10-13]

## Preview (whatif)

`amount.amount` (`"1,977.60 USD (10 Shares)"`), `amount.commission`, `amount.total`, and
`{current, change, after}` for `equity`, `initial` and `maintenance` margin and `position`, as
display strings with thousands separators; `warn` like `"21/You are trying to submit an order
without having market data…"` (a numeric code, a slash, the text); `error` or null. Whatif is
affected by message suppression. [DOC 2026-10-13]

A commission it cannot say exactly is a range, and `total` is then the amount plus the middle of it, after
a "~". A buy of 100 SAN at 10.70: `"1,070 EUR (100 Shares)"`, `"3.00 ... 5.14 EUR"`, `"~ 1,074.07 EUR"`. Of 1 TPSA
at 237.00: `"237 EUR (1 Shares)"`, `"3.00 ... 3.75 EUR"`, `"~ 240.38 EUR"`. The sale of 100 SAN at 10.60 has none:
`"3 EUR"`, `"1,066.80 EUR"`. The width is the transaction tax where there is one (0.2 % of SAN's value, 0.4 % of
TTE's); TPSA, an Irish fund, pays none, and its 0.75 EUR is not explained. SMART routing.
[CP ✓ 2026-12-28, paper]

## Cancel

`{"msg": "Request was submitted", "order_id", "conid", "account"}`; `conid` is `-1` for an order
cancelled at once; an unknown order answers `{"error": "OrderID 1 doesn't exist"}`. `orderId` `-1`
cancels **every** open order — ObliskIQ sends only all-digit ids, so never `-1`. What a cancel of an
order that has just filled answers is not documented; ObliskIQ reads the order's status after every
cancel. VERIFY-LIVE(cancel of a filled order). [DOC 2026-10-13]

## What the pre-trade gate relies on (Session 4a)

Nothing below was executed through ObliskIQ: the paper Gateway login does not complete from a
cloud container (docs/knowledge/ibkr.md), so the paper order test (`obliskiq preflight
--paper-order-test`) waits for the deployment machine. VERIFY-LIVE(paper order test).

- **Ledger.** Each currency row carries `exchangerate`, the value of one unit in the base currency
  (the base row's is 1; USD 0.8612968 in a EUR account) [CP ✓ 2026-09-10, docs/knowledge/ibkr.md].
  The gate converts notional and the cash floor with it, and refuses a currency without one.
- **Whatif amounts** are display strings naming their currency after the number
  (`"1,977.60 USD (10 Shares)"`) [DOC 2026-10-13]; the gate refuses a whatif whose cost is in
  another currency than the order's. Whether a whatif registers its cOID is not documented; the
  gate previews with a cOID of its own. VERIFY-LIVE(whatif cOID), VERIFY-LIVE(whatif margin fields
  on a paper margin account: a cash-funded buy may still report an initial-margin change).
- **Positions after a fill.** IBKR's portfolio is a cache; how long it lags a fill is not
  documented. The gate takes the lower of the broker's read and the store's (the read before the
  fill, less the fill). VERIFY-LIVE(position lag after a fill).
- **Trades versus live orders.** A working sell whose `filledQuantity` exceeds the trades recorded
  under its cOID refuses further sells of the instrument. VERIFY-LIVE(trades lag behind live
  orders).
- **A modify and a cancel in the live orders.** The exit coordinator cuts a protective stop (a
  modify, or a cancel) and clears the exit on the next live-orders read; it counts the stop at the
  larger of what the broker lists and what the modify asked. VERIFY-LIVE(live orders show a modify
  or a cancel at once).
- **Zero positions.** A position closed during the day may be listed at zero; flatten skips it.
  VERIFY-LIVE(zero rows in the positions read).

## Round trips on delayed quotes (paper, 2026-12-07)

- FCX, 17:13 UTC, quote delayed 1200 s (ask 52.70): the buy at 52.70 was placed (`o354`
  confirmed) and stayed `Submitted` through the window; cancelled. [CP ✓ 2026-12-07]
- SPY 2026-12-31 722 call and 721 put, 17:26 and 17:36 UTC, delayed 1200 s: a buy at the delayed
  ask drew `o163` (3 % percentage constraint) and was declined: IBKR's live price was more than
  3 % from the delayed one. Options do not trade on delayed quotes in practice. [CP ✓ 2026-12-07]
- A SELL EUR.USD conversion (`fxQty` 2500, limit 1.08451) filled at 1.08655: EUR -2501.80, USD
  +2716.37, commission 2.01. The service's later BUY of EUR.USD drew `o2137` "The closing order
  quantity is greater than your current position". [CP ✓ 2026-12-07]
- That BUY EUR.USD, sent again with `o2137` confirmed (`fxQty` 3316, `quantity` 3044), filled at once:
  one trade of 3044 at 1.08705, so its size is in the base and 3,309.98 dollars left; commission
  2.01. [CP ✓ 2026-12-07, read from the machine's store on 2026-12-24]
