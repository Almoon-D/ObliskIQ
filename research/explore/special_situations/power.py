"""The power of an exam on special situations before any call (H20).

Exploration (DECISIONS D64): outside the coverage floor and never evidence. It reads the events'
real outcomes (``panel.py``) and a **simulated** model; no model is asked.

**The events.** Those a price could be traded at, one a company and week, filed in a window whose
65 sessions are over. Months not over yet are lent by the same months a year before.

**The statistic** (``Exam``). In each calendar month of filing, answers and outcomes become ranks.
Both are cleared, by least squares over all events, of the month, the kind of event, the industry
(two SIC digits, ten events or more) and the in-month rank of every fact the question shows, with a
mark where a fact is missing. The estimate is the correlation of what is left. Its error adds each
month's part with Newey-West lags of three months, times M / (M - 1), and the interval is Student's
with M - 1 degrees of freedom, at level 1 - 2 alpha / k: H19's rule, with k the readings counted,
its two models and the two groups of H20.

**The simulated model** holds a part of the event's real outcome (a rank correlation) and an opinion
of its own: ``fresh``; ``industry``, a lasting taste for whole industries; a lean on one fact;
``clumped``, about five different answers; ``uneven``, whose skill changes each month by as much
as its mean. Its effect is in money: what the skill adds to the mean 65-session return of the fifth
of the events it likes best. ``memory`` has it only before the weights were public.

**The readings.** "Go on" needs the lower bound above zero, the upper one at theta or more and, on
the events filed since the weights were public, an estimate of half of theta (``since_release``).

Usage: python power.py <data dir> <power.json>   (a minute)
"""

import bisect
import json
import math
import pickle
import sys
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import numpy as np
from panel import AFTER, LATER, SMALL, tradeable
from scipy.stats import norm, rankdata
from scipy.stats import t as student

SEED, REPS, ALPHA, LAGS = 17, 2000, 0.05, 3
FACTS = ("value", "traded", "month", "momentum", "volatility", "book", "filing_day")
LEAN, SKILL, ROUND_TRIP = 0.5, 0.06, 0.02
#: The edges a pick over 65 sessions, before costs: H15's half a percent every 20 sessions after a
#: 2 % round trip; the 50 % bar's 4 % every 20 sessions (D232), as is and for the best eight names.
EFFECTS = {
    "pays": ROUND_TRIP + 0.005 * 65 / 20,
    "bar_best_eight": 0.04 * 65 / 20 / 1.8,
    "bar": 0.04 * 65 / 20,
}
FIRST_READING, SECOND_READING = date(2026, 10, 30), date(2027, 3, 31)
#: H19's two models and the two groups here. H16 read nothing; H17 and H18 were never asked.
COUNTED = 4
#: The day after Gemma 4's weights were published: nothing later can be in them.
RELEASED = date(2026, 4, 3)
OPINIONS = ("fresh", "industry", "volatility", "value", "month", "clumped", "uneven", "memory")


def chosen(rows: list[dict], first: date, last: date, group: str, horizon: int) -> list[dict]:
    seen, kept = set(), []
    for row in rows:
        week = (row["cik"], row["day"].isocalendar()[:2])
        if not first <= row["day"] <= last or not tradeable(row) or week in seen:
            continue
        small = row.get("value", SMALL) < SMALL
        if f"own_{horizon}" not in row or (group == "small" and not small):
            continue
        seen.add(week)
        kept.append(row)
    return kept


def lent(rows: list[dict], last: date) -> list[dict]:
    """The rows, and for the days after their last one those of a year before."""
    ends, more = max(row["day"] for row in rows), []
    for row in rows:
        later = row["day"] + timedelta(days=364)
        if ends < later <= last:
            more.append(row | {"day": later})
    return [*rows, *more]


def normal(x: np.ndarray) -> np.ndarray:
    return norm.ppf((rankdata(x, axis=-1) - 0.5) / x.shape[-1])


class Exam:
    def __init__(self, rows: list[dict], horizon: int = 65) -> None:
        self.rows, self.n = rows, len(rows)
        self.late = np.array([row["day"] >= RELEASED for row in rows])
        month = np.array([row["day"].year * 12 + row["day"].month for row in rows])
        self.months = [month == m for m in np.unique(month)]
        self.sic = np.array([int(row["sic"] or 0) // 100 for row in rows])
        self.growth = np.expm1([row[f"growth_{horizon}"] for row in rows])
        self.own = np.array([row[f"own_{horizon}"] for row in rows])
        columns = [mask.astype(float) for mask in self.months]
        kinds = np.array([row["kind"] for row in rows])
        columns += [(kinds == kind).astype(float) for kind in np.unique(kinds)[1:]]
        for code, count in zip(*np.unique(self.sic, return_counts=True), strict=True):
            if count >= 10:
                columns.append((self.sic == code).astype(float))
        self.facts = {}
        for fact in FACTS:
            value = np.array([row.get(fact, np.nan) for row in rows], float)
            known = np.isfinite(value)
            self.facts[fact] = np.where(known, value, np.nanmedian(value))
            rank = np.zeros(self.n)
            for mask in self.months:
                here = mask & known
                rank[here] = rankdata(value[here]) / (here.sum() + 1) - 0.5
            columns += [rank] if known.all() else [rank, (~known).astype(float)]
        left, sizes, _ = np.linalg.svd(np.array(columns).T, full_matrices=False)
        self.basis = left[:, sizes > 1e-8 * sizes[0]]
        self.outcome = self.cleared(self.own[None])

    def cleared(self, x: np.ndarray) -> np.ndarray:
        rank = np.zeros(x.shape)
        for mask in self.months:
            many = mask.sum()
            rank[:, mask] = (rankdata(x[:, mask], axis=-1) - (many + 1) / 2) / (many + 1)
        return rank - (rank @ self.basis) @ self.basis.T

    def answers(self, opinion: str, skill: float) -> tuple[np.ndarray, np.ndarray]:
        rng = np.random.default_rng([SEED, self.n, OPINIONS.index(opinion)])
        own = rng.standard_normal((REPS, self.n))
        if opinion == "industry":
            codes, place = np.unique(self.sic, return_inverse=True)
            taste = rng.standard_normal((REPS, len(codes)))[:, place]
            own = LEAN * taste + math.sqrt(1 - LEAN**2) * own
        elif opinion in FACTS:
            own = LEAN * normal(self.facts[opinion]) + math.sqrt(1 - LEAN**2) * own
        rho = np.full((REPS, self.n), 2 * math.sin(math.pi * skill / 6))
        if opinion == "uneven":
            for mask in self.months:
                rho[:, mask] *= 1 + rng.standard_normal((REPS, 1))
            rho = np.clip(rho, -0.9, 0.9)
        if opinion == "memory":
            rho[:, self.late] = 0
        skilled = rho * normal(self.own) + np.sqrt(1 - rho**2) * own
        if opinion == "clumped":
            return np.round(skilled), np.round(own)
        return skilled, own

    def read(self, answers: np.ndarray, exams: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        left = self.cleared(answers)
        scale = np.sqrt((left**2).sum(1) * (self.outcome**2).sum())
        parts = np.array([(left * self.outcome)[:, mask].sum(1) for mask in self.months]).T
        parts /= scale[:, None]
        estimate, many = parts.sum(1), len(self.months)
        apart = parts - estimate[:, None] * np.array([mask.mean() for mask in self.months])
        own = (apart**2).sum(1)
        total = own.copy()
        for lag in range(1, LAGS + 1):
            total += 2 * (1 - lag / (LAGS + 1)) * (apart[:, lag:] * apart[:, :-lag]).sum(1)
        error = np.sqrt(np.maximum(total, own) * many / (many - 1))
        reach = student.ppf(1 - ALPHA / exams, many - 1) * error
        return estimate, estimate - reach, estimate + reach

    def since_release(self, answers: np.ndarray) -> np.ndarray:
        """The estimate on the events no weights could hold."""
        left, outcome = self.cleared(answers)[:, self.late], self.outcome[:, self.late]
        return (left * outcome).sum(1) / np.sqrt((left**2).sum(1) * (outcome**2).sum())

    def top(self, answers: np.ndarray, value: np.ndarray) -> np.ndarray:
        """The mean of ``value`` over the fifth of the events the answers like best."""
        return value[np.argsort(-self.cleared(answers), axis=1)[:, : self.n // 5]].mean(1)


def fund(folder: Path, rows: list[dict]) -> np.ndarray:
    """Each event's return in euros less the world fund's over the same sessions."""
    read = {}
    for name in ("world_fund", "eurusd"):
        lines = (folder / f"{name}.csv").read_text().split()
        read[name] = [(line.split(",")[0], float(line.split(",")[1])) for line in lines]

    def at(name: str, day: date) -> float:
        place = bisect.bisect_right(read[name], (day.isoformat(), math.inf)) - 1
        return read[name][place][1]

    gaps = []
    for row in rows:
        start, end = row["entry"], row["end_65"]
        euros = math.exp(row["growth_65"]) * at("eurusd", start) / at("eurusd", end)
        gaps.append(euros - at("world_fund", end) / at("world_fund", start))
    return np.array(gaps)


def case(job: tuple) -> dict:
    folder, first, last, group, opinion, exams, without = job
    rows = pickle.loads((Path(folder) / "panel.pkl").read_bytes())
    held = [r for r in lent(chosen(rows, AFTER, last, group, 65), last) if r["day"] >= first]
    if without:
        held = [r for r in held if f"{r['day'].year}Q{(r['day'].month + 2) // 3}" != without]
    exam = Exam(held)
    skilled, blind = exam.answers(opinion, SKILL)
    gained = float((exam.top(skilled, exam.growth) - exam.top(blind, exam.growth)).mean())
    nothing = exam.read(blind, exams)
    moved = float((exam.read(skilled, exams)[0] - nothing[0]).mean())
    per_unit = gained / moved
    theta = EFFECTS["pays"] / per_unit
    found = {
        "window": [str(first), str(last)],
        "group": group,
        "opinion": opinion,
        "readings_counted": exams,
        "without_quarter": without,
        "events": exam.n,
        "months": len(exam.months),
        "excess_per_unit": per_unit,
        "theta": theta,
        "sd_estimate": float(nothing[0].std()),
        "readings": {},
    }
    gaps = fund(Path(folder), held)
    found["mean_event_less_fund"] = float(gaps.mean())
    for name, effect in {"none": 0.0, **EFFECTS}.items():
        answers = exam.answers(opinion, SKILL * effect / gained)[0] if effect else blind
        _, low, high = exam.read(answers, exams)
        kept = exam.since_release(answers) >= theta / 2
        found["readings"][name] = {
            "go_on": float(((low > 0) & (high >= theta) & kept).mean()),
            "go_on_without_release_rule": float(((low > 0) & (high >= theta)).mean()),
            "stop": float((high < theta).mean()),
            "cannot_tell": float(((high >= theta) & ~((low > 0) & kept)).mean()),
            "fifth_beats_fund_after_costs": float((exam.top(answers, gaps) > ROUND_TRIP).mean()),
        }
    return found


def rounded(value: object) -> object:
    if isinstance(value, float):
        return round(value, 4)
    if isinstance(value, dict):
        return {k: rounded(v) for k, v in value.items()}
    return value


def main() -> None:
    folder, out = sys.argv[1], Path(sys.argv[2])
    ended = date(2026, 9, 21)  # the last filing whose 65 sessions are over today
    readings = (("all", FIRST_READING), ("small", SECOND_READING))
    lasts = (ended, FIRST_READING, date(2027, 1, 29), SECOND_READING)
    jobs = [
        (folder, AFTER, last, group, "fresh", exams, None)
        for group, _ in readings
        for last in lasts
        for exams in (2, COUNTED)
    ]
    for group, last in readings:
        jobs += [(folder, AFTER, last, group, opinion, COUNTED, None) for opinion in OPINIONS[1:]]
        quarters = ("2025Q1", "2025Q2", "2025Q3", "2025Q4", "2026Q1")
        jobs += [(folder, AFTER, last, group, "fresh", COUNTED, quarter) for quarter in quarters]
        jobs += [
            (folder, first, last, group, "fresh", COUNTED, None) for first in (RELEASED, LATER)
        ]
    with ProcessPoolExecutor(4) as pool:
        results = list(pool.map(case, jobs))
    lines = ",\n".join(json.dumps(rounded(r)) for r in results)
    out.write_text(f'{{"effects": {json.dumps(rounded(EFFECTS))}, "results": [\n{lines}\n]}}\n')
    for r in results:
        read = r["readings"]
        print(
            *r["window"],
            f"{r['group']} {r['opinion']} k={r['readings_counted']} -{r['without_quarter']}",
            f"n={r['events']} M={r['months']} unit {r['excess_per_unit']:.2f}",
            f"theta {r['theta']:.3f} sd {r['sd_estimate']:.4f} | go on",
            *(
                f"{name} {v['go_on']:.2f} ({v['go_on_without_release_rule']:.2f})"
                for name, v in read.items()
            ),
            f"| none stops {read['none']['stop']:.2f}, pays stops {read['pays']['stop']:.2f}",
            "| beats the fund",
            *(f"{v['fifth_beats_fund_after_costs']:.2f}" for v in read.values()),
            f"| mean less fund {r['mean_event_less_fund']:.3f}",
        )


if __name__ == "__main__":
    main()
