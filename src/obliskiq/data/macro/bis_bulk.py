"""The BIS's bulk files: every series of one dataflow in a zipped CSV, for when its API is down.

The flat layout is read, one observation a row, because it states each series' unit as the API
does. A column is ``CODE:Name`` and so is a coded value (``CH: Switzerland``); the codes are kept.
The columns between ``ACTION`` and ``TIME_PERIOD`` are the dataflow's dimensions, in the order of
the API's series key, so the key declared for a series finds its rows here too. Some dataflows
(the effective exchange rates) state the unit once, on a row without a period whose empty
dimensions mean any. A file unpacks to several hundred megabytes, so it is read as a stream and
only the rows asked for are kept.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import csv
import io
import zipfile
from collections.abc import Collection, Iterator, Sequence
from datetime import date
from typing import Final

from ...errors import UpstreamError
from ...util.numeric import safe_float
from .sdmx import parse_period

ACTION: Final = "ACTION"
PERIOD: Final = "TIME_PERIOD"
VALUE: Final = "OBS_VALUE"
UNIT: Final = "UNIT_MEASURE"

#: One observation: the first day of its period, its value and its unit's code.
type BulkRow = tuple[date, float | None, str | None]


def _code(text: str) -> str:
    return text.partition(":")[0].strip()


def read_bulk(
    content: bytes, keys: Collection[str], *, start: date, what: str
) -> dict[str, list[BulkRow]]:
    """The observations since ``start`` of each series in ``keys`` the file holds, oldest first.
    A series the file does not hold is left out; a file of another shape is refused."""
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            names = archive.namelist()
            if len(names) != 1:
                raise UpstreamError(f"{what} holds {len(names)} files, not one")
            with archive.open(names[0]) as raw:
                text = io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")
                return _read(csv.reader(text), keys, start=start, what=what)
    except (zipfile.BadZipFile, UnicodeDecodeError, csv.Error) as exc:
        raise UpstreamError(f"{what} is not a zipped CSV: {exc}") from exc


def _read(
    rows: Iterator[list[str]], keys: Collection[str], *, start: date, what: str
) -> dict[str, list[BulkRow]]:
    header = [_code(name) for name in next(rows, [])]
    missing = [name for name in (ACTION, PERIOD, VALUE, UNIT) if name not in header]
    if missing:
        raise UpstreamError(f"{what} has no column {', '.join(missing)}")
    first, period, value, unit = (
        header.index(ACTION) + 1,
        header.index(PERIOD),
        header.index(VALUE),
        header.index(UNIT),
    )
    wanted = {tuple(key.split(".")): key for key in keys}
    found: dict[str, list[BulkRow]] = {}
    stated: dict[str, str] = {}
    for row in rows:
        if len(row) != len(header):
            raise UpstreamError(f"{what} has a row of {len(row)} columns, not {len(header)}")
        dimensions = tuple(map(_code, row[first:period]))
        if not row[period]:
            if row[unit]:
                stated |= dict.fromkeys(_matching(dimensions, wanted), _code(row[unit]))
            continue
        key = wanted.get(dimensions)
        if key is None:
            continue
        held = found.setdefault(key, [])
        reference = parse_period(row[period])
        if reference is not None and reference >= start:
            held.append((reference, safe_float(row[value], None), _code(row[unit]) or None))
    return {
        key: sorted(
            ((day, number, code or stated.get(key)) for day, number, code in held),
            key=lambda row: row[0],
        )
        for key, held in found.items()
    }


def _matching(dimensions: Sequence[str], wanted: dict[tuple[str, ...], str]) -> list[str]:
    """The series a row of the file describes: an empty dimension is any."""
    return [
        key
        for codes, key in wanted.items()
        if len(codes) == len(dimensions)
        and all(own in ("", code) for own, code in zip(dimensions, codes, strict=True))
    ]
