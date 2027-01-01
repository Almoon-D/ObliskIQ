"""The ISIN of a share a thesis names from a listing that states none (MASTER_PLAN §5.5; DECISIONS
D195, D248): a US stock, or a share abroad.

The tax lots are kept by ISIN (D161), so on paper and live an idea waits for one. The owner's
(``obliskiq idea isin``) always wins. Without it, :class:`IsinFinder` takes the one an approved
thesis of the same book already trades the contract under, or else:

1. every ISIN that ``stocks.isins.min_filers`` registrants or more state to the SEC for the share's
   ticker and currency, in the newest quarter held (``data/stocks/isins.py``), while that quarter
   ended at most ``max_age_days`` ago;
2. asked of the broker's contract search one by one: exactly one must answer the contract the
   thesis is pinned to. A ticker is shared by companies, and the same ISIN by a company's listings:
   the broker says which of them is this share's.

IBKR documents its search by symbol and by name, not by ISIN. When it answers nothing at all, the
universe's own shares are asked (``controls``): if it answers none of those either, it reads no
ISIN and can neither confirm nor deny one. Paper, whose lots are no tax, then takes the ISIN if the
funds state only one, and its source says that the broker did not check it. Real money waits, and
looks again for an idea that carries such an ISIN.

Anything else leaves the idea waiting, and says which check failed. It only reads: the ISIN is
stored by whoever applies the plan.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from dataclasses import dataclass
from datetime import date, timedelta

from ..config.schema import ObliskConfig
from ..data.stocks.isins import filed_ticker
from ..domain.orders import ExecutionMode
from ..domain.thesis import UNCHECKED_ISIN
from ..errors import ObliskError
from ..ibkr.client import Secdef
from ..store import stocks as stocks_repo
from ..store import theses as thesis_repo
from ..store.worker import StoreWorker


@dataclass(frozen=True, slots=True)
class FoundIsin:
    """An ISIN and who states it."""

    isin: str
    source: str


class IsinFinder:
    """Finds a pinned share's ISIN, or says why it has none."""

    def __init__(self, settings: ObliskConfig, *, worker: StoreWorker, secdef: Secdef) -> None:
        self._config = settings.sources.stocks.isins
        self._universe = settings.universe
        self._worker = worker
        self._secdef = secdef

    async def find(
        self, *, conid: int, symbol: str, currency: str, mode: ExecutionMode, today: date
    ) -> FoundIsin | str:
        """The ISIN of the contract ``conid``, traded as ``symbol`` in ``currency``."""
        traded = await self._worker.run(thesis_repo.traded_isin, conid, mode)
        if traded is not None:
            return FoundIsin(traded, "an earlier idea on the same contract")
        ticker = filed_ticker(symbol)
        held = await self._worker.run(
            stocks_repo.filed_isins, ticker=ticker, currency=currency, as_of=today
        )
        if held is None:
            return "no quarter of the funds' reports is held (obliskiq sources run stock_isins)"
        data_set, filed = held
        reports = f"the funds' reports to the SEC ({data_set.data_set})"
        if today - data_set.ended_on > timedelta(days=self._config.max_age_days):
            return f"{reports} are older than {self._config.max_age_days} days"
        if not filed:
            return f"{reports} state no ISIN for {ticker} in {currency}"
        agreed = [one for one in filed if one.filers >= self._config.min_filers]
        if not agreed:
            return (
                f"{reports} state {filed[0].isin} for {ticker} in {currency}, and only "
                f"{filed[0].filers} filer does"
            )
        found = [FoundIsin(one.isin, f"{one.filers} filers in {reports}") for one in agreed]
        try:
            answers = {one.isin: await self._conids(one.isin) for one in found}
            reads = any(answers.values()) or await self.reads_isins()
        except ObliskError as exc:
            return f"the broker's contract search could not be asked: {exc}"
        if not reads:
            if mode is ExecutionMode.PAPER and len(found) == 1:
                (one,) = found
                return FoundIsin(one.isin, f"{one.source}; {UNCHECKED_ISIN}")
            stated = ", ".join(one.isin for one in found)
            return f"the broker's contract search reads no ISIN, so none checks {stated}"
        confirmed = [one for one in found if conid in answers[one.isin]]
        if len(confirmed) == 1:
            return confirmed[0]
        few = "does not answer" if not confirmed else "answers more than one ISIN with"
        said = "; ".join(
            f"{isin}: {', '.join(map(str, conids)) or 'nothing'}"
            for isin, conids in answers.items()
        )
        return f"the broker's contract search {few} conid {conid} ({said})"

    async def reads_isins(self) -> bool:
        """Whether the broker's contract search answers any of the ``controls`` by its ISIN."""
        for symbol in self._config.controls:
            known = self._universe.instrument(symbol)
            isin = None if known is None else known.attributes.isin
            if known is not None and isin is not None and known.conid in await self._conids(isin):
                return True
        return False

    async def _conids(self, isin: str) -> list[int]:
        return [match.conid for match in await self._secdef.search(isin)]
