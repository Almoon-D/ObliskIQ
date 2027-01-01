"""H20's favourites against the world fund, chosen each day with what was known by then.

Exploration (DECISIONS D64): outside the coverage floor and never evidence. It reads the events'
real outcomes (``panel.py``) and ``power.py``'s **simulated** models; no model is asked.

H20 picks the fifth it compares with the fund over its whole window: an answer of October can take
an event of March off the list. Nobody could have bought that list. ``Forward`` is the rule that
could have been followed.

**The day an event is known.** Its filing date. A spin-off's or a bankruptcy exit's is the day of
the first close the share ever has, since its facts need that price.

**The rule.** On the day an event is known, take every event of the same group known by then, that
day's included: at least ``LEAST`` of them, or nothing is picked. Rank their answers. Clear those
ranks, by least squares over them alone, of a constant, the kind of event, the industry (two SIC
digits, ten events or more) and the ranks of the seven facts, with a mark where one is missing. The
event is a pick when what is left of its answer is among the greatest fifth. Later events change
nothing.

**What is read.** The mean, over the picks, of the 65-session return in euros less the world fund's
over the same sessions and less a round trip of 2 %: the rule's and H20's own, how often each is
above zero, and how often both are and H20 reads "go on".

Usage: python forward.py <data dir> <forward.json>   (six minutes)
"""

import json
import pickle
import sys
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path

import numpy as np
from panel import AFTER
from power import (
    COUNTED,
    EFFECTS,
    FACTS,
    FIRST_READING,
    ROUND_TRIP,
    SECOND_READING,
    SKILL,
    Exam,
    chosen,
    fund,
    lent,
    rounded,
)
from scipy.stats import rankdata

LEAST, FIFTH, INDUSTRY_EVENTS, SINGULAR = 100, 5, 10, 1e-8
NEW = ("spin", "exit")
DRAWS = 500
OPINIONS = ("fresh", "industry", "value", "month", "volatility", "clumped", "uneven", "memory")


def known_on(row: dict) -> date:
    return max(row["day"], row["entry"]) if row["kind"] in NEW else row["day"]


class Forward:
    """The picks of a group's events, each with what was known on its day."""

    def __init__(self, rows: list[dict]) -> None:
        self.n = len(rows)
        self._kind = np.array([row["kind"] for row in rows])
        self._sic = np.array([int(row["sic"] or 0) // 100 for row in rows])
        self._facts = [np.array([row.get(f, np.nan) for row in rows], float) for f in FACTS]
        day = np.array([known_on(row).toordinal() for row in rows])
        #: By day: the events known by then, which of them are the day's, and what is cleared.
        self._days = [
            (held, day[held] == today, self._basis(held))
            for today in np.unique(day)
            if len(held := np.flatnonzero(day <= today)) >= LEAST
        ]

    def _basis(self, held: np.ndarray) -> np.ndarray:
        kind, sic = self._kind[held], self._sic[held]
        columns = [np.ones(len(held))]
        columns += [(kind == one).astype(float) for one in np.unique(kind)[1:]]
        for code, count in zip(*np.unique(sic, return_counts=True), strict=True):
            if count >= INDUSTRY_EVENTS:
                columns.append((sic == code).astype(float))
        for fact in self._facts:
            value, rank = fact[held], np.zeros(len(held))
            known = np.isfinite(value)
            rank[known] = rankdata(value[known]) / (known.sum() + 1) - 0.5
            columns += [rank] if known.all() else [rank, (~known).astype(float)]
        left, sizes, _ = np.linalg.svd(np.array(columns).T, full_matrices=False)
        return left[:, sizes > SINGULAR * sizes[0]]

    def picks(self, answers: np.ndarray) -> np.ndarray:
        """Which events are picked, for each row of ``answers``."""
        found = np.zeros((len(answers), self.n), bool)
        for held, today, basis in self._days:
            rank = rankdata(answers[:, held], axis=1) / (len(held) + 1) - 0.5
            left = rank - (rank @ basis) @ basis.T
            most = len(held) // FIFTH
            least = -np.partition(-left, most - 1, axis=1)[:, most - 1 : most]
            found[:, held[today]] = (left >= least)[:, today]
        return found


def case(job: tuple) -> dict:
    folder, last, group, opinion = job
    rows = pickle.loads((Path(folder) / "panel.pkl").read_bytes())
    held = [r for r in lent(chosen(rows, AFTER, last, group, 65), last) if r["day"] >= AFTER]
    exam, rule, gaps = Exam(held), Forward(held), fund(Path(folder), held)
    skilled, blind = exam.answers(opinion, SKILL)
    gained = float((exam.top(skilled, exam.growth) - exam.top(blind, exam.growth)).mean())
    moved = float((exam.read(skilled, COUNTED)[0] - exam.read(blind, COUNTED)[0]).mean())
    theta = EFFECTS["pays"] * moved / gained
    found = {"group": group, "last": str(last), "opinion": opinion, "events": exam.n, "edges": {}}
    for name, effect in {"none": 0.0, **EFFECTS}.items():
        full = exam.answers(opinion, SKILL * effect / gained)[0] if effect else blind
        answers = full[:DRAWS]
        _, low, high = exam.read(answers, COUNTED)
        go_on = (low > 0) & (high >= theta) & (exam.since_release(answers) >= theta / 2)
        picks = rule.picks(answers)
        ahead = (picks * gaps).sum(1) / picks.sum(1) - ROUND_TRIP
        best = np.argsort(-exam.cleared(answers), axis=1)[:, : exam.n // FIFTH]
        whole = gaps[best].mean(1) - ROUND_TRIP
        shared = np.take_along_axis(picks, best, axis=1).sum(1) / picks.sum(1)
        found["edges"][name] = {
            "picks": float(picks.sum(1).mean()),
            "picks_in_h20s_fifth": float(shared.mean()),
            "net_known_then": float(ahead.mean()),
            "net_whole_window": float(whole.mean()),
            "beats_known_then": float((ahead > 0).mean()),
            "beats_whole_window": float((whole > 0).mean()),
            "go_on": float(go_on.mean()),
            "go_on_and_beats_both": float((go_on & (ahead > 0) & (whole > 0)).mean()),
        }
    return found


def main() -> None:
    folder, out = sys.argv[1], Path(sys.argv[2])
    groups = (("all", FIRST_READING), ("small", SECOND_READING))
    jobs = [(folder, last, group, opinion) for opinion in OPINIONS for group, last in groups]
    with ProcessPoolExecutor(4) as pool:
        results = list(pool.map(case, jobs))
    lines = ",\n".join(json.dumps(rounded(r)) for r in results)
    out.write_text(f'{{"effects": {json.dumps(rounded(EFFECTS))}, "results": [\n{lines}\n]}}\n')
    for r in results:
        print(r["group"], r["opinion"], r["events"])
        for name, edge in r["edges"].items():
            print("  ", name, *(f"{key} {value:.3f}" for key, value in edge.items()))


if __name__ == "__main__":
    main()
