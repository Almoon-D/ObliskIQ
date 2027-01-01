"""The board lots an exchange states share by share (``stocks.lots``; DECISIONS D244, D250).

Two exchanges set each share's lot, and both state it and the ISIN for free. Hong Kong publishes
one workbook. Singapore's own site shows its prices with each lot, and a text file of fixed
columns gives the ISINs. :func:`parse_lots` reads either into :class:`~obliskiq.domain.stocks.
BoardLot` records, the ticker as IBKR and the funds name it (Hong Kong's without its leading
zeros). A share listed without a lot or an ISIN is left out, so what is held of it stands; a list
without the columns configured, or with fewer than ``min_shares`` shares, is refused whole.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from datetime import datetime
from typing import Any

from ...config.schema_sources import LotListConfig, LotPricesConfig, LotWorkbookConfig
from ...domain.stocks import BoardLot
from ...errors import DataSourceError
from ...research.xlsx import read_sheet

#: A share as its list states it: the ticker, the lot and the ISIN, unread.
Stated = tuple[str, str, str]


def parse_lots(
    contents: Sequence[bytes], config: LotListConfig, *, exchange: str, known_at: datetime
) -> list[BoardLot]:
    """The lot of every share the exchange's files (``config.urls``) state one for."""
    if isinstance(config, LotWorkbookConfig):
        stated = _workbook(contents[0], config, exchange)
    else:
        stated = _prices(contents[0], contents[1], config, exchange)
    found: list[BoardLot] = []
    for ticker, lot, isin in stated:
        with suppress(ValueError):
            found.append(
                BoardLot(
                    exchange=exchange,
                    ticker=ticker,
                    lot=int(lot.replace(",", "")),
                    isin=isin,
                    known_at=known_at,
                )
            )
    if len(found) < config.min_shares:
        raise DataSourceError(
            f"{exchange}'s list states the lot of {len(found)} shares, below {config.min_shares}"
        )
    return found


def _require(columns: Iterable[str], names: Sequence[str], exchange: str) -> None:
    missing = [name for name in names if name not in set(columns)]
    if missing:
        raise DataSourceError(f"{exchange}'s list has no column {', '.join(missing)}")


def _workbook(content: bytes, config: LotWorkbookConfig, exchange: str) -> list[Stated]:
    sheet = read_sheet(content, config.sheet)
    header = {str(name): column for column, name in sheet.get(config.header_row, {}).items()}
    _require(header, (config.code, config.category, config.lot, config.isin), exchange)
    found = []
    for number, row in sorted(sheet.items()):
        if number <= config.header_row or row.get(header[config.category]) not in config.categories:
            continue
        code, lot, isin = (
            str(row.get(header[name], "")).strip()
            for name in (config.code, config.lot, config.isin)
        )
        found.append((code.lstrip("0"), lot, isin))
    return found


def _prices(prices: bytes, isins: bytes, config: LotPricesConfig, exchange: str) -> list[Stated]:
    try:
        rows: list[Mapping[str, Any]] = json.loads(prices)["data"]["prices"]
        columns = {name for row in rows for name in row}
    except (ValueError, KeyError, TypeError) as exc:
        raise DataSourceError(f"{exchange}'s price list is not the one configured") from exc
    _require(columns, (config.code, config.category, config.lot), exchange)
    known = _fixed_columns(isins, config, exchange)
    return [
        (str(row[config.code]), str(row.get(config.lot)), known.get(str(row[config.code]), ""))
        for row in rows
        if row.get(config.category) in config.categories and row.get(config.code)
    ]


def _fixed_columns(content: bytes, config: LotPricesConfig, exchange: str) -> dict[str, str]:
    """The ISIN of each ticker: a column starts where its name does in the first line."""
    header, *lines = content.decode("utf-8", errors="replace").splitlines() or [""]
    starts = {m.group(): m.start() for m in re.finditer(r"\S+(?: \S+)*", header)}
    _require(starts, (config.isins_code, config.isin), exchange)
    ends = dict(zip(starts, [*list(starts.values())[1:], None], strict=True))

    def cell(line: str, name: str) -> str:
        return line[starts[name] : ends[name]].strip()

    return {cell(line, config.isins_code): cell(line, config.isin) for line in lines}
