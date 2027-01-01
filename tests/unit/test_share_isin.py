"""How an idea's share gets its ISIN (``decision/share_isin.py``): what the funds state, asked of
the broker, and every way the check fails.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast

import pytest
from thesis_rig import NOW, D, instrument, thesis

from obliskiq.config import ObliskConfig
from obliskiq.decision.share_isin import FoundIsin, IsinFinder
from obliskiq.domain.enums import AssetClass
from obliskiq.domain.orders import ExecutionMode
from obliskiq.domain.stocks import FiledIsin, IsinDataSet
from obliskiq.domain.thesis import ThesisInstrument, ThesisState
from obliskiq.errors import StoreError, UpstreamError
from obliskiq.ibkr.client import Secdef
from obliskiq.ibkr.models import ContractMatch
from obliskiq.store import Store
from obliskiq.store import stocks as stocks_repo
from obliskiq.store import theses as thesis_repo
from obliskiq.store.worker import StoreWorker

ONE, TWO = "US0378331005", "US5949181045"
CONID, OTHER = 765432, 999
ENDED = date(2026, 9, 30)
#: ASML, one of the universe's shares the search is checked with (config/sources.yaml).
ASML, ASML_CONID = "NL0010273215", 117589399
TODAY = date(2027, 1, 4)


class Search:
    """The broker's contract search: the conids it answers for each ISIN, and what it was asked.
    It reads ISINs, as its answer for ASML shows, unless ``blind``."""

    def __init__(
        self,
        answers: Mapping[str, tuple[int, ...]],
        *,
        down: bool = False,
        blind: bool = False,
    ) -> None:
        self.answers = {} if blind else {ASML: (ASML_CONID,), **answers}
        self.down = down
        self.asked: list[str] = []

    async def search(self, symbol: str) -> list[ContractMatch]:
        self.asked.append(symbol)
        if self.down:
            raise UpstreamError("the gateway is down")
        return [
            ContractMatch(
                conid=conid,
                symbol="X",
                company_name=None,
                description="NYSE",
                sections=(),
                issuers=(),
            )
            for conid in self.answers.get(symbol, ())
        ]


def filed(store: Store, **isins: int) -> None:
    """The third quarter's reports: ``AAA`` in dollars, each ISIN with the filers that state it."""
    stocks_repo.save_filed_isins(
        store,
        IsinDataSet(data_set="2026q3", ended_on=ENDED, known_at=datetime(2026, 10, 20, tzinfo=UTC)),
        [
            FiledIsin(ticker="AAA", currency="USD", isin=isin, filers=filers)
            for isin, filers in isins.items()
        ],
    )


async def find(
    settings: ObliskConfig,
    worker: StoreWorker,
    search: Search,
    *,
    today: date = TODAY,
    currency: str = "USD",
    mode: ExecutionMode = ExecutionMode.PAPER,
) -> FoundIsin | str:
    finder = IsinFinder(settings, worker=worker, secdef=cast("Secdef", search))
    return await finder.find(conid=CONID, symbol="AAA", currency=currency, mode=mode, today=today)


async def test_an_isin_the_funds_state_and_the_broker_answers_is_the_share_s(
    shipped_settings: ObliskConfig, store_worker: StoreWorker, store: Store
) -> None:
    filed(store, **{ONE: 12})
    search = Search({ONE: (OTHER, CONID)})  # its listings elsewhere carry the same ISIN
    found = await find(shipped_settings, store_worker, search)
    assert found == FoundIsin(ONE, "12 filers in the funds' reports to the SEC (2026q3)")


async def test_a_ticker_two_companies_share_is_told_apart_by_the_broker(
    shipped_settings: ObliskConfig, store_worker: StoreWorker, store: Store
) -> None:
    """Sanofi and Banco Santander are both SAN in euros."""
    filed(store, **{ONE: 12, TWO: 9})
    search = Search({ONE: (OTHER,), TWO: (CONID,)})
    found = await find(shipped_settings, store_worker, search)
    assert found == FoundIsin(TWO, "9 filers in the funds' reports to the SEC (2026q3)")
    assert search.asked == [ONE, TWO]


async def test_one_filer_s_isin_is_not_asked_and_does_not_undo_the_others(
    shipped_settings: ObliskConfig, store_worker: StoreWorker, store: Store
) -> None:
    filed(store, **{ONE: 12, TWO: 1})
    search = Search({ONE: (CONID,), TWO: (CONID,)})
    found = await find(shipped_settings, store_worker, search)
    assert isinstance(found, FoundIsin)
    assert (found.isin, search.asked) == (ONE, [ONE])


@pytest.mark.parametrize(
    ("isins", "answers", "today", "why"),
    [
        ({}, {}, TODAY, "state no ISIN for AAA in USD"),
        ({ONE: 1}, {ONE: (CONID,)}, TODAY, "and only 1 filer does"),
        ({ONE: 5}, {ONE: (OTHER,)}, TODAY, f"does not answer conid {CONID} ({ONE}: {OTHER})"),
        ({ONE: 5}, {}, TODAY, f"does not answer conid {CONID} ({ONE}: nothing)"),
        (
            {ONE: 5, TWO: 5},
            {ONE: (CONID,), TWO: (CONID,)},
            TODAY,
            "answers more than one ISIN with conid",
        ),
        ({ONE: 5}, {ONE: (CONID,)}, ENDED + timedelta(days=201), "are older than 200 days"),
    ],
    ids=["none stated", "one filer", "another contract", "no contract", "two isins", "stale"],
)
async def test_an_idea_keeps_waiting_and_says_which_check_failed(
    shipped_settings: ObliskConfig,
    store_worker: StoreWorker,
    store: Store,
    isins: dict[str, int],
    answers: dict[str, tuple[int, ...]],
    today: date,
    why: str,
) -> None:
    filed(store, **isins)
    found = await find(shipped_settings, store_worker, Search(answers), today=today)
    assert isinstance(found, str), found
    assert why in found


async def test_the_last_day_a_quarter_serves_and_a_currency_it_does_not_state(
    shipped_settings: ObliskConfig, store_worker: StoreWorker, store: Store
) -> None:
    filed(store, **{ONE: 5})
    search = Search({ONE: (CONID,)})
    last = ENDED + timedelta(days=200)
    assert isinstance(await find(shipped_settings, store_worker, search, today=last), FoundIsin)
    found = await find(shipped_settings, store_worker, search, currency="CAD")
    assert "state no ISIN for AAA in CAD" in str(found)


async def test_without_the_reports_or_the_broker_the_idea_waits(
    shipped_settings: ObliskConfig, store_worker: StoreWorker, store: Store
) -> None:
    found = await find(shipped_settings, store_worker, Search({ONE: (CONID,)}))
    assert "obliskiq sources run stock_isins" in str(found)
    filed(store, **{ONE: 5})
    found = await find(shipped_settings, store_worker, Search({}, down=True))
    assert found == "the broker's contract search could not be asked: the gateway is down"


async def test_a_search_that_reads_no_isin_leaves_real_money_waiting_and_paper_says_so(
    shipped_settings: ObliskConfig, store_worker: StoreWorker, store: Store
) -> None:
    """IBKR documents the search by symbol and by name: on the machine it may read no ISIN."""
    filed(store, **{ONE: 12, TWO: 1})
    blind = Search({}, blind=True)
    found = await find(shipped_settings, store_worker, blind)
    assert found == FoundIsin(
        ONE,
        "12 filers in the funds' reports to the SEC (2026q3); the broker's search reads no ISIN",
    )
    for mode in (ExecutionMode.LIVE_SMALL, ExecutionMode.LIVE):
        waits = await find(shipped_settings, store_worker, blind, mode=mode)
        assert waits == f"the broker's contract search reads no ISIN, so none checks {ONE}"


async def test_paper_guesses_between_no_two_isins_the_broker_cannot_check(
    shipped_settings: ObliskConfig, store_worker: StoreWorker, store: Store
) -> None:
    filed(store, **{ONE: 12, TWO: 2})
    found = await find(shipped_settings, store_worker, Search({}, blind=True))
    assert found == f"the broker's contract search reads no ISIN, so none checks {ONE}, {TWO}"


def test_the_shares_that_check_the_search_are_pinned_and_carry_their_isin(
    shipped_settings: ObliskConfig,
) -> None:
    for symbol in shipped_settings.sources.stocks.isins.controls:
        known = shipped_settings.universe.instrument(symbol)
        assert known is not None
        assert known.conid is not None
        assert known.attributes.isin is not None


# ── the thesis that carries it ──


def listed(store: Store, **changes: Any) -> int:
    """An idea on the share, pinned, from a listing that states no ISIN."""
    share = instrument(
        symbol="AAA",
        candidate_key="sec:1",
        conid=CONID,
        listing_exchange="NYSE",
        currency="USD",
        asset_class=AssetClass.STOCK,
        description="AAA CORP",
        **changes,
    )
    return thesis_repo.insert_thesis(store, thesis(instrument=share), actor="analyst").thesis_id


def approve(store: Store, thesis_id: int, mode: ExecutionMode = ExecutionMode.PAPER) -> None:
    thesis_repo.approve(
        store,
        thesis_id,
        mode=mode,
        size_base=D(125),
        at=NOW,
        actor="thesis book",
        detail="approved",
    )


async def test_a_later_idea_takes_the_isin_its_share_already_trades_under(
    shipped_settings: ObliskConfig, store_worker: StoreWorker, store: Store
) -> None:
    filed(store, **{ONE: 12})
    first = listed(store, isin=TWO)
    search = Search({ONE: (CONID,)})
    found = await find(shipped_settings, store_worker, search)
    assert isinstance(found, FoundIsin)
    assert found.isin == ONE  # a candidate's ISIN is not in the lots yet
    approve(store, first)
    search.asked.clear()
    found = await find(shipped_settings, store_worker, search)
    assert found == FoundIsin(TWO, "an earlier idea on the same contract")
    assert search.asked == []
    # The paper book's is not real money's: that book checks its own.
    found = await find(shipped_settings, store_worker, search, mode=ExecutionMode.LIVE)
    assert isinstance(found, FoundIsin)
    assert found.isin == ONE


def give(
    store: Store, thesis_id: int, isin: str, *, source: str, seen: ThesisInstrument | None = None
) -> ThesisInstrument:
    return thesis_repo.give_isin(
        store, thesis_id, isin, source=source, at=NOW, actor="test", seen=seen
    ).instrument


def instrument_of(store: Store, thesis_id: int) -> ThesisInstrument:
    thesis = thesis_repo.get_thesis(store, thesis_id)
    assert thesis is not None
    return thesis.instrument


def test_the_isin_found_never_replaces_the_owner_s(store: Store) -> None:
    idea = listed(store)
    bare = instrument_of(store, idea)
    found = give(store, idea, ONE, source="12 filers", seen=bare)
    assert (found.isin, found.isin_source) == (ONE, "12 filers")
    owner = give(store, idea, TWO, source="given by hand")  # the owner's replaces the one found
    assert (owner.isin, owner.isin_source) == (TWO, "given by hand")
    for seen in (bare, found):  # whatever the plan saw when it was made
        kept = give(store, idea, ONE, source="12 filers", seen=seen)
        assert (kept.isin, kept.isin_source) == (TWO, "given by hand")
    details = [entry.detail for entry in thesis_repo.log_entries(store, idea)]
    assert details[-2:] == [f"ISIN {ONE} (12 filers)", f"ISIN {TWO} (given by hand)"]


def test_an_approved_idea_s_isin_and_its_source_are_fixed(store: Store) -> None:
    idea = listed(store)
    approve(store, idea)
    kept = give(store, idea, ONE, source="12 filers", seen=instrument_of(store, idea))
    assert (kept.isin, kept.isin_source) == (None, None)
    with pytest.raises(StoreError, match="never change"):
        give(store, idea, ONE, source="12 filers")


def test_the_order_path_describes_a_share_by_the_idea_that_carries_its_isin(store: Store) -> None:
    """An old idea that never had one (it traded in shadow) hid a later one's from the tax lots."""

    def described() -> str | None:
        (share,) = thesis_repo.pinned_shares(store)
        return share.isin

    old = listed(store)
    approve(store, old)
    assert described() is None
    listed(store, isin=ONE)
    assert described() == ONE
    bought = listed(store, isin=TWO)
    approve(store, bought)
    assert described() == TWO  # the one a position can be in
    real = listed(store, isin=ONE)  # the live account's own, whatever paper traded it under
    approve(store, real, ExecutionMode.LIVE_SMALL)
    assert described() == ONE
    assert thesis_repo.get_thesis(store, old).state is ThesisState.APPROVED  # type: ignore[union-attr]
