"""The board lots an exchange states share by share (``stocks.lots``; DECISIONS D242).

Hong Kong sets each share's lot, and publishes every security's lot and ISIN in one free workbook.
:func:`parse_lots` reads it into :class:`~obliskiq.domain.stocks.BoardLot` records, the ticker
without its leading zeros, as IBKR and the funds name it. A share listed without a lot or an ISIN
is left out, so what is held of it stands; a workbook without the columns configured, or with
fewer than ``min_shares`` shares, is refused whole.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from contextlib import suppress
from datetime import datetime

from ...config.schema_sources import LotListConfig
from ...domain.stocks import BoardLot
from ...errors import DataSourceError
from ...research.xlsx import read_sheet


def parse_lots(
    content: bytes, config: LotListConfig, *, exchange: str, known_at: datetime
) -> list[BoardLot]:
    """The lot of every share the exchange's workbook states one for."""
    sheet = read_sheet(content, config.sheet)
    header = {name: column for column, name in sheet.get(config.header_row, {}).items()}
    missing = [
        name
        for name in (config.code, config.category, config.lot, config.isin)
        if name not in header
    ]
    if missing:
        raise DataSourceError(f"{exchange}'s list has no column {', '.join(missing)}")
    wanted = set(config.categories)
    found: list[BoardLot] = []
    for number, row in sorted(sheet.items()):
        if number <= config.header_row or row.get(header[config.category]) not in wanted:
            continue
        code, lot, isin = (
            str(row.get(header[name], "")).strip()
            for name in (config.code, config.lot, config.isin)
        )
        with suppress(ValueError):
            found.append(
                BoardLot(
                    exchange=exchange,
                    ticker=code.lstrip("0"),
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
