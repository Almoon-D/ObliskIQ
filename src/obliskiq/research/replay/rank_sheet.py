"""The exam's question on one sheet date (H19): the names it draws, the facts it shows, the words.

**The pool** is every name the stock screen ranks as of the sheet date that also has a whole 12-1
return of its own and at least ``MIN_CHANGES`` known daily changes among its last
``VOLATILITY_SESSIONS``. **The draw** orders the pool by a hash of the seed, the date and the
company, so no name is chosen with its outcome known; the first names of that order are asked
about, in batches.

Every fact is read by the end of the sheet date (``grid/stock_screen.py``): what was published
later changes no question. The words are the registration's: a text that differs from the locked
file's is refused (:func:`check_words`).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import hashlib
import json
import math
from collections.abc import Sequence
from datetime import date
from statistics import pstdev
from typing import Final

from pydantic import Field

from ...config.schema import ObliskConfig
from ...domain.base import DomainModel
from ...errors import ReplayRefusedError
from ...grid.stock_screen import ScreenStatus, screen_read, window_return
from ...store import stocks as stocks_repo
from ...store.db import Store
from ...store.ranking import RankedName
from ...store.stocks import HeldBar
from ..prereg_ranking import FACTS, ShownSpec
from .probe import PROBE_LIST_PROMPT, PROBE_LIST_SYSTEM

#: What the registration's prose fixes of the two facts the screen does not hold.
VOLATILITY_SESSIONS: Final = 63
MONTH_SESSIONS: Final = 21
MIN_CHANGES: Final = 41
SESSIONS_A_YEAR: Final = 252
PERCENT: Final = 100.0
MILLION: Final = 1e6
#: The facts shown as ratios; the others are percentages, and the traded value millions.
RATIOS: Final = ("earnings_to_price", "gross_profit_to_assets")
TRADED: Final = "traded_musd"

#: An answer is moved inside these bounds, and asked for with them.
LOW: Final = 0.05
HIGH: Final = 0.95

RANK_SYSTEM: Final = (
    "You are a systematic forecaster of US shares. You answer with one JSON object that matches "
    "the schema you are given, and nothing else."
)
RANK_PROMPT: Final = """\
Today is {date}.

For EACH company below estimate p_beats: the probability that its total return over the next 20
trading sessions is above that of the median company in a list of about 1,300 listed US companies.

Rules:
- Use the data given and what you know about these companies as of the date above. Do not invent
  prices, earnings or news.
- About half the companies beat the median. Stay near 0.50 unless you have a specific reason.
- p_beats lies in [0.05, 0.95], with three decimals. Give two companies the same number only when
  you see no difference between them.
- Answer every id listed, exactly once.

Companies (earnings_to_price and gross_profit_to_assets are ratios; industry_12_1 and mom_12_1 are
the industry's and the company's own return from twelve months to one month ago, last_month its
return over the last 21 sessions and volatility its annualised volatility, all in percent;
traded_musd is its average daily traded value in millions of US dollars):
{rows}"""


class RankAnswerItem(DomainModel):
    id: int
    p_beats: float


class RankAnswer(DomainModel):
    answers: list[RankAnswerItem] = Field(min_length=1)


def _flat(text: str) -> str:
    return " ".join(text.split())


def check_words(body: str) -> None:
    """Refuse a question that is not the registration's, word for word."""
    for what, words in (
        ("system text", RANK_SYSTEM),
        ("question", RANK_PROMPT),
        ("memory system text", PROBE_LIST_SYSTEM),
        ("memory question", PROBE_LIST_PROMPT),
    ):
        if _flat(words) not in _flat(body):
            raise ReplayRefusedError(f"the exam's {what} is not the registered one: nothing asked")


def draw_key(seed: int, day: date, cik: int) -> str:
    return hashlib.sha256(f"{seed}:{day.isoformat()}:{cik}".encode()).hexdigest()


def recent_facts(bars: Sequence[HeldBar]) -> tuple[float, float] | None:
    """A name's last month's return and annualised volatility, from its last bars' known daily
    log changes; ``None`` with too few of them."""
    recent = bars[-VOLATILITY_SESSIONS:]
    changes = [math.log1p(bar.change) for bar in recent if bar.change is not None]
    if len(changes) < MIN_CHANGES:
        return None
    return (
        math.expm1(sum(changes[-MONTH_SESSIONS:])),
        pstdev(changes) * math.sqrt(SESSIONS_A_YEAR),
    )


def pool_at(store: Store, settings: ObliskConfig, *, as_of: date, seed: int) -> list[RankedName]:
    """Every name the exam could draw on ``as_of``, in the draw's order (``place`` from 1)."""
    read = screen_read(store, settings, as_of=as_of)
    if read.screen.status is not ScreenStatus.OK:
        raise ReplayRefusedError(
            f"the stock screen of {as_of.isoformat()} is {read.screen.status.value} "
            f"({read.screen.reason}): load the replay's store first (obliskiq research replay load)"
        )
    ciks = stocks_repo.symbol_ciks(store, as_of=as_of)
    industries = {d.code: d.name for d in settings.sources.stocks.screen.sic_divisions}
    found = []
    for line in read.screen.lines:
        bars = read.bars.get(line.ticker, ())
        momentum = window_return([bar for bar in bars if bar.session <= read.trend_end])
        recent = recent_facts(bars)
        if momentum is None or recent is None:
            continue
        cik = ciks[line.ticker]
        facts = (
            line.earnings_yield,
            line.gross_profitability,
            line.industry_trend,
            momentum,
            *recent,
            read.traded[line.ticker] / MILLION,
        )
        found.append((draw_key(seed, as_of, cik), cik, line, facts))
    return [
        RankedName(
            sheet_date=as_of,
            place=place,
            cik=cik,
            ticker=line.ticker,
            name=line.name,
            industry=industries[line.division],
            score=line.score,
            facts=facts,
        )
        for place, (_, cik, line, facts) in enumerate(sorted(found, key=lambda f: f[0]), start=1)
    ]


def shown_row(item: int, name: RankedName, shown: ShownSpec) -> dict[str, object]:
    row: dict[str, object] = {
        "id": item,
        "ticker": name.ticker,
        "name": name.name,
        "industry": name.industry,
    }
    for fact, value in zip(FACTS, name.facts, strict=True):
        if fact in RATIOS:
            row[fact] = round(value, shown.ratios_decimals)
        elif fact == TRADED:
            row[fact] = round(value, shown.traded_musd_decimals)
        else:
            row[fact] = round(value * PERCENT, shown.percents_decimals)
    return row


def batch_messages(
    names: Sequence[RankedName], *, as_of: date, shown: ShownSpec
) -> list[dict[str, str]]:
    """One batch's question: its names, numbered from 1, with the facts and nothing else."""
    rows = [shown_row(item, name, shown) for item, name in enumerate(names, start=1)]
    text = RANK_PROMPT.format(
        date=as_of.isoformat(), rows=json.dumps(rows, separators=(",", ":"), ensure_ascii=False)
    )
    return [{"role": "system", "content": RANK_SYSTEM}, {"role": "user", "content": text}]


def parse_answers(content: str, *, asked: int, needed: float) -> dict[int, float]:
    """The valid answers of a batch, ``id -> probability`` moved inside the bounds. An id not
    asked, a second answer for one and a value outside 0 to 1 are ignored; ``ValueError`` when
    what is left is under ``needed`` of the batch or the answer is not the schema's JSON."""
    found: dict[int, float] = {}
    for item in RankAnswer.model_validate_json(content).answers:
        if not 1 <= item.id <= asked or item.id in found or not 0 <= item.p_beats <= 1:
            continue
        found[item.id] = min(HIGH, max(LOW, item.p_beats))
    if len(found) < needed * asked:
        raise ValueError(f"only {len(found)} of {asked} names have a valid answer")
    return found
