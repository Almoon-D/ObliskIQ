"""The exams of the analyst's models, as ``research/pattern_registry.yaml`` records them
(MASTER_PLAN §5.9, §5.19; DECISIONS D232).

A session that reads an exam writes its readings in the exam's entry, in the pull request that adds
its report::

    outcome:
      read_on: 2027-01-05
      models:
        <the model's id>: {reading: go_on, estimate: 0.051}

``reading`` is ``go_on``, ``stop`` or ``cannot_tell``, the registration's own. θ is read from the
registration, whose text must be the one its lock records. Anything that cannot be read raises: a
malformed record is never a pass.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from pathlib import Path

from pydantic import ValidationError

from ..domain.research import ExamReading
from ..research.patterns import REGISTRY_PATH, RegistryError, registry_entries
from .rules import load_locked_ranking


def exam_readings(root: Path | None) -> list[ExamReading]:
    """Every reading of a model the registry under ``root`` records, in its order."""
    if root is None:
        raise RegistryError("no repository holds the research files (an installed wheel)")
    path = root / REGISTRY_PATH
    found: list[ExamReading] = []
    for entry in registry_entries(path):
        outcome = entry.get("outcome")
        if not isinstance(outcome, dict) or "models" not in outcome:
            continue
        try:
            theta = float(
                load_locked_ranking(root / str(entry["preregistration"])).spec.statistic.theta
            )
            found += [
                ExamReading.model_validate(
                    {
                        **reading,
                        "exam": entry["hypothesis"],
                        "model_id": model_id,
                        "theta": theta,
                        "read_on": outcome["read_on"],
                    }
                )
                for model_id, reading in outcome["models"].items()
            ]
        except (KeyError, TypeError, AttributeError, ValidationError) as exc:
            raise RegistryError(
                f"{path}: the exam of entry {entry.get('id')} cannot be read: {exc}"
            ) from None
    return found
