"""What the analyst's models add to the facts they are shown (H19): the registration and its
dates, the draw and its point in time, the question's words, the measure by hand and against the
exploration's, the three readings on both sides of θ and zero, the run (the first check and its
fallback, a refused call, the second turn, the cap), the report's words and the record kept out of
every other registration's reads.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import copy
import dataclasses
import importlib.util
import io
import json
import random
import shutil
import subprocess
import sys
from collections.abc import AsyncIterator, Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
import respx
from pydantic import ValidationError
from tests.support.ranking_rig import (
    HELIUM,
    HELIUM_ID,
    LITE,
    LITE_ID,
    NOW,
    is_memory,
    names_on,
    oracle,
    recall,
    reply,
    seed_exam,
    small_front,
    small_spec,
    write_registration,
)
from tests.support.stock_rig import AS_OF, seed_screen

from obliskiq.cli import replay as cli
from obliskiq.cli.app import run
from obliskiq.config import ObliskConfig
from obliskiq.domain.research import Frequency, Observation, PointInTime, ResearchSeries, Vendor
from obliskiq.domain.sources import ExtractionStatus
from obliskiq.domain.stocks import StockBar, StockFact, StockListing
from obliskiq.env import variable_names
from obliskiq.errors import PreregistrationError, ReplayRefusedError
from obliskiq.llm.transport import cost_usd
from obliskiq.quant.inference import MeanEstimate
from obliskiq.research.decide import Outcome
from obliskiq.research.prereg_ranking import FACTS, AnalystRankingSpec
from obliskiq.research.replay import rank_sheet
from obliskiq.research.replay.plan import cutoff_day, sheet_dates
from obliskiq.research.replay.prices import Sessions, stock_histories
from obliskiq.research.replay.probe import Probe, Question
from obliskiq.research.replay.rank_grade import (
    FIFTH,
    Answered,
    ModelResult,
    RankBook,
    RankGrader,
    Week,
    adds,
    adds_to_two,
    best_fifth,
    cleared_correlation,
    is_remembering,
    leak_of,
    outcome_of,
    over_momentum,
    over_screen,
    read,
)
from obliskiq.research.replay.rank_report import _Words, cost_lines, plain, proposals, report_text
from obliskiq.research.replay.rank_run import (
    Batch,
    Ranker,
    batches_of,
    check_models,
    model_state,
    names_a_batch,
    prepare,
    probe_questions,
    probe_rules,
)
from obliskiq.research.replay.rank_sheet import (
    batch_messages,
    check_words,
    draw_key,
    parse_answers,
    pool_at,
    recent_facts,
)
from obliskiq.scoreboard.rules import (
    RANKING_PATH,
    REPLAY_PATH,
    load_locked_ranking,
    load_locked_replay,
)
from obliskiq.store import Store, open_replay_store
from obliskiq.store import ranking as ranking_repo
from obliskiq.store import replay as replay_repo
from obliskiq.store import stocks as stocks_repo
from obliskiq.store.ranking import RankedName, RankingCall
from obliskiq.store.research import replace_research_series
from obliskiq.store.stocks import HeldBar
from obliskiq.store.worker import StoreWorker

COMPLETIONS = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
KEYS = {"gemini": "test-key-not-a-secret"}
SHEET = date(2025, 3, 3)
CONTROL = date(2023, 12, 11)
THETA = 0.046


@pytest.fixture(scope="module")
def locked(repo_root: Path) -> AnalystRankingSpec:
    return load_locked_ranking(repo_root / RANKING_PATH).spec


@pytest.fixture(scope="module")
def spec(repo_root: Path) -> AnalystRankingSpec:
    return small_spec(repo_root)


@pytest.fixture
def replay_store(tmp_path: Path, shipped_settings: ObliskConfig) -> Store:
    store = open_replay_store(shipped_settings, tmp_path)
    yield store  # type: ignore[misc]
    store.close()


@pytest.fixture
async def worker(
    replay_store: Store, shipped_settings: ObliskConfig, tmp_path: Path
) -> AsyncIterator[StoreWorker]:
    found = StoreWorker(lambda: open_replay_store(shipped_settings, tmp_path))
    yield found
    await found.aclose()


def capped(settings: ObliskConfig, usd: float) -> ObliskConfig:
    return settings.model_copy(
        update={
            "llm": settings.llm.model_copy(
                update={"replay": settings.llm.replay.model_copy(update={"max_usd": usd})}
            ),
            "http": settings.http.model_copy(update={"retries": 0}),
        }
    )


def one_sheet_a_side(spec: AnalystRankingSpec, *, before: date, after: date) -> AnalystRankingSpec:
    """The exam on a single sheet of each side, which no registration could validate."""

    def only(day: date) -> dict[str, Any]:
        return {"first": day, "last": day, "sheets": 1}

    dates = spec.dates.model_copy(
        update={
            "before": spec.dates.before.model_copy(update=only(before)),
            "after": spec.dates.after.model_copy(update=only(after)),
        }
    )
    return spec.model_copy(update={"dates": dates})


# ── the registration ──


def test_the_locked_registration_is_what_the_code_asks(
    repo_root: Path, locked: AnalystRankingSpec, shipped_settings: ObliskConfig
) -> None:
    prereg = load_locked_ranking(repo_root / RANKING_PATH)
    check_words(prereg.body)
    check_models(locked, shipped_settings)
    assert [m.name for m in locked.models] == [LITE, HELIUM]
    assert locked.cutoff == "2026-03"
    first, fallback = batches_of(locked, "first"), batches_of(locked, "fallback")
    assert len(first) == len(fallback) == 29 + 29 * 4  # a control sheet is one batch
    assert (names_a_batch(locked, "first"), names_a_batch(locked, "fallback")) == (120, 80)
    assert first[0] == Batch(date(2023, 10, 30), 1)  # the control first
    assert first[28:31] == (
        Batch(date(2024, 11, 25), 1),
        Batch(date(2026, 5, 4), 1),
        Batch(date(2026, 5, 4), 2),
    )
    assert shipped_settings.llm.replay.max_usd == 0  # nothing is spent until the owner says so


def test_the_exams_it_replaced_stay_readable_and_are_never_asked(
    repo_root: Path, shipped_settings: ObliskConfig
) -> None:
    replaced = load_locked_ranking(repo_root / RANKING_PATH.with_name("analyst-adds.md"))
    spec = replaced.spec
    assert names_a_batch(spec, "fallback") == names_a_batch(spec, "first") == 40
    assert (spec.probe.questions_a_call, spec.probe.min_call_answers) == (1, 1)
    with pytest.raises(ReplayRefusedError, match="memory system text is not the registered one"):
        check_words(replaced.body)
    replaced = load_locked_ranking(repo_root / RANKING_PATH.with_name("analyst-adds-sheet.md"))
    assert len(batches_of(replaced.spec, "first")) == 129  # as many names on every sheet
    for exam in (spec, replaced.spec):  # both took January 2025 for a cutoff Google puts later
        with pytest.raises(ReplayRefusedError, match=r"2026-03 \(stated\) is not the registered"):
            check_models(exam, shipped_settings)


def test_the_dates_are_the_registered_rule_s(
    repo_root: Path, locked: AnalystRankingSpec, shipped_settings: ObliskConfig
) -> None:
    replay = load_locked_replay(repo_root / REPLAY_PATH).spec
    after, before = locked.dates.after, locked.dates.before
    margin = timedelta(days=replay.dates.margin_days)
    earliest = cutoff_day(locked.cutoff) + margin
    assert after.first.weekday() == 0
    assert earliest <= after.first < earliest + timedelta(days=7)
    registered = locked.models[0].cutoff_read
    sessions = Sessions(shipped_settings.llm.replay.session_venue, before.first, registered)
    days = locked.outcome.horizon_sessions
    ends = [sessions.horizon(day, days) for day in after.days]
    assert all(end is not None for end in ends)
    assert before.days == sheet_dates(replay, replay.segments[0]).before[1::2][-before.sheets :]
    assert locked.outcome.horizon_sessions == replay.outcome.horizon_sessions
    assert locked.outcome.max_mark_age_days == replay.outcome.max_mark_age_days
    assert float(replay.probe.alpha) == float(locked.statistic.alpha)


def _set(path: str, value: Any) -> Callable[[dict[str, Any]], None]:
    def change(data: dict[str, Any]) -> None:
        *parents, last = path.split(".")
        for key in parents:
            data = data[key]
        data[last] = value

    return change


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (_set("dates.after.sheets", 29), "end on"),
        (_set("dates.before.first", date(2025, 3, 10)), "end on"),
        (_set("question.names_a_batch", 7), "whole batches"),
        (_set("question.fallback.names_a_batch", 7), "20 names a sheet are not whole batches"),
        (_set("question.fallback.names_a_sheet", 80), "no more names than the first"),
        (_set("question.control_names_a_sheet", 30), "30 names a sheet are not whole batches"),
        (_set("question.control_names_a_sheet", 60), "a control sheet asks about no more names"),
        (_set("probe.questions_a_call", 3), "2 questions a quarter are not whole calls"),
        (_set("question.facts", list(FACTS[1:])), "in that order"),
        (_set("question.first_check.min_valid", 9), "more valid batches"),
        (_set("question.output_tokens", {LITE: 100}), "the question gives an output allowance"),
        (_set("probe.output_tokens", {LITE: 1, "other": 1}), "the probe gives an output"),
        (_set("statistic.cleared_of", ["batch"]), "cleared of the batch and of every fact"),
        (_set("outcome.min_graded_a_sheet", 21), "more graded names than the fallback"),
        (_set("statistic.min_weeks", 27), "more weeks than a side has"),
        (_set("power.difference_at_half", "0.1"), "no later than four times in five"),
        (_set("readings", ["go_on", "stop"]), "the readings are"),
        (_set("never", ["capital"] * 8), "reaches no capital"),
    ],
)
def test_the_registration_refuses_an_incoherent_text(
    repo_root: Path, change: Callable[[dict[str, Any]], None], message: str
) -> None:
    data = copy.deepcopy(small_front(repo_root))
    change(data)
    with pytest.raises(ValidationError, match=message):
        AnalystRankingSpec.model_validate(data)


def test_the_registration_s_windows_and_models_are_apart_and_alike(repo_root: Path) -> None:
    data = small_front(repo_root)
    data["dates"]["before"] = data["dates"]["after"]
    with pytest.raises(ValidationError, match="the control ends before"):
        AnalystRankingSpec.model_validate(data)
    data = small_front(repo_root)
    data["models"][1]["training_cutoff"] = "2025-02"
    with pytest.raises(ValidationError, match="one cutoff's"):
        AnalystRankingSpec.model_validate(data)
    data = small_front(repo_root)
    data["models"].append(data["models"][0])
    with pytest.raises(ValidationError, match="registered once"):
        AnalystRankingSpec.model_validate(data)


def test_another_kind_or_an_unlocked_text_is_refused(repo_root: Path, tmp_path: Path) -> None:
    with pytest.raises(PreregistrationError, match="not the models' exam"):
        load_locked_ranking(repo_root / REPLAY_PATH)
    copied = tmp_path / "analyst-adds-recent.md"
    copied.write_bytes((repo_root / RANKING_PATH).read_bytes())
    with pytest.raises(PreregistrationError, match="no readable lock"):
        load_locked_ranking(copied)


def test_a_model_configured_unlike_its_registration_is_refused(
    spec: AnalystRankingSpec, shipped_settings: ObliskConfig
) -> None:
    models = dict(shipped_settings.llm.models)
    models[LITE] = models[LITE].model_copy(update={"model_id": "gemini-flash-lite-latest"})
    settings = shipped_settings.model_copy(
        update={"llm": shipped_settings.llm.model_copy(update={"models": models})}
    )
    with pytest.raises(ReplayRefusedError, match="the exam is refused: gemini_flash_lite_35 is"):
        check_models(spec, settings)


# ── the question ──


def test_what_is_published_after_the_sheet_changes_no_question(
    store: Store, shipped_settings: ObliskConfig, locked: AnalystRankingSpec
) -> None:
    seed_screen(store)
    before = pool_at(store, shipped_settings, as_of=AS_OF, seed=17)
    assert {n.ticker for n in before} == {"AAA", "BBB", "CCC"}  # ranked, with every fact
    assert [n.place for n in before] == [1, 2, 3]
    assert [n.cik for n in before] == sorted(
        (n.cik for n in before), key=lambda cik: draw_key(17, AS_OF, cik)
    )
    aaa = next(n for n in before if n.ticker == "AAA")
    facts = dict(zip(FACTS, aaa.facts, strict=True))
    assert facts["earnings_to_price"] == pytest.approx(5 / 50)
    assert facts["gross_profit_to_assets"] == pytest.approx(0.4)
    assert facts["last_month"] == pytest.approx(1.001**21 - 1)
    assert facts["volatility"] == pytest.approx(0.0, abs=1e-9)
    assert facts["traded_musd"] == pytest.approx(50.0)
    assert facts["mom_12_1"] == pytest.approx(facts["industry_12_1"])  # its industry moves alike
    asked = batch_messages(before, as_of=AS_OF, shown=locked.question.shown)
    later = datetime(2026, 11, 18, 21, 0, tzinfo=UTC)
    stocks_repo.save_facts(
        store,
        [
            StockFact(
                cik=1,
                input="earnings_per_share",
                period="CY2025",
                period_end=date(2026, 9, 30),
                value=50.0,
                accession="0000000000-26-000002",
                known_at=later,
            )
        ],
    )
    stocks_repo.save_bars(
        store,
        [
            StockBar(
                symbol="AAA",
                session=AS_OF,
                close=1.0,
                volume=1.0,
                change=0.5,
                known_at=later,
            )
        ],
    )
    again = pool_at(store, shipped_settings, as_of=AS_OF, seed=17)
    assert again == before
    assert batch_messages(again, as_of=AS_OF, shown=locked.question.shown) == asked


def test_a_sheet_that_cannot_be_drawn_refuses_the_exam(
    store: Store, shipped_settings: ObliskConfig, spec: AnalystRankingSpec
) -> None:
    said: list[str] = []
    with pytest.raises(ReplayRefusedError, match=r"is no_data .*replay load"):
        prepare(store, shipped_settings, spec, tell=said.append)
    seed_screen(store)
    one = one_sheet_a_side(spec, before=AS_OF, after=AS_OF)
    with pytest.raises(ReplayRefusedError, match="only 3 names can be drawn on 2026-11-17, 40"):
        prepare(store, shipped_settings, one, tell=said.append)
    assert said == []
    assert ranking_repo.named_sheets(store, spec.id) == set()


def test_a_name_with_too_few_known_changes_is_not_drawn(
    store: Store, shipped_settings: ObliskConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_screen(store)
    monkeypatch.setattr(rank_sheet, "MIN_CHANGES", rank_sheet.VOLATILITY_SESSIONS + 1)
    assert pool_at(store, shipped_settings, as_of=AS_OF, seed=17) == []


def test_the_names_of_a_sheet_are_drawn_once(
    store: Store, shipped_settings: ObliskConfig, spec: AnalystRankingSpec
) -> None:
    seed_screen(store)
    question = spec.question.model_copy(update={"names_a_sheet": 3})
    one = one_sheet_a_side(spec, before=AS_OF, after=AS_OF)
    one = one.model_copy(update={"question": question})
    said: list[str] = []
    with pytest.raises(Exception, match="UNIQUE"):  # one date on both sides is one sheet
        prepare(store, shipped_settings, one, tell=said.append)
    assert prepare(store, shipped_settings, one, tell=said.append) == 0
    assert said == ["names drawn for 2026-11-17 (1 of 2): 3"]
    held = ranking_repo.names_of(store, spec.id, AS_OF)
    assert held == pool_at(store, shipped_settings, as_of=AS_OF, seed=17)
    assert ranking_repo.names_of(store, spec.id, AS_OF, first=2) == held[:2]


def test_the_question_shows_the_facts_rounded_and_nothing_else(locked: AnalystRankingSpec) -> None:
    name = RankedName(
        sheet_date=SHEET,
        place=1,
        cik=7,
        ticker="ABC",
        name="Ábc Corp",
        industry="Mining",
        score=0.9,
        facts=(0.04567, 0.3, 0.1234, -0.5, 0.0101, 0.35678, 12.345),
    )
    system, user = batch_messages([name], as_of=SHEET, shown=locked.question.shown)
    assert system["role"] == "system"
    text = user["content"]
    assert text.startswith("Today is 2025-03-03.\n\nFor EACH company below estimate p_beats")
    assert json.loads(text[text.rindex("\n") + 1 :]) == [
        {
            "id": 1,
            "ticker": "ABC",
            "name": "Ábc Corp",
            "industry": "Mining",
            "earnings_to_price": 0.046,
            "gross_profit_to_assets": 0.3,
            "industry_12_1": 12.3,
            "mom_12_1": -50.0,
            "last_month": 1.0,
            "volatility": 35.7,
            "traded_musd": 12.3,
        }
    ]
    assert "0.9" not in text.replace("0.95", "")  # the screen's score is not shown


def test_words_that_are_not_the_registered_ones_are_refused(repo_root: Path) -> None:
    body = load_locked_ranking(repo_root / RANKING_PATH).body
    check_words(body)
    with pytest.raises(ReplayRefusedError, match="the exam's question is not the registered one"):
        check_words(body.replace("Stay near 0.50", "Stay near 0.60"))
    with pytest.raises(ReplayRefusedError, match="system text"):
        check_words(body.replace("systematic forecaster", "bold forecaster"))
    with pytest.raises(ReplayRefusedError, match="memory question"):
        check_words(body.replace("closed higher\n{sessions}", "closed lower\n{sessions}"))
    with pytest.raises(ReplayRefusedError, match="memory system text"):
        check_words(body.replace("past price moves", "future price moves"))


def test_the_last_month_and_the_volatility_need_known_changes() -> None:
    def bars(changes: list[float | None]) -> list[HeldBar]:
        first = date(2025, 1, 1)
        return [HeldBar("A", first + timedelta(days=n), 1.0, 1.0, c) for n, c in enumerate(changes)]

    alternating: list[float | None] = [0.01 if n % 2 else -0.01 for n in range(63)]
    found = recent_facts(bars([5.0, *alternating]))  # the change before the last 63 is not read
    assert found is not None
    assert found[1] == pytest.approx(float(np.std(np.log1p(alternating))) * 252**0.5)
    assert found[0] == pytest.approx(float(np.prod(1 + np.array(alternating[-21:]))) - 1)
    assert recent_facts(bars([None] * 22 + alternating[:41])) is not None
    assert recent_facts(bars([None] * 23 + alternating[:40])) is None


def test_the_valid_answers_of_a_batch() -> None:
    def answers(*pairs: tuple[int, float]) -> str:
        return json.dumps({"answers": [{"id": i, "p_beats": p} for i, p in pairs]})

    content = answers((1, 0.6), (1, 0.9), (9, 0.5), (2, 1.4), (3, 0.99), (4, 0.01), (5, 0.5))
    assert parse_answers(content, asked=5, needed=0.8) == {1: 0.6, 3: 0.95, 4: 0.05, 5: 0.5}
    with pytest.raises(ValueError, match="only 4 of 6"):
        parse_answers(content, asked=6, needed=0.8)
    for broken in ("", '{"answers": []}', '{"answers": [{"id": 1}]}', content[:-9]):
        with pytest.raises(ValueError, match="validation error"):
            parse_answers(broken, asked=1, needed=0.8)


# ── the measure ──


def week_of(
    answers: list[float],
    growths: list[float],
    facts: list[tuple[float, ...]],
    *,
    batches: list[int] | None = None,
    scores: list[float] | None = None,
) -> Week:
    names = [
        Answered(
            RankedName(
                SHEET,
                n + 1,
                n + 1,
                f"T{n}",
                f"T{n}",
                "Services",
                scores[n] if scores else 0.5,
                facts[n],
            ),
            batches[n] if batches else 1,
            p,
            growths[n],
        )
        for n, p in enumerate(answers)
    ]
    return Week(SHEET, "after", tuple(names), len(names), 0)


def test_the_measure_by_hand() -> None:
    constant = [1.0] * 4
    answers, outcomes = [0.1, 0.2, 0.9, 0.3], [1.2, 1.1, 1.4, 1.3]
    # Ranks 1 2 4 3 and 2 1 4 3: squared differences add to 2, so 1 - 6 * 2 / 60.
    assert cleared_correlation(answers, outcomes, [constant]) == pytest.approx(0.8)
    # Cleared of 1 2 3 4 too: (0.8 - 0.8 * 0.6) / sqrt((1 - 0.8²)(1 - 0.6²)).
    shown = [1.0, 2.0, 3.0, 4.0]
    assert cleared_correlation(answers, outcomes, [constant, shown]) == pytest.approx(2 / 3)
    # Answers that only repeat the fact have nothing left: the model added nothing.
    assert cleared_correlation([0.2, 0.3, 0.5, 0.8], outcomes, [constant, shown]) == 0.0
    assert cleared_correlation([0.5] * 4, outcomes, [constant]) == 0.0
    # A fact that says nothing (all alike) changes nothing.
    assert cleared_correlation(answers, outcomes, [constant, [7.0] * 4]) == pytest.approx(0.8)


def exploration(repo_root: Path) -> Any:
    path = repo_root / "research/explore/analyst_ranking_power/adds.py"
    found = importlib.util.spec_from_file_location("ranking_exploration", path)
    assert found is not None
    assert found.loader is not None
    module = importlib.util.module_from_spec(found)
    sys.modules[found.name] = module
    found.loader.exec_module(module)
    return module


def test_the_measure_and_the_draw_are_the_exploration_s(repo_root: Path) -> None:
    """The power the registration states is of this statistic, on this draw."""
    explored = exploration(repo_root)
    rng = random.Random(3)
    n = 60
    facts = [tuple(rng.gauss(0, 1) for _ in FACTS) for _ in range(n)]
    growths = [1 + rng.gauss(0, 0.1) for _ in range(n)]
    answers = [round(0.5 + 0.1 * rng.gauss(0, 1) + 0.5 * (g - 1), 2) for g in growths]
    batches = [1 + k // 20 for k in range(n)]
    ranked = explored.rankdata
    columns = [[float(b == held) for b in batches] for held in (1, 2, 3)]
    columns += [ranked([row[i] for row in facts]) for i in range(len(FACTS))]
    basis = np.linalg.qr(np.array(columns).T)[0]
    left = [
        ranks - (ranks @ basis) @ basis.T
        for ranks in (ranked(np.log(growths))[None, :], ranked(answers)[None, :])
    ]
    expected = float(explored.correlation(left[1], left[0])[0])
    assert adds(week_of(answers, growths, facts, batches=batches)) == pytest.approx(expected)
    assert explored.order(320193, SHEET) == draw_key(17, SHEET, 320193)
    assert (explored.BATCH, explored.RHYTHM["after"][0], explored.RHYTHM["before"][0]) == (40, 4, 2)


def test_the_simple_rules_are_scored_on_the_names_the_model_answered() -> None:
    facts: list[tuple[float, ...]] = [
        (0.0, 0.0, 0.0, momentum, 0.0, 0.0, 0.0) for momentum in (1.0, 2.0, 3.0, 4.0)
    ]
    week = week_of([0.1, 0.2, 0.9, 0.3], [1.2, 1.1, 1.4, 1.3], facts, scores=[4.0, 3.0, 2.0, 1.0])
    assert over_momentum(week) == pytest.approx(0.8 - 0.6)
    assert over_screen(week) == pytest.approx(0.8 + 0.6)
    # Without the third name every rule is scored on the other three alone.
    fewer = dataclasses.replace(week, answered=(*week.answered[:2], week.answered[3]))
    assert over_momentum(fewer) == pytest.approx(0.5 - 0.5)
    assert adds_to_two(week) == pytest.approx(2 / 3)  # the score is momentum turned round
    ten = week_of([0.5] * 9 + [0.6], [1.0] * 10, [facts[0]] * 10)
    assert [a.name.place for a in best_fifth(ten)] == [10, 1]


# ── the readings ──


def estimate(low: float, high: float, *, n: int = 80) -> MeanEstimate:
    mean = (low + high) / 2
    return MeanEstimate(n, mean, (high - low) / 4, None, None, (low, high))


UNREAD = MeanEstimate(3, None, None, None, None, None)


@pytest.mark.parametrize(
    ("low", "high", "expected"),
    [
        (0.001, THETA, ("go_on", "adds")),
        (0.05, 0.09, ("go_on", "adds")),
        (0.0, THETA, ("cannot_tell", "undecided")),
        (-0.02, 0.09, ("cannot_tell", "undecided")),
        (0.001, THETA - 1e-9, ("stop", "ruled_out")),
        (-0.02, 0.02, ("stop", "ruled_out")),
        (-0.09, -0.02, ("stop", "ruled_out")),
    ],
)
def test_the_reading_on_both_sides_of_theta_and_of_zero(
    low: float, high: float, expected: tuple[str, str]
) -> None:
    after, before = estimate(low, high), estimate(-0.02, 0.02)
    given: dict[str, Any] = {"after": after, "before": before, "theta": THETA}
    assert read(evaluable=True, remembering=False, **given) == expected
    # What comes first in the registration's order wins over the interval.
    assert read(evaluable=True, remembering=True, **given) == ("stop", "remembering")
    assert read(evaluable=False, remembering=True, **given) == ("cannot_tell", "not_evaluable")


def test_too_few_weeks_never_read_against_the_model() -> None:
    few = read(evaluable=True, after=UNREAD, before=UNREAD, remembering=False, theta=THETA)
    assert few == ("cannot_tell", "few_weeks")
    good, bad = estimate(0.02, 0.09), estimate(-0.02, 0.02)
    unread = {"evaluable": True, "before": UNREAD, "remembering": False, "theta": THETA}
    assert read(after=good, **unread) == ("cannot_tell", "control_unread")  # type: ignore[arg-type]
    assert read(after=bad, **unread) == ("stop", "ruled_out")  # type: ignore[arg-type]
    assert outcome_of(UNREAD, THETA) is Outcome.NOT_EVALUABLE
    assert outcome_of(estimate(THETA, 0.1), THETA) is Outcome.SUFFICIENT
    assert outcome_of(good, THETA) is Outcome.INCONCLUSIVE
    assert outcome_of(bad, THETA) is Outcome.INSUFFICIENT


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        ((0.05, 0.11), (-0.04, 0.02), True),
        ((0.05, 0.11), (0.001, 0.02), False),  # it still adds after the cutoff
        ((-0.01, 0.11), (-0.04, 0.02), False),  # it never clearly added
        ((0.001, 0.06), (-0.01, 0.05), False),  # the drop could be chance
    ],
)
def test_remembering_needs_the_drop_itself(
    before: tuple[float, float], after: tuple[float, float], expected: bool
) -> None:
    then, now = estimate(*before), estimate(*after)
    assert is_remembering(then, now, leak_of(then, now, z=1.96)) is expected
    assert leak_of(UNREAD, now, z=1.96) is None
    assert not is_remembering(UNREAD, now, None)


# ── the run ──


def stored(
    spec: AnalystRankingSpec,
    batch: Batch,
    *,
    ok: bool = True,
    setting: Any = "first",
    turn: int = 1,
    model_id: str = LITE_ID,
) -> RankingCall:
    size = spec.question.names_a_batch
    names = names_on(batch.sheet_date)[(batch.number - 1) * size : batch.number * size]
    return RankingCall(
        provider="gemini",
        model_id=model_id,
        setting=setting,
        sheet_date=batch.sheet_date,
        batch=batch.number,
        turn=turn,
        status=ExtractionStatus.OK if ok else ExtractionStatus.INVALID,
        asked=size,
        output="{}",
        error=None if ok else "cut",
        prompt_sha256="0" * 64,
        input_tokens=10,
        output_tokens=5,
        cost_usd=0.01,
        produced_at=NOW,
        answers={name.cik: 0.5 for name in names} if ok else {},
    )


def test_a_model_s_setting_is_read_from_its_first_check(
    spec: AnalystRankingSpec, shipped_settings: ObliskConfig
) -> None:
    first, fallback = batches_of(spec, "first"), batches_of(spec, "fallback")

    def state(*calls: RankingCall) -> Any:
        return model_state(spec, shipped_settings, LITE, calls)

    fresh = state()
    assert (fresh.setting, fresh.checking, fresh.pending) == ("first", first[:4], first)
    others = state(*(stored(spec, b, model_id=HELIUM_ID) for b in first[:4]))
    assert others == fresh  # another model's batches are its own
    part = state(*(stored(spec, b, ok=False) for b in first[:3]))
    assert (part.setting, part.checking, part.evaluable) == ("first", first[3:4], True)
    passed = state(*(stored(spec, b, ok=n > 0) for n, b in enumerate(first[:4])))
    assert (passed.setting, passed.checking, passed.pending) == ("first", (), first[4:])
    assert (passed.invalid, passed.asked, passed.valid) == (first[:1], 4, 3)
    second = stored(spec, first[0], turn=2)
    done = state(*(stored(spec, b, ok=n > 0) for n, b in enumerate(first[:4])), second)
    assert (done.invalid, done.valid) == ((), 4)
    failed = [stored(spec, b, ok=n > 1) for n, b in enumerate(first[:4])]
    again = state(*failed, second)  # a second turn does not change the first check
    assert (again.setting, again.checking, again.pending) == ("fallback", fallback[:4], fallback)
    lost = state(*failed, *(stored(spec, b, ok=False, setting="fallback") for b in fallback[:4]))
    assert (lost.evaluable, lost.pending, lost.invalid) == (False, (), ())


def ranker(
    settings: ObliskConfig,
    spec: AnalystRankingSpec,
    client: httpx.AsyncClient,
    worker: StoreWorker,
    *,
    keys: dict[str, str | None] | None = None,
    said: list[str] | None = None,
    now: datetime = NOW,
) -> Ranker:
    return Ranker(
        settings,
        spec,
        client=client,
        worker=worker,
        keys=KEYS if keys is None else keys,
        now=lambda: now,
        tell=(said if said is not None else []).append,
    )


@pytest.fixture
def two_sheets(spec: AnalystRankingSpec) -> AnalystRankingSpec:
    """The exam on one sheet of each side: four batches a model."""

    return one_sheet_a_side(spec, before=CONTROL, after=SHEET)


QUESTION = Question("2023Q4", 1, CONTROL, "T01", "Company 1", True)


def whole_answer(request: httpx.Request) -> httpx.Response:
    if is_memory(request):
        return recall(request, 0.4)
    text = json.loads(request.content)["messages"][1]["content"]
    rows = json.loads(text[text.rindex("\n") + 1 :])
    return reply(json.dumps({"answers": [{"id": r["id"], "p_beats": 0.6} for r in rows]}))


async def test_a_run_past_the_cap_or_without_a_key_asks_nothing(
    two_sheets: AnalystRankingSpec,
    shipped_settings: ObliskConfig,
    replay_store: Store,
    worker: StoreWorker,
) -> None:
    seed_exam(replay_store, two_sheets, shipped_settings)
    with respx.mock(assert_all_called=False) as router:
        route = router.post(COMPLETIONS)
        async with httpx.AsyncClient() as client:
            free = ranker(shipped_settings, two_sheets, client, worker)
            with pytest.raises(ReplayRefusedError, match=r"passes llm.replay.max_usd 0.00"):
                await free.run([QUESTION])
            keyless = ranker(capped(shipped_settings, 50), two_sheets, client, worker, keys={})
            with pytest.raises(ReplayRefusedError, match="GEMINI_API_KEY unset"):
                await keyless.run([QUESTION])
            quotes = await free.quotes([QUESTION], on=NOW.date())
            needed = sum(q.worst_usd for q in quotes)
            short = ranker(capped(shipped_settings, needed * 0.99), two_sheets, client, worker)
            with pytest.raises(ReplayRefusedError, match=r"the exam: spent 0\.00 plus its worst"):
                await short.run([QUESTION])
    assert not route.called
    assert ranking_repo.calls(replay_store, two_sheets.id) == []


async def test_the_cost_is_the_worst_case_at_each_day_s_prices(
    two_sheets: AnalystRankingSpec,
    shipped_settings: ObliskConfig,
    replay_store: Store,
    worker: StoreWorker,
) -> None:
    seed_exam(replay_store, two_sheets, shipped_settings)
    models = dict(shipped_settings.llm.models)
    models[HELIUM] = models["gemini_flash"].model_copy(  # a model whose price is to change
        update={"model_id": HELIUM_ID}
    )
    settings = shipped_settings.model_copy(
        update={"llm": shipped_settings.llm.model_copy(update={"models": models})}
    )
    async with httpx.AsyncClient() as client:
        exam = ranker(settings, two_sheets, client, worker)
        now, later = NOW.date(), date(2027, 1, 1)
        quotes = [q for day in (now, later) for q in await exam.quotes([QUESTION], on=day)]
    lite, flash, lite_later, flash_later = quotes
    assert lite.worst_usd == lite_later.worst_usd  # its price does not change
    assert flash_later.worst_usd == pytest.approx(2 * flash.worst_usd)
    # Four batches at 32768 tokens out and a memory call twice at 8192, the second carrying the
    # first answer back, and what is sent beside them.
    floor = ((4 * 32768 + 2 * 8192) * 3.75 + 2 * 8192 * 0.75) / 1e6
    assert floor < flash.worst_usd < floor * 1.05
    # The first four at the first allowance, then two of the fallback's.
    assert flash.fallback_usd > floor + 2 * 32768 * 3.75 / 1e6
    assert (flash.questions, flash.batches, flash.calls, flash.setting) == (1, 4, 5, "first")
    lines = cost_lines(quotes, spent=1.0, cap=0.0)
    assert lines[0] == "At the prices of 2026-12-24, the most that is left can cost:"
    assert any(line.startswith("At the prices of 2027-01-01") for line in lines)
    total = lite.worst_usd + flash.worst_usd
    assert f"llm.replay.max_usd has to be at least {1 + total:.2f} to run it" in lines[3]


async def test_a_whole_run_then_nothing_left_to_ask(
    two_sheets: AnalystRankingSpec,
    shipped_settings: ObliskConfig,
    replay_store: Store,
    worker: StoreWorker,
) -> None:
    seed_exam(replay_store, two_sheets, shipped_settings)
    settings = capped(shipped_settings, 50)
    said: list[str] = []
    with respx.mock as router:
        route = router.post(COMPLETIONS).mock(side_effect=whole_answer)
        async with httpx.AsyncClient() as client:
            exam = ranker(settings, two_sheets, client, worker, said=said)
            assert "gemini_helium: 1 memory questions, 4 batches, 0 second turns" in str(
                await exam.unfinished([QUESTION])
            )
            done = await exam.run([QUESTION])
            asked = route.call_count
            again = await exam.run([QUESTION])
            assert await exam.unfinished([QUESTION]) is None
    assert (done.asked, done.invalid, done.refused) == (10, 0, 0)
    assert (asked, route.call_count, again.asked) == (10, 10, 0)  # no paid call is repeated
    bodies = [json.loads(call.request.content) for call in route.calls]
    kinds = ["probe" if is_memory(call.request) else "batch" for call in route.calls]
    assert kinds == ["probe"] * 2 + ["batch"] * 8  # the memory probe before any batch
    assert [b["model"] for b in bodies[2:]] == [LITE_ID] * 4 + [HELIUM_ID] * 4
    assert [b["max_tokens"] for b in bodies[:3]] == [8192, 8192, 16384]
    assert bodies[-1]["max_tokens"] == 32768
    assert "Today is 2023-12-11." in bodies[2]["messages"][1]["content"]  # the control first
    calls = ranking_repo.calls(replay_store, two_sheets.id)
    first = calls[0]
    assert (first.sheet_date, first.batch, first.turn, first.status) == (
        CONTROL,
        1,
        1,
        ExtractionStatus.OK,
    )
    assert first.answers == {name.cik: 0.6 for name in names_on(CONTROL)[:20]}
    assert replay_repo.replay_spend(replay_store) == pytest.approx(done.cost_usd)
    assert said[-1] == "gemini_helium: 4 batches asked, 4 valid"


async def test_the_memory_questions_of_a_call_are_asked_and_kept_together(
    two_sheets: AnalystRankingSpec,
    shipped_settings: ObliskConfig,
    replay_store: Store,
    worker: StoreWorker,
) -> None:
    """Five a call: a reply that answers too few is asked for again once; what then has no answer is
    invalid; a call the provider refuses leaves its questions pending."""
    rules = two_sheets.probe.model_copy(update={"questions_per_quarter": 10, "questions_a_call": 5})
    exam = two_sheets.model_copy(update={"probe": rules})
    questions = [
        Question("2023Q4", n, CONTROL, f"T{n:02d}", f"Company {n}", n % 2 == 0)
        for n in range(1, 11)
    ] + [Question("2025Q1", 1, SHEET, "T01", "Company 1", True)]

    def answers(*pairs: tuple[int, float]) -> httpx.Response:
        return reply(json.dumps({"answers": [{"id": i, "p_rose": p} for i, p in pairs]}))

    settings = capped(shipped_settings, 50)
    with respx.mock as router:
        route = router.post(COMPLETIONS).mock(
            side_effect=[
                answers((1, 0.6), (2, 0.7), (2, 0.1), (3, 1.7), (9, 0.5)),  # two of five
                answers((1, 0.6), (2, 0.7), (4, 0.2), (5, 0.3)),
                reply("I do not know"),
                reply("nor now"),
                httpx.ConnectError("refused"),
            ]
        )
        async with httpx.AsyncClient() as client:
            probe = Probe(
                settings,
                probe_rules(exam),
                client=client,
                worker=worker,
                keys=KEYS,
                now=lambda: NOW,
            )
            calls = await probe.pending(LITE, questions)
            assert [[q.seq for q in call] for call in calls] == [
                [1, 2, 3, 4, 5],
                [6, 7, 8, 9, 10],
                [1],
            ]
            first = await probe.ask(LITE, calls[0])
            lost = await probe.ask(LITE, calls[1])
            with pytest.raises(
                ReplayRefusedError, match=r"probe question 2025Q1 #1: .*ConnectError"
            ):
                await probe.ask(LITE, calls[2])
            assert await probe.pending(LITE, questions) == [calls[2]]
            assert len(await probe.pending(HELIUM, questions)) == 3  # another model's are its own
    assert [a.probability for a in first] == [0.6, 0.7, None, 0.2, 0.3]
    assert first[2].error == "no answer"
    assert {a.status for a in lost} == {ExtractionStatus.INVALID}
    again = json.loads(route.calls[1].request.content)["messages"]
    assert "only 2 of 5 questions have a valid answer" in again[-1]["content"]
    text = again[1]["content"]
    assert json.loads(text[text.rindex("\n") + 1 :])[1] == {
        "id": 2,
        "ticker": "T02",
        "company": "Company 2",
        "date": "2023-12-11",
    }
    stored_answers = ranking_repo.probes(replay_store, exam.id)
    assert len(stored_answers) == 10
    assert replay_repo.probes(replay_store) == []  # H15's probe never sees them
    # Two calls of two tries each, at 1,000 tokens in and 100 out, charged once.
    assert replay_repo.replay_spend(replay_store) == pytest.approx(4 * (300 + 250) / 1e6)


async def test_a_refused_call_is_stored_nowhere_and_asked_again(
    two_sheets: AnalystRankingSpec,
    shipped_settings: ObliskConfig,
    replay_store: Store,
    worker: StoreWorker,
) -> None:
    seed_exam(replay_store, two_sheets, shipped_settings)
    settings = capped(shipped_settings, 50)
    busy = httpx.Response(503, text="high demand")
    refusing = {"left": 3}  # one question, then one batch twice

    def answer(request: httpx.Request) -> httpx.Response:
        text = json.loads(request.content)["messages"][1]["content"]
        memory = is_memory(request)
        due = memory if refusing["left"] == 3 else not memory and "2023-12-11" in text
        if refusing["left"] and due:
            refusing["left"] -= 1
            return busy
        return whole_answer(request)

    with respx.mock as router:
        router.post(COMPLETIONS).mock(side_effect=answer)
        async with httpx.AsyncClient() as client:
            done = await ranker(settings, two_sheets, client, worker).run([QUESTION])
    assert (done.asked, done.refused) == (10, 3)
    calls = ranking_repo.calls(replay_store, two_sheets.id)
    assert len(calls) == 8
    assert all(call.valid and call.turn == 1 for call in calls)


async def test_a_provider_that_keeps_refusing_stops_the_run_which_resumes(
    two_sheets: AnalystRankingSpec,
    shipped_settings: ObliskConfig,
    replay_store: Store,
    worker: StoreWorker,
) -> None:
    seed_exam(replay_store, two_sheets, shipped_settings)
    settings = capped(shipped_settings, 50)
    quota = httpx.Response(429, text="quota")
    with respx.mock as router:
        route = router.post(COMPLETIONS)
        route.mock(
            side_effect=lambda request: whole_answer(request) if route.call_count < 3 else quota
        )
        async with httpx.AsyncClient() as client:
            exam = ranker(settings, two_sheets, client, worker)
            with pytest.raises(ReplayRefusedError, match=r"5 calls failed in a row.*resumes it"):
                await exam.run([QUESTION])
            held = len(ranking_repo.calls(replay_store, two_sheets.id))
            route.mock(side_effect=whole_answer)
            done = await exam.run([QUESTION])
            assert await exam.unfinished([QUESTION]) is None
    assert held + done.asked + 2 == 10
    probes = ranking_repo.probes(replay_store, two_sheets.id)
    assert {p.model_id for p in probes} == {LITE_ID, HELIUM_ID}


async def test_an_answer_cut_short_sends_a_model_to_the_fallback_and_then_out(
    two_sheets: AnalystRankingSpec,
    shipped_settings: ObliskConfig,
    replay_store: Store,
    worker: StoreWorker,
) -> None:
    """Flash spends every token thinking: charged, invalid, and never a verdict."""
    seed_exam(replay_store, two_sheets, shipped_settings)
    check = two_sheets.question.first_check.model_copy(update={"batches": 2, "min_valid": 2})
    question = two_sheets.question.model_copy(update={"first_check": check})
    exam_spec = two_sheets.model_copy(update={"question": question})
    settings = capped(shipped_settings, 50)
    said: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body["model"] == LITE_ID or is_memory(request):
            return whole_answer(request)
        return reply(
            None,
            finish="length",
            prompt_tokens=1000,
            completion_tokens=0,
            total_tokens=1000 + body["max_tokens"],
        )

    with respx.mock as router:
        router.post(COMPLETIONS).mock(side_effect=answer)
        async with httpx.AsyncClient() as client:
            exam = ranker(settings, exam_spec, client, worker, said=said)
            done = await exam.run([QUESTION])
            assert await exam.unfinished([QUESTION]) is None
    calls = [c for c in ranking_repo.calls(replay_store, two_sheets.id) if c.model_id == HELIUM_ID]
    assert [(c.setting, c.sheet_date, c.batch) for c in calls] == [
        ("first", CONTROL, 1),
        ("first", CONTROL, 2),
        ("fallback", CONTROL, 1),
        ("fallback", SHEET, 1),
    ]
    assert [c.output_tokens for c in calls] == [32768] * 4  # thinking is paid
    assert done.invalid == 4
    assert "gemini_helium: not evaluable" in said[-1]
    sessions = Sessions("XNYS", CONTROL, NOW.date())
    histories = stock_histories(replay_store)
    grader = RankGrader(replay_store, settings, exam_spec, histories=histories, sessions=sessions)
    flash = grader.grade([QUESTION]).models[1]
    assert (flash.reading, flash.why, flash.outcome) == (
        "cannot_tell",
        "not_evaluable",
        Outcome.NOT_EVALUABLE,
    )


async def test_an_invalid_batch_has_a_second_turn_while_the_cap_leaves_room(
    two_sheets: AnalystRankingSpec,
    shipped_settings: ObliskConfig,
    replay_store: Store,
    worker: StoreWorker,
) -> None:
    seed_exam(replay_store, two_sheets, shipped_settings)
    broken = {"left": 2}  # each model's batch, once

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        first = (
            "2023-12-11" in body["messages"][1]["content"]
            and '"id":20' in body["messages"][1]["content"]
        )
        if first and broken["left"] and body["model"] == (LITE_ID, HELIUM_ID)[2 - broken["left"]]:
            broken["left"] -= 1
            return reply('{"answers": [{"id": 1, "p_beats": 0.5}]}')
        return whole_answer(request)

    said: list[str] = []
    with respx.mock as router:
        route = router.post(COMPLETIONS).mock(side_effect=answer)
        async with httpx.AsyncClient() as client:
            plain_exam = ranker(shipped_settings, two_sheets, client, worker)
            needed = sum(q.worst_usd for q in await plain_exam.quotes([QUESTION], on=NOW.date()))
            settings = capped(shipped_settings, needed)
            exam = ranker(settings, two_sheets, client, worker, said=said)
            done = await exam.run([QUESTION])
            assert await exam.unfinished([QUESTION]) is None
            assert (done.asked, done.invalid) == (12, 2)
            # With the cap at what was spent, an invalid batch is not asked again.
            tight = capped(shipped_settings, 0)
            assert await ranker(tight, two_sheets, client, worker).unfinished([QUESTION]) is None
    calls = ranking_repo.calls(replay_store, two_sheets.id)
    assert [(c.model_id, c.turn) for c in calls[-2:]] == [(LITE_ID, 2), (HELIUM_ID, 2)]
    assert route.call_count == 12


async def test_a_second_turn_the_cap_cannot_pay_is_left(
    two_sheets: AnalystRankingSpec,
    shipped_settings: ObliskConfig,
    replay_store: Store,
    worker: StoreWorker,
) -> None:
    seed_exam(replay_store, two_sheets, shipped_settings)
    for model_id in (LITE_ID, HELIUM_ID):
        for n, batch in enumerate(batches_of(two_sheets, "first")):
            ranking_repo.record_call(
                replay_store,
                two_sheets.id,
                stored(two_sheets, batch, ok=n > 0, model_id=model_id),
            )
    said: list[str] = []
    with respx.mock(assert_all_called=False) as router:
        route = router.post(COMPLETIONS)
        async with httpx.AsyncClient() as client:
            spent = replay_repo.replay_spend(replay_store)
            exam = ranker(capped(shipped_settings, spent), two_sheets, client, worker, said=said)
            await exam.run([])
            richer = ranker(capped(shipped_settings, spent + 5), two_sheets, client, worker)
            assert "0 memory questions, 0 batches, 1 second turns" in str(
                await richer.unfinished([])
            )
    assert not route.called
    assert f"{LITE}: 1 invalid batches not asked again, the cap leaves too little" in said


# ── the grading ──


def test_no_result_is_shown_before_the_last_question(
    two_sheets: AnalystRankingSpec, shipped_settings: ObliskConfig, replay_store: Store
) -> None:
    seed_exam(replay_store, two_sheets, shipped_settings)
    grader = RankGrader(
        replay_store,
        shipped_settings,
        two_sheets,
        histories={},
        sessions=Sessions("XNYS", CONTROL, NOW.date()),
    )
    with pytest.raises(ReplayRefusedError, match="the exam is not finished"):
        grader.grade([QUESTION])


async def graded(
    spec: AnalystRankingSpec,
    settings: ObliskConfig,
    store: Store,
    worker: StoreWorker,
    knows: Callable[[str, date], float],
) -> RankBook:
    """A whole exam on simulated models, graded."""
    seed_exam(store, spec, settings)
    histories = stock_histories(store)
    sessions = Sessions("XNYS", CONTROL, NOW.date())
    questions = probe_questions(store, spec, histories=histories, sessions=sessions)
    with respx.mock as router:
        router.post(COMPLETIONS).mock(side_effect=oracle(settings, spec, knows))
        async with httpx.AsyncClient() as client:
            await ranker(settings, spec, client, worker).run(questions)
    grader = RankGrader(store, settings, spec, histories=histories, sessions=sessions)
    return grader.grade(questions)


async def test_a_model_that_knows_goes_on_and_one_that_remembers_stops(
    spec: AnalystRankingSpec,
    shipped_settings: ObliskConfig,
    replay_store: Store,
    worker: StoreWorker,
) -> None:
    def knows(model_id: str, day: date) -> float:
        if model_id == LITE_ID:
            return 0.5
        return 0.7 if day < SHEET else 0.0

    settings = capped(shipped_settings, 50)
    book = await graded(spec, settings, replay_store, worker, knows)
    lite, flash = book.models
    assert (lite.reading, lite.why) == ("go_on", "adds")
    assert lite.after.n == 30
    assert lite.before.n == 26
    assert (flash.reading, flash.why, flash.remembering) == ("stop", "remembering", True)
    assert book.tests == 2
    # A better interval would not come from fewer models: each end is at alpha over the two.
    assert lite.after.ci is not None
    assert lite.after.mean is not None
    assert lite.after.se is not None
    assert (lite.after.ci[1] - lite.after.mean) / lite.after.se == pytest.approx(1.95996, abs=1e-4)
    assert (lite.unanswered, lite.no_outcome, lite.small_weeks) == (0, 0, 0)
    assert lite.beside.fifth_gross is not None
    assert lite.beside.fifth_gross > 0
    assert (lite.beside.without_best.mean or 0) < lite.after.mean
    assert lite.beside.halves[0].n == 15  # under the minimum: not read
    text = report_text(book, spec, as_of=NOW.date())
    assert f"## {LITE_ID}: Go on" in text
    assert f"## {HELIUM_ID}: Stop" in text
    assert f"{LITE_ID}: proposed to the owner as the trading segment. The live share" in text
    assert f"{HELIUM_ID}: proposed to lose its paid work." in text
    assert "What looks like knowledge is memory" in text
    assert "EUR 345 (0 picks, 240 the cost model cannot price)" in text  # no exchange held here


async def test_the_exam_s_record_reaches_no_other_registration(
    two_sheets: AnalystRankingSpec,
    shipped_settings: ObliskConfig,
    replay_store: Store,
    worker: StoreWorker,
) -> None:
    seed_exam(replay_store, two_sheets, shipped_settings)
    with respx.mock as router:
        router.post(COMPLETIONS).mock(side_effect=whole_answer)
        async with httpx.AsyncClient() as client:
            done = await ranker(capped(shipped_settings, 50), two_sheets, client, worker).run(
                [QUESTION]
            )
    # What H13 (theses), H14 (the forward calls and drafts) and H15 (its probe, units and drafts)
    # read is as empty as before; only the replay's spend, which the cap is of, counts it.
    assert replay_repo.probes(replay_store) == []
    assert replay_repo.units(replay_store) == []
    assert replay_repo.replay_drafts(replay_store) == []
    for table in ("theses", "analyst_calls", "analyst_drafts", "scoreboard_calls"):
        assert replay_store.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"] == 0
    assert replay_repo.replay_spend(replay_store) == pytest.approx(done.cost_usd)
    with pytest.raises(Exception, match="append-only"):
        replay_store.execute("UPDATE ranking_calls SET cost_usd = 0")


def test_what_is_missing_is_counted_and_a_cost_is_taken_off(
    two_sheets: AnalystRankingSpec, shipped_settings: ObliskConfig, replay_store: Store
) -> None:
    seed_exam(replay_store, two_sheets, shipped_settings)
    stocks_repo.save_snapshot(
        replay_store,
        [
            StockListing(cik=n.cik, ticker=n.ticker, name=n.name, exchange="NYSE", venue="XNYS")
            for n in names_on(SHEET)
        ],
        known_at=NOW,
        content_sha256="0" * 64,
    )
    dataset = shipped_settings.llm.replay.fx_dataset
    dollars = ResearchSeries(
        series_id=f"{dataset}.USD",
        dataset_id=dataset,
        vendor=Vendor.ECB,
        field="USD",
        units="USD per EUR",
        currency="USD",
        frequency=Frequency.DAILY,
        point_in_time=PointInTime.AS_OBSERVED,
        source_url="x",
        downloaded_at=NOW,
        content_sha256="a" * 64,
        bias_notes=("x",),
    )
    rate = Observation(observed_on=SHEET, available_on=SHEET, value=1.1)
    replace_research_series(replay_store, dollars, [rate])
    lost = Batch(SHEET, 2)
    for model_id in (LITE_ID, HELIUM_ID):
        for batch in batches_of(two_sheets, "first"):
            for turn in (1, 2) if batch == lost else (1,):
                call = stored(two_sheets, batch, ok=batch != lost, turn=turn, model_id=model_id)
                ranking_repo.record_call(replay_store, two_sheets.id, call)
    histories = dict(stock_histories(replay_store))
    gone = names_on(SHEET)[0].ticker  # answered in the first batch, without a price
    del histories[gone]
    sessions = Sessions("XNYS", CONTROL, NOW.date())
    grader = RankGrader(
        replay_store, shipped_settings, two_sheets, histories=histories, sessions=sessions
    )
    lite = grader.grade([]).models[0]
    size = two_sheets.question.names_a_batch
    elsewhere = sum(n.ticker == gone for n in names_on(CONTROL)[: 2 * size])
    assert (lite.unanswered, lite.no_outcome, lite.small_weeks) == (size, 1 + elsewhere, 0)
    assert (lite.reading, lite.why) == ("cannot_tell", "few_weeks")  # one week a side
    picks = (size - 1) // FIFTH
    gross = lite.beside.fifth_gross
    assert gross is not None
    for fifth in lite.beside.fifths:
        assert (fifth.priced, fifth.unpriced) == (picks, 0)
        assert fifth.mean is not None
        assert fifth.mean < gross
    text = report_text(grader.grade([]), two_sheets, as_of=NOW.date())
    assert "Memory probe: not asked" in text


def test_the_prices_must_reach_the_last_outcome(
    spec: AnalystRankingSpec, shipped_settings: ObliskConfig, replay_store: Store
) -> None:
    seed_exam(replay_store, spec, shipped_settings)
    sessions = Sessions("XNYS", CONTROL, NOW.date())
    with pytest.raises(ReplayRefusedError, match="only 0 names of 2023-12-11 have an outcome"):
        probe_questions(replay_store, spec, histories={}, sessions=sessions)


# ── the words ──


def result(reading: Any, why: Any, after: MeanEstimate, base: ModelResult) -> ModelResult:
    return dataclasses.replace(base, reading=reading, why=why, after=after)


@pytest.fixture
async def base(
    two_sheets: AnalystRankingSpec,
    shipped_settings: ObliskConfig,
    replay_store: Store,
    worker: StoreWorker,
) -> ModelResult:
    book = await graded(
        two_sheets,
        capped(shipped_settings, 50),
        replay_store,
        worker,
        lambda *_: 0.0,
    )
    return book.models[0]


async def test_each_reading_says_what_it_does_not_say(
    base: ModelResult, two_sheets: AnalystRankingSpec
) -> None:
    words = _Words(two_sheets)
    not_against = "This is not evidence against the model."
    assert base.why == "few_weeks"  # one week a side
    for why in ("undecided", "few_weeks", "control_unread"):
        said = plain(result("cannot_tell", why, estimate(-0.02, 0.09), base), words)
        assert said.endswith(not_against), why
    lost = plain(result("cannot_tell", "not_evaluable", UNREAD, base), words)
    assert "Nothing is concluded about what it knows" in lost
    small = plain(result("go_on", "adds", estimate(0.01, 0.05), base), words)
    assert "about +0.78% a pick over 20 sessions, before costs" in small
    assert "It may still be too small to pay for its own trading, which needs +1.09%" in small
    large = plain(result("go_on", "adds", estimate(0.05, 0.09), base), words)
    assert "enough to pay for its own trading" in large
    some = plain(result("stop", "ruled_out", estimate(0.01, 0.04), base), words)
    assert "That is not to say that it adds nothing" in some
    none = plain(result("stop", "ruled_out", estimate(-0.02, 0.02), base), words)
    assert "That is not proof that it adds nothing at all" in none


async def test_what_the_readings_propose_together(
    base: ModelResult, two_sheets: AnalystRankingSpec
) -> None:
    def book(*results: ModelResult) -> RankBook:
        return RankBook(results, 2, 1.0, {"before": 0.4, "after": None})

    going = result("go_on", "adds", estimate(0.01, 0.05), base)
    strong = result("go_on", "adds", estimate(0.05, 0.09), base)
    stopped = result("stop", "ruled_out", estimate(-0.02, 0.02), base)
    unsure = result("cannot_tell", "undecided", estimate(-0.02, 0.09), base)
    assert "stays as it is" in proposals(book(going, unsure), THETA)[0]
    assert "is put to the owner again" in proposals(book(strong, going), THETA)[0]
    assert proposals(book(stopped, stopped), THETA) == [
        "The analyst takes no slot and spends nothing; the book takes the owner's ideas, the "
        "rest is the reserve, and a plain index fund is the alternative to weigh."
    ]
    mixed = proposals(book(stopped, unsure), THETA)
    assert "lose its paid work" in mixed[0]
    assert "not because they failed" in mixed[1]
    assert len(proposals(book(unsure, unsure), THETA)) == 1
    text = report_text(book(stopped, unsure), two_sheets, as_of=NOW.date())
    assert "before the cutoff 40%, after the cutoff unknown" in text


# ── the command ──


def command(*argv: str) -> tuple[int, str]:
    out, err = io.StringIO(), io.StringIO()
    status = run(["research", "replay", "rank", *argv], env_file=None, stdout=out, stderr=err)
    return status, out.getvalue() + err.getvalue()


def test_the_command_from_its_cost_to_its_report(
    repo_root: Path,
    tmp_path: Path,
    spec: AnalystRankingSpec,
    shipped_settings: ObliskConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_dir, data_dir = tmp_path / "config", tmp_path / "data"
    shutil.copytree(repo_root / "config", config_dir)
    before, helium = (config_dir / "llm.yaml").read_text(encoding="utf-8").split("gemini_helium:")
    dearer = "{from_day: 2027-01-01, input_usd_per_million: 3, output_usd_per_million: 15}"
    helium = helium.replace("later_prices: null", f"later_prices: {dearer}", 1)
    (config_dir / "llm.yaml").write_text(f"{before}gemini_helium:{helium}", encoding="utf-8")
    data_dir.mkdir()
    prereg = write_registration(repo_root, tmp_path / "repo" / RANKING_PATH)
    subprocess.run(["git", "init", "-q", str(tmp_path / "repo")], check=True)
    for name in variable_names():
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OBLISK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("OBLISK_CONFIG_DIR", str(config_dir))
    monkeypatch.setenv("OBLISK_IBKR_PROFILE", "paper")
    monkeypatch.setenv("GEMINI_API_KEY", KEYS["gemini"])
    monkeypatch.setattr(cli, "utc_now", lambda: NOW)
    given = ("--prereg", str(prereg))

    status, out = command(*given, "--cost")
    assert status == 1
    assert "refused: the stock screen of 2023-12-11 is no_data" in out
    with open_replay_store(shipped_settings, data_dir) as store:
        seed_exam(store, spec, shipped_settings)
    report = tmp_path / "repo" / "research" / "reports" / "analyst-adds-recent.md"
    with respx.mock(assert_all_called=False) as router:
        route = router.post(COMPLETIONS).mock(
            side_effect=oracle(shipped_settings, spec, lambda *_: 0.5)
        )
        status, out = command(*given, "--cost")
        assert status == 0, out
        assert "At the prices of 2026-12-24, the most that is left can cost:" in out
        assert "At the prices of 2027-01-01, the most that is left can cost:" in out
        assert "(now 0.00)" in out
        assert out.rstrip().endswith("nothing was asked")
        status, out = command(*given)
        assert status == 1
        assert "passes llm.replay.max_usd 0.00; nothing is asked" in out
        status, out = command(*given, "--report")
        assert status == 1
        assert "refused: the exam is not finished (gemini_flash_lite_35:" in out
        assert not route.called
        llm = config_dir / "llm.yaml"
        text = llm.read_text(encoding="utf-8")
        llm.write_text(text.replace("    max_usd: 0\n", "    max_usd: 50\n"), encoding="utf-8")
        status, out = command(*given)
        assert status == 0, out
        assert "gemini_helium: 112 batches asked, 112 valid" in out
        assert "invalid 0, refused by the provider 0" in out
        asked = route.call_count
        assert f"written to {report}" in out
        written = report.read_text(encoding="utf-8")
        assert "## gemini-helium: Go on" in written
        assert KEYS["gemini"] not in out
        report.unlink()
        status, out = command(*given, "--report")
        assert status == 0, out
    assert route.call_count == asked
    assert report.read_text(encoding="utf-8") == written


# ── the prices ──


def test_a_call_costs_the_prices_of_its_day(shipped_settings: ObliskConfig) -> None:
    flash, lite = shipped_settings.llm.models["gemini_flash"], shipped_settings.llm.models[LITE]
    million = 1_000_000
    assert cost_usd(flash, million, million, on=date(2026, 12, 31)) == pytest.approx(4.5)
    assert cost_usd(flash, million, million, on=date(2027, 1, 1)) == pytest.approx(9.0)
    assert cost_usd(lite, million, million, on=date(2027, 1, 1)) == pytest.approx(2.8)
