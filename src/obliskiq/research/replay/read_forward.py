"""The filings H20's model likes best, chosen on their day (DECISIONS D242).

The rule is that of ``research/explore/special_situations/forward.py`` (``Forward``), whose hash the
registration ``analyst-reads-events-forward.md`` fixes. On the day a filing is known, every one of
the reading known by then is taken, that day's included; their answers are ranked among themselves
and cleared of the simple facts; the filing is a pick when what is left of its answer is among the
greatest fifth. No outcome enters the choice and nothing later changes it, so the list could have
been bought.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

import numpy as np

from ...store.reading import ReadingEvent
from ..prereg_forward_fund import ForwardRuleSpec
from .read_measure import FIFTH, basis_of, cleared
from .read_panel import NEW


@dataclass(frozen=True, slots=True)
class Answered:
    """An event with the model's answer, and the day its share is bought at (``None``: no close)."""

    event: ReadingEvent
    p: float
    entry: date | None

    @property
    def known_on(self) -> date | None:
        """Its filing date; a new share's first close, for its facts need that price."""
        return self.entry if self.event.kind in NEW else self.event.filed


def picked(rows: Sequence[Answered], rule: ForwardRuleSpec) -> list[int]:
    """The places of the events picked, each with what was known on its day."""
    days = [row.known_on for row in rows]
    found: list[int] = []
    for today in sorted({day for day in days if day is not None}):
        held = [n for n, day in enumerate(days) if day is not None and day <= today]
        if len(held) < max(rule.least_events, FIFTH):
            continue
        everyone = [np.ones(len(held), bool)]
        basis = basis_of([rows[n].event for n in held], everyone)
        left = cleared(np.array([rows[n].p for n in held]), everyone, basis)
        least = np.sort(left)[-(len(held) // FIFTH)]
        found += [n for n, own in zip(held, left, strict=True) if days[n] == today and own >= least]
    return sorted(found)
