"""What is left of an answer once simple facts are taken out (H20): the ranks and their clearing.

Both comparisons of the exam on companies' filings use it: :mod:`.read_exam` on every event of a
reading, ranked within each month of filing, and :mod:`.read_forward` on the events known by a day,
ranked among themselves. Values become ranks within their group and are cleared, by least squares
over the same events, of the groups, the kind of event, the industry (two digits of its code, ten
events or more) and the rank of every fact shown, with a mark where one is missing.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Sequence
from typing import Final

import numpy as np
import numpy.typing as npt

from ...store.reading import ReadingEvent
from ..prereg_reading import FACTS

type Floats = npt.NDArray[np.float64]
type Mask = npt.NDArray[np.bool_]

#: An industry is two digits of its code, with this many events.
SIC_SCALE: Final = 100
INDUSTRY_EVENTS: Final = 10
#: Below this share of the largest, a direction of the cleared columns is rounding.
SINGULAR: Final = 1e-8
#: One of this many of the events, those the model likes best.
FIFTH: Final = 5


def average_ranks(values: Floats) -> Floats:
    """Ranks from 1, equal values sharing the mean of theirs."""
    _, place, times = np.unique(values, return_inverse=True, return_counts=True)
    last = np.cumsum(times)
    return np.asarray((last - (times - 1) / 2)[place], dtype=np.float64)


def basis_of(events: Sequence[ReadingEvent], among: Sequence[Mask]) -> Floats:
    """An orthonormal basis of what the ranks are cleared of: the groups the events are ranked in
    (``among``), their kinds, their industries and the ranks of their facts within those groups."""
    many = len(events)
    columns = [mask.astype(float) for mask in among]
    kinds = np.array([event.kind for event in events])
    columns += [(kinds == kind).astype(float) for kind in np.unique(kinds)[1:]]
    sic = np.array([int(event.sic or 0) // SIC_SCALE for event in events])
    for code, count in zip(*np.unique(sic, return_counts=True), strict=True):
        if count >= INDUSTRY_EVENTS:
            columns.append((sic == code).astype(float))
    for fact in FACTS:
        value = np.array([event.facts.get(fact, np.nan) for event in events], float)
        known = np.isfinite(value)
        rank = np.zeros(many)
        for mask in among:
            here = mask & known
            rank[here] = average_ranks(value[here]) / (here.sum() + 1) - 0.5
        columns += [rank] if known.all() else [rank, (~known).astype(float)]
    left, sizes, _ = np.linalg.svd(np.array(columns).T, full_matrices=False)
    return np.asarray(left[:, sizes > SINGULAR * sizes[0]], dtype=np.float64)


def cleared(values: Floats, among: Sequence[Mask], basis: Floats) -> Floats:
    """What is left of the ranks of ``values`` within each group once ``basis`` is taken out."""
    rank = np.zeros(len(values))
    for mask in among:
        many = int(mask.sum())
        rank[mask] = (average_ranks(values[mask]) - (many + 1) / 2) / (many + 1)
    return np.asarray(rank - basis @ (rank @ basis), dtype=np.float64)
