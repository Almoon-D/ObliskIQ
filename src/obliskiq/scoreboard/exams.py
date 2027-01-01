"""The exams of the analyst's models, as ``research/pattern_registry.yaml`` records them
(MASTER_PLAN §5.9, §5.19; DECISIONS D232, D235, D242).

A session that reads an exam writes its readings in the exam's entry, in the pull request that adds
its report::

    outcome:
      read_on: 2027-01-05
      models:
        <the model's id>: {reading: go_on, estimate: 0.051}

The exam on companies' filings (H20) has a reading by group, each with its own day, and says whether
the model's favourites beat the world fund, by its own comparison and by the one on those chosen on
their day (D242; ``null``: not measured, which is no). Real money needs both::

    outcome:
      groups:
        all:
          read_on: 2027-02-08
          models:
            <the model's id>:
              {reading: go_on, estimate: 0.12, beats_fund: true, beats_fund_known_then: true}

``reading`` is ``go_on``, ``stop`` or ``cannot_tell``, the registration's own. θ is read from the
registration, whose text must be the one its lock records. Anything that cannot be read raises: a
malformed record is never a pass.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

from ..domain.research import ExamReading
from ..research.patterns import REGISTRY_PATH, RegistryError, registry_entries
from .rules import load_locked_fund, load_locked_ranking, load_locked_reading

#: The two comparisons with the world fund a reading of H20 is recorded with.
FUND: Final = ("beats_fund", "beats_fund_known_then")


def _readings(
    exam: str, theta: float, outcome: Mapping[str, Any], *, fund: bool
) -> list[ExamReading]:
    """One reading's models. Where the exam asks about the fund, a record without both answers
    raises and only two plain yeses are one."""
    found = []
    for model_id, reading in outcome["models"].items():
        given = dict(reading)
        if fund:
            beats = [given.pop(key) is True for key in FUND]
            given["beats_fund"] = all(beats)
        found.append(
            ExamReading.model_validate(
                {
                    **given,
                    "exam": exam,
                    "model_id": model_id,
                    "theta": theta,
                    "read_on": outcome["read_on"],
                }
            )
        )
    return found


def exam_readings(root: Path | None) -> list[ExamReading]:
    """Every reading of a model the registry under ``root`` records, in its order."""
    if root is None:
        raise RegistryError("no repository holds the research files (an installed wheel)")
    path = root / REGISTRY_PATH
    found: list[ExamReading] = []
    for entry in registry_entries(path):
        outcome = entry.get("outcome")
        if not isinstance(outcome, dict) or not outcome.keys() & {"models", "groups"}:
            continue
        try:
            registration, exam = root / str(entry["preregistration"]), entry["hypothesis"]
            if not isinstance(exam, str):
                raise TypeError("it names no hypothesis")
            if "groups" in outcome:
                thetas = load_locked_reading(registration).spec.statistic.theta
                load_locked_fund(root / str(entry["fund_known_then"]))
                for group, of_group in outcome["groups"].items():
                    found += _readings(
                        f"{exam} ({group})", float(thetas[group]), of_group, fund=True
                    )
            else:
                theta = float(load_locked_ranking(registration).spec.statistic.theta)
                found += _readings(exam, theta, outcome, fund=False)
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            raise RegistryError(
                f"{path}: the exam of entry {entry.get('id')} cannot be read: {exc}"
            ) from None
    return found
