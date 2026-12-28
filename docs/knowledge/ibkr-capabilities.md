# IBKR capabilities through the Web API

What the broker does through the Client Portal Web API, per asset class and venue: whether a
contract is found by IBKR's contract search, quoted by a snapshot, and an order on it accepted by a
preview (`/iserver/account/{id}/orders/whatif`; nothing placed), with the order types and algos its
contract rules list and the trading permission an accepted preview shows. The readings the code
acts on are `config/defaults/capabilities.yaml` (`broker_capabilities`); the vehicle selector never
proposes a vehicle whose search, quote and order are not all verified there (DECISIONS D119).
Tags as in `README.md`; a check is verified only on the CP route.

## How a capability is read

`obliskiq universe capabilities --probe`, on the deployment machine in paper (SESSION_PROMPTS §A.5),
walks each configured check's probe instrument: contract search to the pinned conid, a snapshot
with the availability flag (6509) and the trading-permission field (7768, IBKR's field table),
the contract rules, the algos, and a preview of a limit buy of one size increment 5 % below the
bid. For an option check it first resolves one call of the underlying's nearest month at the strike
nearest its price. The preview is the only order endpoint touched, under the paper guard. Its
report prints the readings to record in the configuration and here.

## Readings

| Asset class on venue | Search | Quote | Order (whatif) | Evidence |
|---|---|---|---|---|
| stock on XNYS | ✓ | ✓ | ✓ | FCX, conid 7089: resolved, a bid read (availability unreported), a limit buy previewed at commission 1.00 USD, no warning `[CP ✓ 2026-10-21]` (T1, paper) |
| stock on XASX | ✓ | ✓ | ✓ | BHP, conid 4036812 in AUD: resolved, quote delayed (`ZB` frozen after the close), a limit buy previewed at commission 6 AUD with IBKR's warning 4, text not recorded `[CP ✓ 2026-10-21]` (T1, paper, a config copy; BHP is not in the universe) |
| stock on XAMS | ✓ | ✓ | ✓ | ASML 117589399 on AEB: `RPB`, 1 at 1191.8 previewed, 3 EUR `[CP ✓ 2026-12-28]` |
| stock on XMAD | ✓ | ✓ | ✓ | SAN 30314144 on BM: `RPB`, 1 at 10.162, 3 EUR `[CP ✓ 2026-12-28]` |
| stock on XPAR | ✓ | ✓ | ✓ | TTE 29612193 on SBF: `RPB`, 1 at 75.68, 3 EUR `[CP ✓ 2026-12-28]` |
| etf on XETR | ✓ | ✓ | ✓ | XDWD 163606916 on `IBIS2`: `RB`, 1 at 137.235, 3 EUR `[CP ✓ 2026-12-28]`; EXV1 89005163 on `IBIS` `[CP ✓ 2026-10-20, 2026-10-21]` |
| etf on XAMS | ✓ | ✓ | ✓ | EMIM 153454120 on AEB: `RPB`, 1 at 41.695, 3 EUR `[CP ✓ 2026-12-28]` |
| etf on XPAR | ✓ | ✓ | ✓ | MTB 297475417 on SBF: `RPB`, 1 at 144.23, 3 EUR `[CP ✓ 2026-12-28]` |
| etf on XSWX | ✓ | ✓ | ✓ | CSBGE7 79000241 on EBS in EUR: `RB`, 1 at 126.420, 3 EUR `[CP ✓ 2026-12-28]` |
| etf on XMIL | ✓ | ✓ | ✓ | VHVE 399364016 on BVME.ETF: delayed (`DB`), 1 at 129.74, 3, warning 4 (below) `[CP ✓ 2026-12-28]` |
| etc on XETR | ✓ | ✓ | ✓ | 4GLD 50784405 on `IBIS`: `RB`, 1 at 103.046, 3 EUR `[CP ✓ 2026-12-28]` |
| etc on XMIL | ✓ | ✓ | ✓ | SGLD 175394979 on BVME.ETF: delayed (`DB`), 1 at 307.95, 3 EUR, warning 20 (below) `[CP ✓ 2026-12-28]` |
| etf on XNYS | ✓ | ✓ | refused | SPY 756733 on ARCA: `Riv`; the preview answers HTTP 500, "No Trading Permission, Customer Ineligible", a retail client under MiFID `[CP ✓ 2026-12-28]`. Data and an option underlying under `es` |
| option on XNYS (US) | ✓ | ✓ | ✓ | SPY DEC26 736 call, conid 955256521: `ZBd`, 1 at 4.01, 0.53 USD, before the open `[CP ✓ 2026-12-28]` |
| option on XEUR (Eurex) | ✓ | ✓ | ✓ | SAN DEC26 10.5 call on EUREX, conid 948466105: `RBd`, 1 at 0.11, 1.10 EUR `[CP ✓ 2026-12-28]` |
| etf and etc on XLON | – | – | – | IWDA and IGLN: found, a last price (`DPB`) and no bid on a London holiday, so nothing was previewed `[CP ✓ 2026-12-28]` |

- **Warnings on Milan's previews.** 4: 'The "Percentage" price check as configured in the
  Precautionary Settings cannot be performed because market data is not available.' 20: 'You are
  trying to submit an order without having market data for this instrument. IB strongly recommends
  against this kind of blind trading which may result in erroneous or unexpected trades.' Both
  quotes were delayed. One unit each of VDTA, SGLD and TPSA (Amsterdam) was bought
  and sold on paper the same morning `[CP ✓ 2026-12-28]`.
- **Order types.** The contract rules list `limit`, `market`, `stop`, `stop_limit`, `mit`, `lit`,
  `trailing_stop` and `trailing_stop_limit` everywhere, all of them for a cash quantity too except
  on options. FCX and SPY add `midprice`, `relative`, `marketonclose` and `limitonclose`; the rest
  is in `capabilities.yaml`.
- **Algos.** Ten on FCX and SPY, four on the SPY option, by name in `capabilities.yaml`. The
  endpoint listed none for every European instrument (`{}` for EMIM, asked twice), yet an Adaptive
  order on DTE filled on paper that morning: an empty list is not proof that no algo works.
  `[CP ✓ 2026-12-28]`
- **Permission field 7768** came back empty for every share, ETF and ETC and `1` for both options,
  SPY's refused preview included, so it does not say whether an order is accepted
  `[CP ✓ 2026-12-28]`.
- **Trading permissions.** An accepted preview shows the account holds the venue's permission
  (`venues.yaml: trading_permission`). Held on the paper account: every venue with an accepted
  order above. Finland and Norway refused an order for lack of it `[CP ✓ 2026-12-28]`.

## IBKR's contract search through the connector (2026-10-22)

Read through IBKR's MCP connector, by ISIN or symbol, for the core's candidates
(`docs/knowledge/universe-sources.md`) `[MCP ✓ 2026-10-22]`:

- **Xetra's ETF segment is `IBIS2`.** The Xetra lines of Xtrackers (XDWD, XMME, DBXQ, X57E, DBXG,
  XUTD, XEON), State Street SPDR (SPPW), Vanguard (VFEA) and iShares' Irish funds (IWLE, IBCL, IBC5,
  IBB1) answer on `IBIS2`; German-domiciled iShares funds (EXV1 and the sector series) and
  Amundi's TIUP, UBS's UIQK and Xetra-Gold answer on `IBIS`. Both are Xetra (`ibkr_exchanges`);
  XDWD resolves on `IBIS2` on CP too `[CP ✓ 2026-12-28]`.
- **The search does not return every listing.** By ISIN or ticker it returned no Xetra line of
  iShares Core MSCI World (EUNL), Core EM IMI (IS3N), € Govt 3-7yr (SXRP), $ TIPS (IUST),
  $ Treasury 7-10yr (SXRM), Physical Gold (PPFB) or Vanguard FTSE Developed World (VGVF), all of which
  justETF lists on Xetra; the universe uses the listings the search does return (another venue or
  currency) rather than guess a conid. For two funds the reason is known: IBKR's one contract
  goes by another venue's ticker (`universe-sources.md`, "One contract per share class").
- **A ticker can differ from the exchange's.** Euronext Paris lists Amundi EUR Overnight Return as
  `CSH`; IBKR's symbol is `CSH1`.
- **A description can name another class.** IE00B53H0131 (UBS CMCI Composite SF, USD A-acc) answers
  on `IBIS` as `UIQK`, described "UBS ETF CMCI COMPOS. H. CHF". VERIFY-LIVE(UIQK's currency and share
  class through /iserver/contract/{conid}/info).
- The connector paces searches at 10 a second and 30 a minute ("Rate limit reached").
