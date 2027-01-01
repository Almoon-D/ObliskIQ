# Korea, Taiwan, India, Brazil and China: what the account can buy, and what it costs

For DECISIONS D244, from IBKR's own pages (products, "Stocks" commissions, "Other fees", one page per
exchange) `[DOC 2027-01-01]` and its connector `[CONNECTOR ✓ 2027-01-01]`, unless a row says otherwise.
Nothing here was traded on the live account.

## What IBKR offers

| Market | Shares at home | Not available |
|---|---|---|
| India | none: "Stocks on the NSE are only available to Indian residents". The paper account sold one on 2026-12-24, which proves nothing for a live account | the whole exchange |
| Korea | common and preference shares of KOSPI and KOSDAQ, with the permission | "KONEX, Depository Receipts, REITs, ETFs/ETPs, and Rights", so no Korean fund |
| Taiwan | shares, funds and receipts of the TWSE; lots of 1,000, smaller orders as odd lots at auctions every five seconds | none read |
| Brazil | B3, for clients outside Brazil since December 2025 | |
| China | Hong Kong in HKD; Shanghai and Shenzhen through Stock Connect in CNH, in lots of 100, no sale on the day of the purchase | |

US-listed country funds (EWZ, INDA, KWEB, EWY) have no KID, so under `es` only long options on them can be
bought. Futures are outside the mandate.

## What they cost at home

| Market | Commission | Taxes and fees | The money |
|---|---|---|---|
| Korea | 0.06 %, at least KRW 4,000 | 0.2 % on a sale; custody 0.019 % a year | a cash account converts by itself on a purchase; a sale leaves won, closed with an order on USD.KRW, a pair that serves for nothing else |
| Taiwan | 0.08 %, at least TWD 80 | 0.3 % on a sale (funds 0.1 %) and 0.02 % an execution; custody 0.01425 % a year; dividends less 21 % | converted by itself both ways, at the next day's rate plus "a small additional spread"; no balance can be held |
| Brazil | 0.07 % | 0.03 % to the exchange and its clearing; a flat fee each month with activity (USD 20 on B3's page, USD 5 elsewhere: which one holds is unread); dividends less 10 % since 2026 (Law 15,270) | no pair on paper |
| Hong Kong | 0.08 %, at least HKD 18 | 0.1 % of stamp duty on each side | EUR.HKD, as any other |
| Stock Connect | 0.08 %, at least CNH 15 | 0.05 % on a sale | EUR.CNH never filled on paper |

A line in New York pays US commissions, no stamp duty and a depositary's fee of about USD 0.05 a unit a
year (not in the cost model). The dividend carries its home country's withholding in both lines.

**Both ways, as a share of the position.** With the same assumed spread (0.4 % there and back) and, in New
York and Hong Kong, two conversions of EUR at USD 2.00:

| Line | USD 1,500 | 5,000 | 15,000 |
|---|---|---|---|
| New York, a large company (Alibaba, TSMC, Infosys, Petrobras) | 0.84 to 0.87 % | 0.55 to 0.68 % | 0.48 to 0.72 % |
| Hong Kong (Alibaba, lots of 100) | 1.45 % | 0.91 % | 0.89 % |
| Seoul, by hand from the table above | 1.0 % | 0.75 % | 0.75 % |
| Taipei, by hand | 1.1 % | 0.95 % | 0.95 % |
| São Paulo, by hand, before the monthly fee | 0.65 % | 0.65 % | 0.65 % |

New York and Hong Kong are `obliskiq universe lines` on 2027-01-01. São Paulo's monthly fee alone is 0.3 to
1.3 % of 1,500 a month.

## Lines in New York

- **The shares a unit stands for** (`sources.stocks.receipts`) were checked on the day against the home share's
  price and the company's market value on Yahoo, for 73 names: within 7 % but for SK hynix (38 % above Seoul)
  and Braskem (10 % below São Paulo). Embraer's went from four shares to one on 2026-11-16, seen only as a
  step in Yahoo's prices.
- **IBKR writes a share class with a space:** Petrobras's preferred is `PBR A` (conid 14487364), which the SEC and
  Yahoo write `PBR-A`.
- **No sector for some:** the funds' holdings files give no sector for KT, BSBR or BAK, so the screen reads them as
  any US name, without accounts. Yahoo states no gross profit for banks, so no bank is ranked, as in the US.
- **Two dearer names trade at the Seoul price in Europe:** SK hynix in Frankfurt (`HY9H` on FWB, EUR, conid
  517397504) and Samsung in London (`SMSN` on LSEIOB1, USD, 25 shares a unit). IBKR's connector finds both and
  gives no quote for this user. On 2026-12-30 HY9H closed at EUR 794, 1.9 % below Seoul, and SMSN at USD 3,282,
  1.4 % below, by Yahoo (`HY9H.F`, `SMSN.IL`), which shows 4,000 to 10,000 units a day in each. Buying and selling
  USD 1,500 of SK hynix costs 1.26 % in Frankfurt and 14.3 % in New York, its premium counted. One unit of
  Samsung costs more than the screen's position, so only a larger idea reaches it. Frankfurt's floor trades 8:00 to
  22:00; the bot keeps Xetra's hours there (`VERIFY-LIVE(a purchase on Frankfurt's floor)`).

## Hong Kong's list of securities

`[HKEX ✓ 2027-01-01]` HKEX's `ListOfSecurities.xlsx` (free, no login, 1.3 MB) has one row a security from the fourth: code in five
digits, category, `Board Lot` with a thousands comma, ISIN. On 2027-01-01 ("Updated as at 04/01/2027") it held
2,833 shares and REITs; 38 had a blank ISIN (`00205`, lot 10,000) and are left out. HSBC's lot, 400, is the
`sizeIncrement` IBKR gives. One lot costs USD 1,500 or less for 257 of the 335 Chinese names the funds hold there,
and USD 5,000 or less for 328 (Tencent's 4,499).
