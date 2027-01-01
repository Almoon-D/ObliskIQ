"""The whole chain on a paper account with nobody at the machine (DECISIONS D248): the analyst's
night run names a share of the stock screen; the service pins it, finds its ISIN, reads its price
history, sells the reserve for it, converts, buys, places its stop, leaves at the target, and keeps
its tax lots and its grade.

The service runs by its own schedule on a simulated clock. The model and the broker are stand-ins:
what a live gateway answers stays in docs/ROADMAP.md's live verification queue.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import asyncio
import json
import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
from currency_rig import seed_policy_rates
from service_rig import CURRENCY, EMIM, IBGM, IWDA, ServiceRig
from stock_rig import seed_screen

from obliskiq.config import ObliskConfig
from obliskiq.domain.stocks import FiledIsin, IsinDataSet
from obliskiq.domain.thesis import Thesis, ThesisSource, ThesisState
from obliskiq.llm.analyst_prompts import OPINION_SYSTEM, REVIEW_SYSTEM, SCAN_SYSTEM
from obliskiq.orchestration.schedule import AnalysisPlan
from obliskiq.store import lots as lots_repo
from obliskiq.store import orders as repo
from obliskiq.store import stocks as stocks_repo
from obliskiq.store import theses as thesis_repo

D = Decimal
GEMINI = "generativelanguage.googleapis.com"
AAA, AAA_ISIN = 765432, "US0378331005"
CURRENCY[AAA] = "USD"
FUNDS = {IWDA: 146.55, EMIM: 46.42, IBGM: 177.5}
MONDAY = date(2026, 10, 26)
#: Before the analyst's run of the night, which comes after Monday's session in New York.
NIGHT = datetime(2026, 10, 27, 2, 25, tzinfo=UTC)


class Model:
    """The provider: it names AAA from the sheet's stock screen; every other host is down."""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host != GEMINI:
            return httpx.Response(503, text="down")
        messages = json.loads(request.content)["messages"]
        system, user = messages[0]["content"], messages[1]["content"]
        answer: dict[str, Any]
        if system in (OPINION_SYSTEM, REVIEW_SYSTEM):
            answer = {"critique": "cheap for a reason", "probability": 0.3, "facts": []}
        else:
            found = re.search(r"(F\d+) \| [0-9-]+ \| ok \| stock_screen \| #1 AAA", user)
            named = {"section": "stock", "symbol": "AAA"}
            facts = [] if found is None else [found.group(1)]
            answer = (
                {"candidates": [{**named, "reason": "cheap and rising", "facts": facts}]}
                if system == SCAN_SYSTEM
                else {
                    "drafts": [
                        {
                            **named,
                            "view": "bullish",
                            "expectation": "its earnings are paid too little",
                            "target": 75.0,
                            "invalidation": 42.0,
                            "horizon": "2027-04-30",
                            "probability": 0.5,
                            "facts": facts,
                        }
                    ]
                }
            )
        message = {"role": "assistant", "content": json.dumps(answer)}
        usage = {"prompt_tokens": 2000, "completion_tokens": 300}
        return httpx.Response(200, json={"choices": [{"message": message}], "usage": usage})


def settled(settings: ObliskConfig) -> ObliskConfig:
    """An account of 50,000 whose ideas may take it all; what is down is asked once."""
    capital = settings.capital.model_copy(update={"cap_base": D(50000)})
    thesis = settings.thesis.model_copy(update={"capital_share": D(1)})
    http = settings.http.model_copy(update={"retries": 0})
    universe = settings.universe.model_copy(
        update={"instruments": [i for i in settings.universe.instruments if i.conid in FUNDS]}
    )
    return settings.model_copy(
        update={"capital": capital, "thesis": thesis, "http": http, "universe": universe}
    )


def quote(s: ServiceRig, conid: int, last: str) -> None:
    price = D(last)
    s.broker.quote(
        conid, bid=str(price - D("0.02")), ask=str(price + D("0.02")), last=last, sigma="15%"
    )


async def started(make: Any, settings: ObliskConfig, http: httpx.AsyncClient) -> ServiceRig:
    """Paper, with the screen's store, the funds' reports of the last quarter and the market."""
    s: ServiceRig = await make(
        settings=settled(settings),
        http=http,
        paper=True,
        collect=True,
        secrets=lambda name: "test-key-not-a-secret" if "GEMINI" in name else None,
    )
    s.broker.settle_cash = True
    s.broker.trade_clock = s.clock.now
    s.broker.cash = {"EUR": (D(50000), None), "USD": (D(0), D("0.86"))}
    s.broker.nav = D(50000)
    s.broker.contracts[AAA] = ("AAA", "NYSE", "USD")
    s.broker.isins[AAA_ISIN] = (AAA,)
    for conid, price in {AAA: 50.0, **FUNDS}.items():
        s.broker.bars(conid, [price] * 60, last=MONDAY, volume=1_000_000.0)  # type: ignore[attr-defined]
    quote(s, AAA, "50")
    await s.rig.store(seed_screen)
    await s.rig.store(lambda store: seed_policy_rates(store, MONDAY))
    await s.rig.store(
        stocks_repo.save_filed_isins,
        IsinDataSet(
            data_set="2026q3",
            ended_on=date(2026, 9, 30),
            known_at=datetime(2026, 10, 20, tzinfo=UTC),
        ),
        [FiledIsin(ticker="AAA", currency="USD", isin=AAA_ISIN, filers=12)],
    )
    # The sources are down and the views are not read: the night is the analyst's alone.
    s.service._source_plan = None
    s.service._analysis = AnalysisPlan(compute=False, analyst=False)
    sleep_until = s.clock.sleep_until

    async def market_moves(moment: datetime, stop: asyncio.Event) -> None:
        """Between two moments of the service the broker fills its patient limits."""
        working = [order for order in s.broker.live() if order.order_type == "LMT"]
        if working:
            s.clock.wall.now += timedelta(seconds=30)
        for order in working:
            s.broker.fill(order.order_id, price=str(order.price))
        await sleep_until(moment, stop)

    s.clock.sleep_until = market_moves  # type: ignore[method-assign]
    return s


async def at(s: ServiceRig, day: int, hour: int, minute: int, *, minutes: int) -> None:
    """The service awake from that moment of October 2026 for ``minutes``, asleep since before."""
    s.clock.wall.now = datetime(2026, 10, day, hour, minute, tzinfo=UTC)
    await s.service.run(asyncio.Event(), until=s.clock.now() + timedelta(minutes=minutes))


async def the_idea(s: ServiceRig) -> Thesis:
    """The trading segment's idea: the other segment's, its second, runs in shadow."""
    found: Thesis | None = await s.rig.store(thesis_repo.get_thesis, 1)
    assert found is not None
    return found


async def log(s: ServiceRig) -> list[str]:
    """The idea's log, without the service's own ids."""
    entries = await s.rig.store(thesis_repo.log_entries, 1)
    return [re.sub(r"intent \S+", "intent", entry.detail) for entry in entries]


def orders(s: ServiceRig, conid: int) -> list[tuple[str, str, int]]:
    return [
        (b["side"], b["orderType"], b["quantity"])
        for b in s.broker.placements
        if b["conid"] == conid
    ]


async def test_an_analyst_s_share_reaches_the_paper_purchase_with_no_step_by_hand(
    make: Any, shipped_settings: ObliskConfig
) -> None:
    async with httpx.AsyncClient(transport=httpx.MockTransport(Model())) as http:
        s = await started(make, shipped_settings, http)
        # Monday: with no idea open, the reserve invests the cash, in parts.
        await at(s, 26, 8, 56, minutes=14)
        await at(s, 26, 14, 26, minutes=14)
        # Tuesday's night: the analyst's draft is stored. Europe's cycle pins it; New York's finds
        # its ISIN and waits for its history, which the evening's collection reads.
        s.service._analysis = AnalysisPlan(compute=False, analyst=True)
        await at(s, 27, 2, 25, minutes=6)
        await at(s, 27, 8, 56, minutes=14)
        await at(s, 27, 14, 26, minutes=20)
        await at(s, 27, 20, 25, minutes=10)
        idea = await the_idea(s)
        assert (idea.source, idea.state) == (ThesisSource.ANALYST, ThesisState.CANDIDATE)
        named = idea.instrument
        assert (named.conid, named.listing_exchange, named.currency) == (AAA, "NYSE", "USD")
        assert named.isin == AAA_ISIN
        assert named.isin_source == "12 filers in the funds' reports to the SEC (2026q3)"
        # Wednesday: the reserve, all invested, sells for it; the late cycle converts and buys.
        await at(s, 28, 9, 10, minutes=14)
        funds_held = {conid: held for conid, (held, _) in s.broker.positions.items()}
        await at(s, 28, 14, 26, minutes=20)
        assert (await the_idea(s)).state is ThesisState.APPROVED
        sold = {c for c, held in funds_held.items() if s.broker.positions[c][0] < held}
        assert sold, await log(s)
        assert sold <= set(FUNDS)
        assert orders(s, AAA) == []
        conversions = len(s.conversions())
        await at(s, 28, 18, 56, minutes=20)
        assert len(s.conversions()) == conversions + 1
        ((side, kind, units), stop) = orders(s, AAA)
        assert (side, kind) == ("BUY", "LMT")
        assert stop == ("SELL", "STOP_LIMIT", units)
        assert s.broker.positions[AAA][0] == units
        # Thursday: it trades through its target. It is sold, closed and graded.
        s.broker.day_bar(AAA, date(2026, 10, 29), low=50.0, high=75.5)  # type: ignore[attr-defined]
        quote(s, AAA, "75.5")
        await at(s, 29, 14, 26, minutes=20)
        assert orders(s, AAA)[2:] == [("SELL", "LMT", units)]
        assert (await the_idea(s)).state is ThesisState.ACTIVE
        await at(s, 29, 18, 56, minutes=20)
        closed = await the_idea(s)
        assert (closed.state, closed.exit_reason) == (ThesisState.CLOSED, "target")
        (grade,) = await s.rig.store(thesis_repo.grades, as_of=date(2026, 10, 29))
        assert (grade.thesis_id, grade.reached, grade.quantity) == (1, True, D(units))
        # Every fill is in the tax lots, the share's gain with them, and the account squares.
        taken = await s.rig.store(lots_repo.taken_fills)
        assert {t.outcome for t in taken.values()} == {"applied"}
        made = await s.rig.store(
            lots_repo.realisations_between, since=MONDAY, until=date(2026, 10, 29)
        )
        (gain,) = [r for r in made if r.security == str(AAA)]
        assert gain.quantity == units
        assert gain.gain > 0
        assert (await s.rig.store(repo.latest_reconciliation)).findings == ()
