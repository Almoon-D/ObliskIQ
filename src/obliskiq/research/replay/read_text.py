"""The text of a filing as the exam's question shows it (H20): its markup stripped, cut as
registered.

- An 8-K: the report, then its exhibits 99 in their order.
- ``merger`` and ``tender_target``: the main document.
- ``spin`` and ``tender_own``: the longest of its exhibits 99, or the main document when there is
  none.
- ``cluster``: a line for each purchase in the 30 days (date filed, role, shares, price, value; no
  name of a person), then the exhibits 99 of the newest 8-K with results of the 100 days before.

Which documents a filing has, and of what type, is what its index page at EDGAR lists. A document
that is not text (a picture, a PDF) is not read.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import html
import re
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final

from ...data.events.filing_parse import html_text
from ...errors import DataSourceError
from ...store.reading import ReadingEvent
from .read_events import CURRENT_REPORT, RESULTS, WINDOW, Filed, Insiders

#: The table of an index page that lists the documents, and the cells of its rows.
_TABLE: Final = re.compile(r'(?is)<table[^>]*summary="Document Format Files"[^>]*>(.*?)</table>')
_ROW: Final = re.compile(r"(?is)<tr[^>]*>(.*?)</tr>")
_CELL: Final = re.compile(r"(?is)<td[^>]*>(.*?)</td>")
_LINK: Final = re.compile(r'(?i)href="([^"]+)"')
#: The cells of a document's row: its number, what it is, its link, its type and its size.
CELLS: Final = 5
TYPE_CELL: Final = 3
READABLE: Final = (".htm", ".html", ".txt")
EXHIBIT: Final = "EX-99"
#: The kinds whose main document is shown, and those whose longest exhibit is.
MAIN_ALONE: Final = frozenset({"merger", "tender_target"})
LONGEST_EXHIBIT: Final = frozenset({"spin", "tender_own"})
CLUSTER_KIND: Final = "cluster"
#: A cluster shows the results of these many days before it.
RESULTS_BACK: Final = timedelta(days=100)

#: The text of a document, by the filing's number and the document's name.
type Fetch = Callable[[int, str, str], Awaitable[str]]


@dataclass(frozen=True, slots=True)
class Document:
    name: str
    type: str


def index_name(accession: str) -> str:
    """The name of a filing's index page in its folder."""
    return f"{accession}-index.html"


def parse_index(page: str) -> list[Document]:
    """The readable documents a filing's index page lists, in their order: the first is the main
    one. The complete submission, which has no number, is not one of them."""
    table = _TABLE.search(page)
    if table is None:
        raise DataSourceError("the filing's index page lists no documents")
    found = []
    for row in _ROW.findall(table.group(1)):
        cells = _CELL.findall(row)
        if len(cells) != CELLS or not html_text(cells[0]):
            continue
        link = _LINK.search(cells[2])
        name = "" if link is None else html.unescape(link.group(1)).rsplit("/", 1)[-1]
        if name.lower().endswith(READABLE):
            found.append(Document(name, html_text(cells[TYPE_CELL])))
    if not found:
        raise DataSourceError("the filing's index page lists no document that can be read")
    return found


def purchase_lines(insiders: Insiders, cik: int, filed: date) -> str:
    """Every purchase of the cluster that ended on ``filed``, a line each, by the day it was
    filed."""
    near = sorted(
        {
            (day, accession)
            for day, _, accession in insiders.buys.get(cik, ())
            if 0 <= (filed - day).days <= WINDOW
        }
    )
    lines = []
    for day, accession in near:
        for bought in insiders.purchases[accession]:
            shares = "not given" if bought.shares is None else f"{bought.shares:,.0f}"
            price = "not given" if bought.price is None else f"USD {bought.price:,.2f}"
            value = (
                "not given"
                if bought.shares is None or bought.price is None
                else f"USD {bought.shares * bought.price:,.0f}"
            )
            lines.append(
                f"Filed {day.isoformat()}: {bought.role} bought {shares} shares at {price}, "
                f"value {value}"
            )
    return "\n".join(lines)


def results_before(filings: Iterable[Filed], filed: date) -> str | None:
    """The company's newest 8-K with results of the days before ``filed``, that day included."""
    near = [
        (filing.filed, filing.accession)
        for filing in filings
        if filing.form == CURRENT_REPORT
        and RESULTS in filing.items
        and filed - RESULTS_BACK <= filing.filed <= filed
    ]
    return max(near)[1] if near else None


async def _joined(
    fetch: Fetch, cik: int, accession: str, documents: Sequence[Document], characters: int
) -> str:
    """The documents' texts one after another, read until there are enough characters."""
    text = ""
    for document in documents:
        more = html_text(await fetch(cik, accession, document.name))
        text = f"{text}\n\n{more}" if text and more else text + more
        if len(text) >= characters:
            break
    return text


async def filing_text(event: ReadingEvent, fetch: Fetch, *, characters: int) -> str:
    """The text the question shows of an event, cut at ``characters``."""

    async def listed(accession: str) -> list[Document]:
        return parse_index(await fetch(event.cik, accession, index_name(accession)))

    def exhibits(documents: Sequence[Document]) -> list[Document]:
        return [d for d in documents if d.type.upper().startswith(EXHIBIT)]

    if event.kind == CLUSTER_KIND:
        text = event.purchases or ""
        if event.results is not None:
            shown = exhibits(await listed(event.results))
            left = characters - len(text)
            more = await _joined(fetch, event.cik, event.results, shown, left)
            text = f"{text}\n\n{more}" if more else text
    else:
        documents = await listed(event.accession)
        main, others = documents[0], exhibits(documents[1:])
        if event.kind in MAIN_ALONE or (event.kind in LONGEST_EXHIBIT and not others):
            text = await _joined(fetch, event.cik, event.accession, [main], characters)
        elif event.kind in LONGEST_EXHIBIT:
            texts = [html_text(await fetch(event.cik, event.accession, d.name)) for d in others]
            text = max(texts, key=len)
        else:
            text = await _joined(fetch, event.cik, event.accession, [main, *others], characters)
    text = text[:characters].strip()
    if not text:
        raise DataSourceError(f"{event.accession} holds no text that can be read")
    return text
