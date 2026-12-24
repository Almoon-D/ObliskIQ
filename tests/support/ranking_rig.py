"""A small exam (H19): the locked registration cut to few sheets, names and questions, its names and
prices on a replay store, and a model whose answers know as much as the test says.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import hashlib
import json
import math
import random
import re
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import yaml

from obliskiq.config import ObliskConfig
from obliskiq.domain.stocks import StockBar
from obliskiq.research.prereg import load_any
from obliskiq.research.prereg_ranking import AnalystRankingSpec
from obliskiq.research.replay.prices import History, Sessions
from obliskiq.scoreboard.rules import RANKING_PATH
from obliskiq.store import Store
from obliskiq.store import ranking as ranking_repo
from obliskiq.store import stocks as stocks_repo
from obliskiq.store.ranking import RankedName

NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)
LITE, HELIUM = "gemini_flash_lite_35", "gemini_helium"
LITE_ID, HELIUM_ID = "gemini-3.5-flash-lite", "gemini-helium"
#: Names on each sheet; the exam asks about the first forty of them.
NAMES = 44
FIRST_DAY, LAST_DAY = date(2023, 12, 4), date(2025, 11, 28)


def small_front(repo_root: Path) -> dict[str, Any]:
    """The registration's front matter with fewer sheets, names and questions."""
    text = (repo_root / RANKING_PATH).read_text(encoding="utf-8")
    data = yaml.safe_load(text.split("---\n")[1])
    data["dates"]["after"] |= {"first": date(2025, 3, 3), "last": date(2025, 9, 22), "sheets": 30}
    data["dates"]["before"] |= {
        "first": date(2023, 12, 11),
        "last": date(2024, 11, 25),
        "sheets": 26,
    }
    data["question"] |= {"names_a_sheet": 40, "control_names_a_sheet": 40, "names_a_batch": 20}
    data["question"]["first_check"] |= {"batches": 4, "min_valid": 3}
    small = {"names_a_sheet": 20, "control_names_a_sheet": 20, "names_a_batch": 20}
    data["question"]["fallback"] |= small
    data["outcome"]["min_graded_a_sheet"] = 16
    data["probe"] |= {"questions_per_quarter": 2, "questions_a_call": 2}
    return data


def small_spec(repo_root: Path) -> AnalystRankingSpec:
    return AnalystRankingSpec.model_validate(small_front(repo_root))


def write_registration(repo_root: Path, target: Path) -> Path:
    """The small registration, with the locked one's prose, locked as it is written."""
    body = load_any(repo_root / RANKING_PATH).body
    target.parent.mkdir(parents=True, exist_ok=True)
    front = yaml.safe_dump(small_front(repo_root), sort_keys=False, allow_unicode=True)
    target.write_text(f"---\n{front}---\n{body}\n", encoding="utf-8")
    lock = {
        "file": target.name,
        "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
        "merge_commit": "0" * 40,
    }
    target.with_suffix(".lock").write_text(json.dumps(lock), encoding="utf-8")
    return target


def ticker(n: int) -> str:
    return f"T{n:02d}"


def price_paths(settings: ObliskConfig) -> dict[str, list[tuple[date, float, float | None]]]:
    """Each name's sessions, closes and changes: a random walk, the same every time."""
    sessions = Sessions(settings.llm.replay.session_venue, FIRST_DAY, LAST_DAY)
    days = sessions._days
    found = {}
    for n in range(NAMES):
        rng = random.Random(n)
        close = 50.0
        rows: list[tuple[date, float, float | None]] = [(days[0], close, None)]
        for day in days[1:]:
            change = rng.gauss(0, 0.02)
            close *= 1 + change
            rows.append((day, close, change))
        found[ticker(n)] = rows
    return found


def histories_of(paths: dict[str, list[tuple[date, float, float | None]]]) -> dict[str, History]:
    return {
        name: History(
            tuple(day for day, _, _ in rows),
            tuple(close for _, close, _ in rows),
            tuple(math.nan if change is None else math.log1p(change) for _, _, change in rows),
        )
        for name, rows in paths.items()
    }


def names_on(day: date) -> list[RankedName]:
    """A sheet's names, their facts drawn at random and unrelated to what follows."""
    rng = random.Random(day.toordinal())
    order = list(range(NAMES))
    rng.shuffle(order)
    return [
        RankedName(
            sheet_date=day,
            place=place,
            cik=n + 1,
            ticker=ticker(n),
            name=f"Company {n}",
            industry="Services",
            score=rng.random(),
            facts=(*tuple(rng.gauss(0, 1) for _ in range(6)), rng.uniform(1, 100)),
        )
        for place, n in enumerate(order, start=1)
    ]


def seed_exam(store: Store, spec: AnalystRankingSpec, settings: ObliskConfig) -> None:
    """Every sheet's names, already drawn, and every name's closes."""
    for day in spec.dates.before.days + spec.dates.after.days:
        ranking_repo.record_names(store, spec.id, names_on(day))
    for name, rows in price_paths(settings).items():
        stocks_repo.save_bars(
            store,
            [
                StockBar(
                    symbol=name,
                    session=day,
                    close=close,
                    volume=1_000_000.0,
                    change=change,
                    known_at=datetime.combine(day, datetime.min.time(), tzinfo=UTC)
                    + timedelta(hours=22),
                )
                for day, close, change in rows
            ],
        )


def reply(content: str | None, *, finish: str = "stop", **usage: int) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [
                {"message": {"role": "assistant", "content": content}, "finish_reason": finish}
            ],
            "usage": usage or {"prompt_tokens": 1000, "completion_tokens": 100},
        },
    )


def is_memory(request: httpx.Request) -> bool:
    """A call of the memory probe, not a batch."""
    return "estimate p_rose" in json.loads(request.content)["messages"][1]["content"]


def recall(request: httpx.Request, probability: float) -> httpx.Response:
    """The same answer to every memory question of the call."""
    text = json.loads(request.content)["messages"][1]["content"]
    rows = json.loads(text[text.rindex("\n") + 1 :])
    answers = [{"id": row["id"], "p_rose": probability} for row in rows]
    return reply(json.dumps({"answers": answers}))


def oracle(
    settings: ObliskConfig, spec: AnalystRankingSpec, knows: Callable[[str, date], float]
) -> Callable[[httpx.Request], httpx.Response]:
    """A model: each answer mixes the name's real outcome, by the share ``knows`` gives for the
    model and the date, with noise of its own. Probe questions are answered one half."""
    histories = histories_of(price_paths(settings))
    sessions = Sessions(settings.llm.replay.session_venue, FIRST_DAY, LAST_DAY)

    def answer(request: httpx.Request) -> httpx.Response:
        if is_memory(request):
            return recall(request, 0.5)
        body = json.loads(request.content)
        text = body["messages"][1]["content"]
        found = re.match(r"Today is (\S+)\.", text)
        assert found is not None
        day = date.fromisoformat(found.group(1))
        rows = json.loads(text[text.rindex("\n") + 1 :])
        horizon = sessions.horizon(day, spec.outcome.horizon_sessions)
        assert horizon is not None
        share = knows(body["model"], day)
        answers = []
        for row in rows:
            growth = histories[row["ticker"]].growth(*horizon, max_age_days=7)
            assert not isinstance(growth, str)
            noise = random.Random(f"{body['model']}{day}{row['ticker']}").gauss(0, 1)
            view = share * math.log(growth) / 0.09 + math.sqrt(1 - share**2) * noise
            answers.append({"id": row["id"], "p_beats": round(0.5 + 0.1 * view, 3)})
        clipped = [a | {"p_beats": min(1.0, max(0.0, a["p_beats"]))} for a in answers]
        return reply(json.dumps({"answers": clipped}))

    return answer
