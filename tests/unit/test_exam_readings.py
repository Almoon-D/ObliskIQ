"""The exams of the analyst's models as the registry records them (``scoreboard/exams.py``;
DECISIONS D232, D234, D235, D242): θ from the locked registration, nothing malformed read as a pass,
and in the exam on companies' filings (H20) no pass without beating the world fund by both of its
comparisons.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from datetime import date
from pathlib import Path
from typing import Any

import pytest
import reading_rig
import yaml
from ranking_rig import HELIUM_ID, LITE_ID, write_registration

from obliskiq.config import ObliskConfig
from obliskiq.errors import PreregistrationError
from obliskiq.research.patterns import REGISTRY_PATH, RegistryError
from obliskiq.scoreboard.exams import exam_readings
from obliskiq.scoreboard.rules import (
    RANKING_PATH,
    READING_FUND_PATH,
    READING_PATH,
    load_locked_fund,
    load_locked_ranking,
    load_locked_reading,
)


def outcome(**models: Any) -> dict[str, Any]:
    names = {"lite": LITE_ID, "helium": HELIUM_ID}
    return {
        "read_on": date(2027, 1, 5),
        "models": {names[name]: reading for name, reading in models.items()},
    }


@pytest.fixture
def root(repo_root: Path, tmp_path: Path) -> Path:
    write_registration(repo_root, tmp_path / RANKING_PATH)
    return tmp_path


def registered(root: Path, **entry: Any) -> Path:
    fields = {
        "id": "analyst-adds-recent",
        "hypothesis": "H19",
        "status": "tested",
        "preregistration": RANKING_PATH.as_posix(),
        **entry,
    }
    other = {"id": "old", "hypothesis": "H1", "outcome": {"decision": "insufficient"}}
    path = root / REGISTRY_PATH
    path.write_text(yaml.safe_dump({"patterns": [other, fields]}), encoding="utf-8")
    return root


def test_each_model_s_reading_with_the_threshold_of_the_registration(root: Path) -> None:
    registered(
        root,
        outcome=outcome(
            lite={"reading": "go_on", "estimate": 0.051},
            helium={"reading": "cannot_tell", "estimate": None},
        ),
    )
    theta = float(load_locked_ranking(root / RANKING_PATH).spec.statistic.theta)
    lite, helium = sorted(exam_readings(root), key=lambda r: r.model_id != LITE_ID)
    assert (lite.exam, lite.model_id, lite.reading) == ("H19", LITE_ID, "go_on")
    assert (lite.estimate, lite.theta, lite.read_on) == (0.051, theta, date(2027, 1, 5))
    assert (lite.passed, helium.passed) == (theta <= 0.051, False)


def test_the_record_cannot_set_its_own_threshold(root: Path) -> None:
    lowered = {"reading": "go_on", "estimate": 0.001, "theta": 0.0001}
    (found,) = exam_readings(registered(root, outcome=outcome(lite=lowered)))
    assert not found.passed


def test_an_exam_still_to_be_read_records_nothing(root: Path) -> None:
    assert exam_readings(registered(root, status="pre-registered")) == []


def test_the_shipped_registry_reads_and_its_models_are_the_configured_ones(
    repo_root: Path, shipped_settings: ObliskConfig
) -> None:
    configured = {model.model_id for model in shipped_settings.llm.models.values()}
    assert {found.model_id for found in exam_readings(repo_root)} <= configured


@pytest.mark.parametrize(
    "broken",
    [
        {"outcome": {"models": {LITE_ID: {"reading": "go_on", "estimate": 1.0}}}},  # no date
        {"outcome": outcome(lite={"reading": "passed", "estimate": 1.0})},  # not a reading
        {"outcome": outcome(lite={"estimate": 1.0})},
        {"outcome": outcome(lite={"reading": "go_on", "estimate": 1.0, "sure": True})},
        {"outcome": outcome(lite="go_on")},
        {"outcome": outcome(lite={"reading": "go_on", "estimate": float("inf")})},
        {"outcome": {"read_on": date(2027, 1, 5), "models": [LITE_ID]}},
        {"outcome": outcome(lite={"reading": "go_on", "estimate": 1.0}), "hypothesis": None},
    ],
)
def test_a_malformed_record_is_refused_and_never_a_pass(root: Path, broken: dict[str, Any]) -> None:
    with pytest.raises(RegistryError, match="analyst-adds-recent cannot be read"):
        exam_readings(registered(root, **broken))


def test_a_registration_changed_after_its_lock_gives_no_reading(root: Path) -> None:
    registered(root, outcome=outcome(lite={"reading": "go_on", "estimate": 0.051}))
    path = root / RANKING_PATH
    path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(PreregistrationError, match="not the text its lock records"):
        exam_readings(root)


def test_a_registration_that_is_gone_is_an_exam_that_cannot_be_read(root: Path) -> None:
    """Never another error: the ideas already held go on being judged by the same survey."""
    registered(root, outcome=outcome(lite={"reading": "go_on", "estimate": 0.051}))
    (root / RANKING_PATH).unlink()
    with pytest.raises(PreregistrationError, match="cannot be read"):
        exam_readings(root)
    (root / REGISTRY_PATH).write_bytes(b"patterns: \xff\xfe")
    with pytest.raises(RegistryError, match="cannot be read"):
        exam_readings(root)


def test_without_the_research_files_the_exams_cannot_be_read(tmp_path: Path) -> None:
    with pytest.raises(RegistryError, match="an installed wheel"):
        exam_readings(None)
    with pytest.raises(RegistryError, match="cannot be read"):
        exam_readings(tmp_path)


# ── the exam on companies' filings (H20) ──


def of_group(read_on: date, **reading: Any) -> dict[str, Any]:
    return {"read_on": read_on, "models": {reading_rig.MODEL_ID: reading}}


def with_filings(repo_root: Path, tmp_path: Path, groups: Any, **entry: Any) -> Path:
    reading_rig.write_registration(repo_root, tmp_path / READING_PATH)
    fields = {"fund_known_then": READING_FUND_PATH.as_posix(), **entry}
    if fields["fund_known_then"] is None:
        del fields["fund_known_then"]
    return registered(
        tmp_path,
        id="analyst-reads-events",
        hypothesis="H20",
        preregistration=READING_PATH.as_posix(),
        outcome={"groups": groups},
        **fields,
    )


BOTH = {"beats_fund": True, "beats_fund_known_then": True}


def test_each_group_has_its_own_day_threshold_and_answer_on_the_fund(
    repo_root: Path, tmp_path: Path
) -> None:
    root = with_filings(
        repo_root,
        tmp_path,
        {
            "all": of_group(date(2027, 2, 8), reading="go_on", estimate=0.12, **BOTH),
            "small": of_group(
                date(2027, 7, 7), reading="go_on", estimate=0.12, **BOTH | {"beats_fund": False}
            ),
        },
    )
    thetas = load_locked_reading(root / READING_PATH).spec.statistic.theta
    first, second = exam_readings(root)
    assert (first.exam, second.exam) == ("H20 (all)", "H20 (small)")
    assert (first.theta, second.theta) == (float(thetas["all"]), float(thetas["small"]))
    assert (first.read_on, second.read_on) == (date(2027, 2, 8), date(2027, 7, 7))
    assert (first.passed, second.passed) == (True, False)


@pytest.mark.parametrize("key", BOTH)
@pytest.mark.parametrize("beats", [None, False, "true", 1])
def test_only_two_plain_yeses_beat_the_fund(
    repo_root: Path, tmp_path: Path, key: str, beats: Any
) -> None:
    """H20's own comparison, and the one on those chosen on their day (D242)."""
    answers = BOTH | {key: beats}
    groups = {"all": of_group(date(2027, 2, 8), reading="go_on", estimate=0.9, **answers)}
    (found,) = exam_readings(with_filings(repo_root, tmp_path, groups))
    assert (found.beats_fund, found.passed) == (False, False)


@pytest.mark.parametrize(
    "groups",
    [
        # Nothing about the fund.
        {"all": of_group(date(2027, 2, 8), reading="go_on", estimate=0.9)},
        # Only one of the two comparisons, whatever it says.
        {"all": of_group(date(2027, 2, 8), reading="go_on", estimate=0.9, beats_fund=True)},
        {"all": of_group(date(2027, 2, 8), reading="go_on", estimate=0.9, beats_fund=False)},
        {
            "all": of_group(
                date(2027, 2, 8), reading="go_on", estimate=0.9, beats_fund_known_then=True
            )
        },
        # A group the registration has no threshold for.
        {"large": of_group(date(2027, 2, 8), reading="go_on", estimate=0.9, **BOTH)},
        {"all": {"models": {reading_rig.MODEL_ID: {"reading": "go_on", **BOTH}}}},
        {"all": of_group(date(2027, 2, 8), reading="passed", estimate=0.9, **BOTH)},
        ["all"],
        None,
    ],
)
def test_a_malformed_record_of_a_group_is_refused(
    repo_root: Path, tmp_path: Path, groups: Any
) -> None:
    with pytest.raises(RegistryError, match="analyst-reads-events cannot be read"):
        exam_readings(with_filings(repo_root, tmp_path, groups))


def test_the_second_comparison_is_read_only_as_it_was_registered(
    repo_root: Path, tmp_path: Path
) -> None:
    groups = {"all": of_group(date(2027, 2, 8), reading="go_on", estimate=0.9, **BOTH)}
    root = with_filings(repo_root, tmp_path, groups)
    assert [found.passed for found in exam_readings(root)] == [True]
    # The entry names none, or something else.
    with pytest.raises(RegistryError, match="analyst-reads-events cannot be read"):
        exam_readings(with_filings(repo_root, tmp_path, groups, fund_known_then=None))
    other = with_filings(repo_root, tmp_path, groups, fund_known_then=READING_PATH.as_posix())
    with pytest.raises(PreregistrationError, match="is not a yardstick of the world fund"):
        exam_readings(other)
    # Its text changed after its lock, or the exam it was registered against did.
    root = with_filings(repo_root, tmp_path, groups)
    path = root / READING_FUND_PATH
    text = path.read_text(encoding="utf-8")
    path.write_text(text + "\n", encoding="utf-8")
    with pytest.raises(PreregistrationError, match="not the text its lock records"):
        exam_readings(root)
    path.write_text(text, encoding="utf-8")
    load_locked_fund(path)
    (root / READING_PATH).write_text("another\n", encoding="utf-8")
    with pytest.raises(PreregistrationError, match="was registered against"):
        load_locked_fund(path)


def test_an_exam_is_read_by_its_own_registration_and_no_other(
    root: Path, repo_root: Path, tmp_path: Path
) -> None:
    """A record in the other exam's shape would leave the fund out."""
    reading_rig.write_registration(repo_root, tmp_path / READING_PATH)
    models = outcome(lite={"reading": "go_on", "estimate": 0.9})
    with pytest.raises(PreregistrationError, match="is not the models' exam's"):
        exam_readings(registered(root, preregistration=READING_PATH.as_posix(), outcome=models))
    with pytest.raises(PreregistrationError, match="the exam on companies' filings"):
        exam_readings(registered(root, outcome={"groups": {"all": models}}))
