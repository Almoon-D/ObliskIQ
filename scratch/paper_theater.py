"""Paper theater: buy and sell one unit of many products in many markets, on the PAPER account only.

The owner's request of 2026-12-08: every product type IBKR offers, in every region, bought and
sold at once with different order types, on paper, outside the bot's managed book. This script
is NOT part of the bot: it writes no intents, no ledger rows and claims no holdings. It reuses
the bot's configuration, transport, session and account guard, so it refuses to run unless
OBLISK_IBKR_PROFILE=paper and the account carries a paper prefix.

Run it from the bot's checkout with the bot STOPPED (one IBKR session per username):

    uv run python paper_theater.py --list                   # show the cases
    uv run python paper_theater.py --resolve                # resolve conids, read quotes, no order
    uv run python paper_theater.py --run [--only europe]    # trade
    uv run python paper_theater.py --repatriate             # convert every non-EUR cash back to EUR

Every step is appended to <data_dir>/theater/<UTC date>.jsonl; --run ends with a table.
"""

import argparse
import asyncio
import json
import math
import sys
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from obliskiq.cli.app import load_all
from obliskiq.env import default_env_file, load_environment
from obliskiq.ibkr.client import IbkrClient
from obliskiq.ibkr.guard import AccountGuard
from obliskiq.ibkr.session import BrokerSession
from obliskiq.ibkr.transport import build_transport
from obliskiq.util.http import RetryPolicy

BASE = "EUR"
FILL_WAIT_S = 45
POLL_S = 3
MAX_REPLIES = 6

# EUR.<ccy> spot pairs on IDEALPRO, read from IBKR's contract search on 2026-12-08.
PAIRS = {
    "USD": 12087792, "JPY": 14321016, "GBP": 12087807, "CHF": 12087817, "SEK": 37893488,
    "NOK": 39453434, "DKK": 39394687, "PLN": 75015682, "CZK": 75015678, "CAD": 15016068,
    "AUD": 15016065, "HKD": 12345770, "SGD": 37928764, "ILS": 44495104, "MXN": 37890904,
    "NZD": 47101302, "CNH": 114900041,
}


@dataclass
class Case:
    region: str
    country: str
    product: str  # STK ETF ETC OPT FUT CFD BOND FX
    symbol: str
    exchange: str  # IBKR listing exchange code, or the futures/option exchange
    currency: str
    conid: int | None = None
    qty: int = 1
    buy_type: str = "LMT"  # LMT MKT MIDPRICE ADAPTIVE
    sell_type: str = "LMT"
    stop_test: bool = False  # also place a protective STOP_LIMIT after the buy, then cancel it
    note: str = ""


C = Case
CASES: list[Case] = [
    # ── Americas ──
    C("americas", "US", "STK", "KO", "NYSE", "USD", 8894, buy_type="MKT", stop_test=True),
    C("americas", "US", "STK", "FCX", "NYSE", "USD", 7089, buy_type="ADAPTIVE"),
    C("americas", "US", "STK", "MSFT", "NASDAQ", "USD", 272093, buy_type="MIDPRICE"),
    C("americas", "US", "ETF", "SPY", "ARCA", "USD", 756733, note="US ETF: PRIIPs may refuse"),
    C("americas", "US", "OPT", "SPY", "SMART", "USD", 756733, note="ATM call, nearest month"),
    C("americas", "US", "FUT", "MES", "CME", "USD", note="Micro E-mini S&P 500, front month"),
    C("americas", "US", "BOND", "US-T", "SMART", "USD", note="US Treasury, shortest listed"),
    C("americas", "CA", "STK", "ENB", "TSE", "CAD", 5082726, buy_type="MKT"),
    C("americas", "MX", "STK", "WALMEX", "MEXI", "MXN", 185291219),
    C("americas", "BR", "STK", "PETR4", "B3", "BRL", note="BRL not convertible: may refuse"),
    # ── Europe ──
    C("europe", "ES", "STK", "SAN", "BM", "EUR", 30314144, buy_type="MKT", stop_test=True),
    C("europe", "ES", "OPT", "SAN", "MEFFRV", "EUR", 30314144),
    C("europe", "ES", "CFD", "SAN", "SMART", "EUR", 30314144, note="long CFD"),
    C("europe", "DE", "STK", "DTE", "IBIS", "EUR", buy_type="ADAPTIVE"),
    C("europe", "DE", "ETF", "EXV1", "IBIS", "EUR", 89005163),
    C("europe", "DE", "ETC", "4GLD", "IBIS", "EUR", 50784405, buy_type="MKT"),
    C("europe", "DE", "FUT", "FESX", "EUREX", "EUR", note="Euro Stoxx 50 future"),
    C("europe", "FR", "STK", "TTE", "SBF", "EUR", 29612193),
    C("europe", "NL", "STK", "ASML", "AEB", "EUR", 117589399, buy_type="MKT"),
    C("europe", "NL", "OPT", "ASML", "FTA", "EUR", 117589399),
    C("europe", "BE", "STK", "ABI", "ENEXT.BE", "EUR", 251259604),
    C("europe", "PT", "STK", "EDP", "BVL", "EUR", 12600162),
    C("europe", "IT", "STK", "ENEL", "BVME", "EUR"),
    C("europe", "AT", "STK", "OMV", "VSE", "EUR", 3306504),
    C("europe", "FI", "STK", "NOKIA", "HEX", "EUR"),
    C("europe", "GB", "STK", "VOD", "LSE", "GBP", buy_type="MKT"),
    C("europe", "GB", "ETF", "IGLN", "LSEETF", "USD", 86656182),
    C("europe", "CH", "STK", "NESN", "EBS", "CHF"),
    C("europe", "SE", "STK", "ERIC.B", "SFB", "SEK"),
    C("europe", "NO", "STK", "EQNR", "OSE", "NOK", 12492456),
    C("europe", "DK", "STK", "NOVO.B", "CPH", "DKK", 652806383),
    C("europe", "PL", "STK", "PKO", "WSE", "PLN", 35146360),
    C("europe", "CZ", "STK", "CEZ", "PRA", "CZK", 12582210),
    C("europe", "FX", "FX", "EUR.CHF", "IDEALPRO", "CHF", 12087817, note="conversion round trip"),
    # ── Middle East / Africa ──
    C("mea", "IL", "STK", "TEVA", "TASE", "ILS", 160213127),
    C("mea", "SA", "STK", "2222", "TADAWUL", "SAR", note="SAR pair unknown: may refuse"),
    # ── Asia ──
    C("asia", "JP", "STK", "7203", "TSEJ", "JPY", 13905804, qty=100, buy_type="MKT"),
    C("asia", "JP", "ETF", "1306", "TSEJ", "JPY", qty=10),
    C("asia", "JP", "FUT", "N225M", "OSE.JPN", "JPY", note="mini Nikkei 225"),
    C("asia", "HK", "STK", "5", "SEHK", "HKD", 1616390, qty=400),
    C("asia", "HK", "ETF", "2800", "SEHK", "HKD", qty=500),
    C("asia", "HK", "FUT", "MHI", "HKFE", "HKD", note="mini Hang Seng"),
    C("asia", "CN", "STK", "601398", "SEHKNTL", "CNH", 165301397, qty=100),
    C("asia", "SG", "STK", "D05", "SGX", "SGD", 15785538, qty=100),
    C("asia", "IN", "STK", "RELIANCE", "NSE", "INR", note="non-residents: may refuse"),
    C("asia", "KR", "STK", "005930", "KSE", "KRW", note="may refuse"),
    C("asia", "TW", "STK", "2330", "TWSE", "TWD", qty=1000, note="may refuse"),
    # ── Oceania ──
    C("oceania", "AU", "STK", "BHP", "ASX", "AUD", buy_type="MKT"),
    C("oceania", "AU", "STK", "FPH", "ASX", "AUD", 14063387),
    C("oceania", "AU", "ETF", "VAS", "ASX", "AUD"),
]


@dataclass
class Result:
    case: Case
    status: str = "pending"
    steps: list[str] = field(default_factory=list)

    def add(self, text: str) -> None:
        self.steps.append(text)
        print(f"  {self.case.country} {self.case.product} {self.case.symbol}: {text}", flush=True)


class Theater:
    def __init__(self, client: IbkrClient, log_path: Path) -> None:
        self.client = client
        self.session = client.session
        self.account = client.guard.account_id
        self.log_path = log_path

    def log(self, kind: str, **data: Any) -> None:
        row = {"at": datetime.now(UTC).isoformat(), "kind": kind, **data}
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, default=str) + "\n")

    async def req(self, method: str, path: str, **kw: Any) -> Any:
        return await self.session.request(method, path, label=path.replace(self.account, "{account}"), **kw)

    # ── resolution ──

    async def resolve(self, case: Case, res: Result) -> int | None:
        if case.product in ("STK", "ETF", "ETC") and case.conid is None:
            matches = await self.client.secdef.search(case.symbol, sec_type="STK")
            picked = self.client.secdef.pick(matches, case.symbol, exchange=case.exchange)
            on = [m for m in picked if (m.description or "").upper() == case.exchange.upper()]
            if not on:
                res.add("no listing on " + case.exchange + "; seen: "
                        + ", ".join(f"{m.symbol}@{m.description}#{m.conid}" for m in matches[:8]))
                return None
            case.conid = on[0].conid
        if case.product == "FUT":
            ladder = await self.req("GET", "trsrv/futures", params={"symbols": case.symbol})
            rungs = (ladder or {}).get(case.symbol) or []
            today = int(datetime.now(UTC).strftime("%Y%m%d"))
            live = sorted((r for r in rungs if int(r.get("expirationDate", 0)) > today),
                          key=lambda r: int(r["expirationDate"]))
            if not live:
                res.add(f"no futures ladder: {str(ladder)[:200]}")
                return None
            return int(live[0]["conid"])
        if case.product == "OPT":
            return await self._option(case, res)
        if case.product == "CFD":
            body = await self.req("GET", "iserver/secdef/info",
                                  params={"conid": case.conid, "sectype": "CFD"})
            rows = body if isinstance(body, list) else []
            if not rows:
                res.add(f"no CFD: {str(body)[:200]}")
                return None
            return int(rows[0]["conid"])
        if case.product == "BOND":
            return await self._bond(case, res)
        return case.conid

    async def _option(self, case: Case, res: Result) -> int | None:
        search = await self.req("POST", "iserver/secdef/search",
                                json_body={"symbol": case.symbol, "name": False})
        months: list[str] = []
        for row in search if isinstance(search, list) else []:
            if int(row.get("conid", 0)) == case.conid:
                for sec in row.get("sections") or []:
                    if sec.get("secType") == "OPT":
                        months = [m for m in (sec.get("months") or "").split(";") if m]
        if not months:
            res.add("no option months in the search")
            return None
        quote = await self.quote(case.conid)
        spot = quote.get("last") or quote.get("mid")
        if not spot:
            res.add("no underlying price for the strike")
            return None
        for month in months[1:3] + months[:1]:
            strikes = await self.req("GET", "iserver/secdef/strikes", params={
                "conid": case.conid, "sectype": "OPT", "month": month, "exchange": case.exchange})
            calls = [float(s) for s in (strikes or {}).get("call") or []]
            if not calls:
                continue
            strike = min(calls, key=lambda s: abs(s - spot))
            info = await self.req("GET", "iserver/secdef/info", params={
                "conid": case.conid, "sectype": "OPT", "month": month, "exchange": case.exchange,
                "strike": strike, "right": "C"})
            rows = [r for r in (info if isinstance(info, list) else []) if int(r.get("conid", 0)) > 0]
            if rows:
                rows.sort(key=lambda r: str(r.get("maturityDate", "")))
                res.add(f"option {month} {strike} C → {rows[0]['conid']} ({rows[0].get('maturityDate')})")
                return int(rows[0]["conid"])
        res.add("no option contract found")
        return None

    async def _bond(self, case: Case, res: Result) -> int | None:
        found = await self.req("POST", "iserver/secdef/search",
                               json_body={"symbol": case.symbol, "secType": "BOND", "name": False})
        issuers = []
        for row in found if isinstance(found, list) else []:
            for iss in row.get("issuers") or []:
                issuers.append(iss.get("id"))
        if not issuers:
            res.add(f"no bond issuer for {case.symbol}: {str(found)[:200]}")
            return None
        filters = await self.req("GET", "iserver/secdef/bond-filters",
                                 params={"symbol": "BOND", "issuerId": issuers[0]})
        res.add(f"bond issuer {issuers[0]}; filters: {str(filters)[:300]}")
        info = await self.req("GET", "iserver/secdef/info",
                              params={"issuerId": issuers[0], "sectype": "BOND"})
        rows = [r for r in (info if isinstance(info, list) else []) if int(r.get("conid", 0)) > 0]
        if not rows:
            res.add(f"no bond contract: {str(info)[:200]}")
            return None
        rows.sort(key=lambda r: str(r.get("maturityDate", "")))
        return int(rows[0]["conid"])

    # ── data ──

    async def quote(self, conid: int) -> dict[str, Any]:
        rows = await self.client.marketdata.raw_snapshot([conid], ["31", "84", "86", "6509", "7059"])
        row = rows.get(conid) or {}

        def num(key: str) -> float | None:
            raw = str(row.get(key, "")).lstrip("CH").replace(",", "")
            try:
                value = float(raw)
            except ValueError:
                return None
            return value if value > 0 else None

        bid, ask, last = num("84"), num("86"), num("31")
        mid = (bid + ask) / 2 if bid and ask else None
        return {"bid": bid, "ask": ask, "last": last, "mid": mid, "status": row.get("6509")}

    async def cash(self) -> dict[str, float]:
        body = await self.req("GET", f"portfolio/{self.account}/ledger")
        out: dict[str, float] = {}
        for ccy, row in (body or {}).items():
            if ccy.upper() != "BASE" and isinstance(row, dict):
                out[ccy.upper()] = float(row.get("cashbalance") or 0)
        return out

    # ── orders ──

    async def place(self, order: dict[str, Any], res: Result, label: str) -> str | None:
        order = {"acctId": self.account, "cOID": f"thtr-{uuid.uuid4().hex[:16]}",
                 "tif": "DAY", "outsideRTH": False, **order}
        self.log("place", label=label, order=order)
        try:
            answer = await self.req("POST", f"iserver/account/{self.account}/orders",
                                    json_body={"orders": [order]}, retry=False)
        except Exception as exc:
            res.add(f"{label} refused: {exc}")
            self.log("refused", label=label, error=str(exc))
            return None
        for _ in range(MAX_REPLIES):
            rows = answer if isinstance(answer, list) else [answer]
            first = rows[0] if rows else {}
            if isinstance(first, dict) and first.get("order_id"):
                self.log("placed", label=label, answer=first)
                return str(first["order_id"])
            if isinstance(first, dict) and first.get("id") and first.get("message"):
                res.add(f"{label} warning {first.get('messageIds')}: {str(first['message'])[:160]}")
                self.log("reply", label=label, warning=first)
                answer = await self.req("POST", f"iserver/reply/{first['id']}",
                                        json_body={"confirmed": True}, retry=False)
                continue
            res.add(f"{label} answer: {str(answer)[:240]}")
            self.log("odd_answer", label=label, answer=answer)
            return None
        res.add(f"{label}: too many warnings")
        return None

    async def wait_fill(self, order_id: str, res: Result, label: str, wait: int = FILL_WAIT_S) -> bool:
        status = ""
        for _ in range(max(1, wait // POLL_S)):
            body = await self.req("GET", f"iserver/account/order/status/{order_id}")
            status = str((body or {}).get("order_status", ""))
            if status == "Filled":
                res.add(f"{label} filled at {body.get('average_price')} ({body.get('order_type')})")
                self.log("filled", label=label, status=body)
                return True
            if status in ("Cancelled", "Inactive", "Rejected"):
                break
            await asyncio.sleep(POLL_S)
        res.add(f"{label} not filled (status {status or 'unknown'})")
        self.log("not_filled", label=label, status=status)
        return False

    async def cancel(self, order_id: str, res: Result, label: str) -> None:
        try:
            await self.req("DELETE", f"iserver/account/{self.account}/order/{order_id}", retry=False)
            res.add(f"{label} cancelled")
        except Exception as exc:
            res.add(f"{label} cancel failed: {exc}")
        self.log("cancel", label=label, order_id=order_id)

    def order_for(self, kind: str, side: str, conid: int, qty: float, q: dict[str, Any],
                  exchange: str | None) -> dict[str, Any]:
        ref = (q["ask"] if side == "BUY" else q["bid"]) or q["last"] or q["mid"]
        body: dict[str, Any] = {"conid": conid, "side": side, "quantity": qty}
        if exchange and exchange not in ("SMART",):
            body["listingExchange"] = exchange
        if kind == "MKT":
            body["orderType"] = "MKT"
        elif kind == "MIDPRICE":
            body["orderType"] = "MIDPRICE"
            if ref:
                body["price"] = round(ref * (1.01 if side == "BUY" else 0.99), 2)
        else:
            if not ref:
                raise ValueError("no price for a limit")
            body["orderType"] = "LMT"
            body["price"] = self.tick(ref * (1.01 if side == "BUY" else 0.99), side)
            if kind == "ADAPTIVE":
                body["strategy"] = "Adaptive"
                body["strategyParameters"] = {"adaptivePriority": "Normal"}
        return body

    @staticmethod
    def tick(price: float, side: str) -> float:
        step = 0.01 if price < 50 else 0.05 if price < 500 else 0.5 if price < 5000 else 5.0
        n = price / step
        return round((math.ceil(n) if side == "BUY" else math.floor(n)) * step, 4)

    async def fund(self, case: Case, need: float, res: Result) -> None:
        if case.currency == BASE:
            return
        have = (await self.cash()).get(case.currency, 0.0)
        if have >= need:
            return
        pair = PAIRS.get(case.currency)
        if pair is None:
            res.add(f"no EUR.{case.currency} pair: buying without converting")
            return
        q = await self.quote(pair)
        rate = q["bid"] or q["last"] or q["mid"]
        if not rate:
            res.add(f"no EUR.{case.currency} quote: buying without converting")
            return
        eur = math.ceil((need - have) * 1.3 / rate / 100) * 100
        order = {"conid": pair, "side": "SELL", "orderType": "LMT",
                 "price": round(rate * 0.995, 5), "quantity": eur, "isCcyConv": True, "fxQty": eur}
        oid = await self.place(order, res, f"convert {eur} EUR→{case.currency}")
        if oid:
            await self.wait_fill(oid, res, f"convert {eur} EUR→{case.currency}")

    # ── one case ──

    async def trip(self, case: Case) -> Result:
        res = Result(case)
        self.log("case", case=case.__dict__)
        try:
            conid = await self.resolve(case, res)
            if conid is None:
                res.status = "unresolved"
                return res
            q = await self.quote(conid)
            res.add(f"conid {conid}; quote {q}")
            ref = q["ask"] or q["last"] or q["mid"]
            if case.product == "FX":
                await self._fx_trip(case, conid, q, res)
                return res
            mult = 100 if case.product == "OPT" else 1
            if ref and case.product not in ("FUT",):
                await self.fund(case, ref * case.qty * mult, res)
            kind = case.buy_type
            try:
                buy = self.order_for(kind, "BUY", conid, case.qty, q, case.exchange)
            except ValueError:
                kind, buy = "MKT", self.order_for("MKT", "BUY", conid, case.qty, q, case.exchange)
                res.add("no quote: buying at market")
            oid = await self.place(buy, res, f"buy {kind}")
            if oid is None and kind != "LMT" and ref:
                kind = "LMT"
                oid = await self.place(self.order_for("LMT", "BUY", conid, case.qty, q, case.exchange),
                                       res, "buy LMT (fallback)")
            if oid is None:
                res.status = "buy refused"
                return res
            if not await self.wait_fill(oid, res, f"buy {kind}"):
                await self.cancel(oid, res, "buy")
                res.status = "no fill (market shut or no data?)"
                return res
            q = await self.quote(conid)
            if case.stop_test and q["bid"]:
                stop = self.tick(q["bid"] * 0.9, "SELL")
                body = {"conid": conid, "side": "SELL", "quantity": case.qty, "orderType": "STOP_LIMIT",
                        "auxPrice": stop, "price": self.tick(stop * 0.99, "SELL"), "tif": "GTC"}
                sid = await self.place(body, res, "protective STOP_LIMIT")
                if sid:
                    await asyncio.sleep(5)
                    await self.cancel(sid, res, "protective STOP_LIMIT")
            sell_kind = case.sell_type
            try:
                sell = self.order_for(sell_kind, "SELL", conid, case.qty, q, case.exchange)
            except ValueError:
                sell_kind, sell = "MKT", self.order_for("MKT", "SELL", conid, case.qty, q, case.exchange)
            sid = await self.place(sell, res, f"sell {sell_kind}")
            if sid and await self.wait_fill(sid, res, f"sell {sell_kind}"):
                res.status = "round trip OK"
                return res
            if sid:
                await self.cancel(sid, res, "sell")
            mkt = self.order_for("MKT", "SELL", conid, case.qty, q, case.exchange)
            sid = await self.place(mkt, res, "sell MKT (fallback)")
            ok = bool(sid) and await self.wait_fill(sid, res, "sell MKT (fallback)", wait=90)
            res.status = "round trip OK" if ok else "BOUGHT, NOT SOLD: check the position"
        except Exception as exc:
            res.add(f"error: {type(exc).__name__}: {exc}")
            res.status = "error"
        finally:
            self.log("result", symbol=case.symbol, country=case.country, product=case.product,
                     status=res.status, steps=res.steps)
        return res

    async def _fx_trip(self, case: Case, conid: int, q: dict[str, Any], res: Result) -> None:
        rate = q["bid"] or q["last"]
        if not rate:
            res.status = "no FX quote"
            return
        out = {"conid": conid, "side": "SELL", "orderType": "LMT", "price": round(rate * 0.995, 5),
               "quantity": 1000, "isCcyConv": True, "fxQty": 1000}
        oid = await self.place(out, res, "FX sell 1000 EUR")
        if not (oid and await self.wait_fill(oid, res, "FX sell 1000 EUR")):
            res.status = "FX leg 1 failed"
            return
        q = await self.quote(conid)
        ask = q["ask"] or q["last"]
        back = {"conid": conid, "side": "BUY", "orderType": "LMT", "price": round(ask * 1.005, 5),
                "quantity": 990, "isCcyConv": True, "fxQty": round(990 * ask, 2)}
        oid = await self.place(back, res, "FX buy back 990 EUR")
        ok = bool(oid) and await self.wait_fill(oid, res, "FX buy back 990 EUR")
        res.status = "round trip OK" if ok else "FX leg 2 failed"

    async def repatriate(self) -> None:
        res = Result(Case("all", "--", "FX", "repatriate", "IDEALPRO", BASE))
        for ccy, amount in (await self.cash()).items():
            if ccy == BASE or amount <= 1 or ccy not in PAIRS:
                continue
            q = await self.quote(PAIRS[ccy])
            ask = q["ask"] or q["last"]
            if not ask:
                res.add(f"{ccy}: no quote")
                continue
            eur = math.floor(amount / ask / 1.01)
            if eur < 1:
                continue
            order = {"conid": PAIRS[ccy], "side": "BUY", "orderType": "LMT",
                     "price": round(ask * 1.005, 5), "quantity": eur, "isCcyConv": True,
                     "fxQty": round(amount * 0.99, 2)}
            oid = await self.place(order, res, f"repatriate {amount:.2f} {ccy}")
            if oid:
                await self.wait_fill(oid, res, f"repatriate {ccy}")


def table(results: list[Result]) -> str:
    lines = ["| Región | País | Producto | Símbolo | Compra/Venta | Resultado |", "|---|---|---|---|---|---|"]
    for r in results:
        c = r.case
        lines.append(f"| {c.region} | {c.country} | {c.product} | {c.symbol} | {c.buy_type}/{c.sell_type} | {r.status} |")
    return "\n".join(lines)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--resolve", action="store_true")
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--repatriate", action="store_true")
    ap.add_argument("--only", help="a region (americas, europe, mea, asia, oceania) or a symbol")
    args = ap.parse_args()
    cases = [c for c in CASES if not args.only or args.only in (c.region, c.symbol, c.country)]
    if args.list:
        for c in cases:
            print(c.region, c.country, c.product, c.symbol, c.exchange, c.currency, c.conid, c.qty, c.buy_type)
        return 0
    env = load_environment(env_file=default_env_file())
    if env.ibkr_profile != "paper":
        print("refused: OBLISK_IBKR_PROFILE is not paper")
        return 2
    loaded = load_all(env.resolved_config_dir(), env)
    settings = loaded.config.settings
    data_dir = env.require_data_dir()
    account_id = env.ibkr_account_id.get_secret_value() if env.ibkr_account_id else ""
    guard = AccountGuard(account_id, "paper", tuple(settings.ibkr.paper_account_prefixes))
    guard.check_prefix()
    transport = build_transport(env, settings, data_dir=data_dir)
    await transport.prepare()
    session = BrokerSession(transport, settings.ibkr, RetryPolicy.from_settings(settings.http),
                            known_ids=(account_id,))
    client = IbkrClient(session, settings, guard)
    await client.start()
    log_dir = data_dir / "theater"
    log_dir.mkdir(exist_ok=True)
    theater = Theater(client, log_dir / f"{datetime.now(UTC):%Y%m%d}.jsonl")
    try:
        if args.repatriate:
            await theater.repatriate()
            return 0
        results: list[Result] = []
        for case in cases:
            print(f"── {case.region} {case.country} {case.product} {case.symbol}", flush=True)
            if args.resolve:
                res = Result(case)
                conid = await theater.resolve(case, res)
                if conid:
                    res.add(f"conid {conid}; quote {await theater.quote(conid)}")
                res.status = "resolved" if conid else "unresolved"
                results.append(res)
            else:
                results.append(await theater.trip(case))
        print(table(results))
        (log_dir / f"{datetime.now(UTC):%Y%m%dT%H%M}-table.md").write_text(table(results), encoding="utf-8")
    finally:
        await client.aclose()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
