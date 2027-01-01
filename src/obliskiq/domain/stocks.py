"""What the stock collector keeps for the thesis book's stock screen (MASTER_PLAN §5.5; DECISIONS
D180): the SEC's listings, snapshot by snapshot, the names that left them, each company's SIC,
the XBRL frame values the screen reads, and Yahoo's daily bars; and, for the shares listed
elsewhere, their listing, their annual accounts (DECISIONS D241) and, where each has its own, their
board lot (D244); and the ISINs the funds state to the SEC for both (D248).

Every record carries ``known_at``, the instant it was collected: a read as of a date sees only
what had been collected by its end. Nothing here is a price history before the first run.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from datetime import date

from pydantic import Field, NonNegativeFloat, PositiveInt

from .base import CountryCode, CurrencyCode, DomainModel, NonEmptyText, UtcDatetime
from .calendar import Mic
from .tax import Isin


class StockListing(DomainModel):
    """One ticker the SEC lists for a company on a kept exchange."""

    cik: PositiveInt
    ticker: NonEmptyText
    name: NonEmptyText
    #: The SEC's own word for the exchange (``NYSE``, ``Nasdaq``).
    exchange: NonEmptyText
    #: The venue that exchange trades on (``XNYS``).
    venue: Mic


class ListingSnapshot(DomainModel):
    """One read of the SEC's listings: when, how many names it kept, and what was downloaded."""

    snapshot_id: PositiveInt
    known_at: UtcDatetime
    listed: PositiveInt
    content_sha256: NonEmptyText


class LeftListing(DomainModel):
    """A ticker in one snapshot and absent from the next: it left the SEC's list. Never a
    delisting return, never a price."""

    cik: PositiveInt
    ticker: NonEmptyText
    #: The last snapshot that listed it, and the first that did not.
    last_seen_at: UtcDatetime
    left_at: UtcDatetime


class StockFact(DomainModel):
    """One value of an XBRL frame for one company, as read on ``known_at``. A later read that
    differs is a new record; nothing is overwritten."""

    cik: PositiveInt
    #: The screen's input (``earnings_per_share``, ``gross_profit``, ``assets``).
    input: NonEmptyText
    #: The frame's calendar period (``CY2025``, ``CY2026Q3I``).
    period: NonEmptyText
    #: The day the reported period ended.
    period_end: date
    value: float
    accession: NonEmptyText
    known_at: UtcDatetime


class StockAbroad(DomainModel):
    """A share listed outside the SEC's exchanges, as the newest holdings files of the universe's
    funds name it (``data/stocks/abroad.py``)."""

    #: Yahoo's symbol (``7203.T``): what its bars are stored under and what the sheet calls it.
    symbol: NonEmptyText
    #: The exchange's own ticker, and that exchange as IBKR names it.
    ticker: NonEmptyText
    exchange: NonEmptyText
    venue: Mic
    currency: CurrencyCode
    name: NonEmptyText
    #: The company, whatever its share classes and listings (``Holding.candidate_key``).
    company: NonEmptyText
    #: The grid's sector and the issuer's country, as the fund states them.
    sector: NonEmptyText
    country: CountryCode
    #: The board lot its exchange states for it, and its ISIN there; ``None`` on an exchange with
    #: no list of them (``sources.stocks.lots``): its venue's lot counts.
    lot: PositiveInt | None = None
    isin: Isin | None = None


class BoardLot(DomainModel):
    """The lot one share trades in and its ISIN, as its exchange's own list stated them on
    ``known_at``. A later list that differs is a new record."""

    #: The exchange as IBKR names it, and the share's ticker there.
    exchange: NonEmptyText
    ticker: NonEmptyText
    lot: PositiveInt
    isin: Isin
    known_at: UtcDatetime


class IsinDataSet(DomainModel):
    """One quarter's Form N-PORT reports, as the SEC published them and as read on ``known_at``."""

    #: The quarter, as the SEC names it (``2026q3``), and its last day.
    data_set: NonEmptyText
    ended_on: date
    known_at: UtcDatetime


class FiledIsin(DomainModel):
    """One ISIN the funds state for a ticker held in a currency, and how many registrants do."""

    #: Without punctuation or country code (``BRKB``).
    ticker: NonEmptyText
    currency: CurrencyCode
    isin: Isin
    filers: PositiveInt


class StockAccount(DomainModel):
    """One of the screen's inputs from a company's annual accounts as Yahoo serves them, read on
    ``known_at``, in the accounts' currency. A later read that differs is a new record."""

    symbol: NonEmptyText
    input: NonEmptyText
    period_end: date
    currency: CurrencyCode
    value: float
    known_at: UtcDatetime


class StockBar(DomainModel):
    """One session of a listed name as Yahoo served it: the close (split-adjusted as of the
    read), the volume, and the session's total return from the session before it, computed from
    the adjusted closes of one answer (``None`` when the answer held no session before it)."""

    symbol: NonEmptyText
    session: date
    close: float = Field(gt=0)
    volume: NonNegativeFloat | None
    change: float | None = Field(default=None, gt=-1)
    known_at: UtcDatetime
