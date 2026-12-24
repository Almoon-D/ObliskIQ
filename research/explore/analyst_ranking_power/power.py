"""The power of H16 (the analyst's ranking against the screen's and momentum's) before any call.

Exploration (DECISIONS D64): outside the coverage floor and never evidence. It reads the names'
real returns after each registered sheet date (``panel.py`` wrote them from the replay's store)
and a **simulated** ranker; no model is asked and none has been.

**What is simulated.** On each sheet the names are drawn as H16 draws them. The two baselines, the
screen's score and 12-1 momentum, are the real ones. The model's answers are a stand-in: a part
``s`` of the name's real outcome rank (its skill, set to an IC of ``SKILL_IC``) and the rest an
opinion of its own:

* ``sticky``: one opinion a name, kept for the whole window (temperature 0 and almost the same
  question a week later give almost the same answer). This one governs;
* ``fresh``: a new opinion every week, the least any ranker could vary;
* ``size``, ``momentum``: a sticky opinion that leans on the name's traded value, or on its
  momentum, with a correlation of ``LEAN``.

**What is measured.** The weekly differences ``IC(model) - IC(baseline)`` are centred, so nothing
here says how either baseline did, then resampled in blocks of ``BLOCK`` weeks; a true difference
``d`` is added and the registered interval computed on every resample. ``d50`` and ``d80`` are the
differences at which the lower bound passes zero in half and in four fifths of them, against each
baseline and against both at once ("go on"). ``false`` is how often it passes zero when ``d`` is
nothing, ``false_stop`` how often the upper bound falls below zero then (for "go on", against
either baseline: the reading "stop"), and ``finds_theta`` how often the lower bound passes zero
when ``d`` is H15's smallest effect worth having. An IC becomes H15's unit, the excess log return
of a pick over the horizon, by what the same skill adds to the mean outcome of the ranker's top
fifth, on the same names.

**Beside it**, a statistic H16 does not register: ``beyond``, the weekly rank correlation of the
answers with the outcomes once both are cleared of the screen and of momentum (a partial
correlation). It asks whether the model knows something the two rankings do not, instead of
whether it beats each of them, and does not carry their own good and bad weeks.

Usage: python -I research/explore/analyst_ranking_power/power.py <dir of the panel files> <out>
"""

import hashlib
import json
import math
import pickle
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
from scipy.stats import norm, rankdata

from obliskiq.quant.inference import newey_west_mean
from obliskiq.research.stats import block_bootstrap_indices, critical_value

SEED = 16
HORIZON_WEEKS = 4
LAGS = (4, 6, 8)
BLOCK = 8
ALPHA = 0.05
SKILL_IC = 0.05
LEAN = 0.5
RANKERS = ("sticky", "fresh", "size", "momentum")
#: Names a sheet; the last is more than the screen ranks, so every name.
SIZES = (80, 120, 160, 200, 300, 5000)
REPS = 200
BOOTS = 100
#: H15's difference found with probability 0.5, an excess log return a call.
H15 = 0.032
#: H15's smallest effect worth having, in the same unit.
THETA = 0.005


def order(cik: int, day: object) -> str:
    """The draw: a name's place is the hash of the seed, the sheet's date and the company."""
    return hashlib.sha256(f"{SEED}:{day}:{cik}".encode()).hexdigest()


def drawn(sheet: dict, day: object, n: int) -> list[tuple]:
    """The first ``n`` names of the draw among those the screen ranks and momentum can."""
    pool = [row for row in sheet["rows"] if row["momentum"] is not None]
    return sorted(pool, key=lambda row: order(row["cik"], day))[:n]


def normal(x: np.ndarray) -> np.ndarray:
    return norm.ppf((rankdata(x, axis=-1) - 0.5) / x.shape[-1])


def ics(ranks: np.ndarray, other: np.ndarray) -> np.ndarray:
    a = ranks - ranks.mean(-1, keepdims=True)
    b = other - other.mean(-1, keepdims=True)
    return (a * b).sum(-1) / np.sqrt((a * a).sum(-1) * (b * b).sum(-1))


def cleared(ranks: np.ndarray, basis: np.ndarray) -> np.ndarray:
    """``ranks`` less their least-squares fit on the orthonormal columns of ``basis``."""
    return ranks - (ranks @ basis) @ basis.T


def newey_west(x: np.ndarray, lags: int) -> tuple[np.ndarray, np.ndarray]:
    """``quant.inference.newey_west_mean``'s mean and standard error, series by series."""
    n = x.shape[-1]
    mean = x.mean(-1, keepdims=True)
    d = x - mean
    own = (d * d).sum(-1) / n
    total = own.copy()
    for lag in range(1, lags + 1):
        total += 2 * (1 - lag / (lags + 1)) * (d[..., lag:] * d[..., :-lag]).sum(-1) / n
    return mean[..., 0], np.sqrt(np.maximum(total, own) / n)


def simulate(panel: dict, n: int, ranker: str) -> dict:
    days = sorted(panel)
    rng = np.random.default_rng([SEED, n, RANKERS.index(ranker)])
    ciks = sorted({row["cik"] for sheet in panel.values() for row in sheet["rows"]})
    place = {cik: i for i, cik in enumerate(ciks)}
    opinion = rng.standard_normal((REPS, len(ciks)))
    rho = 2 * math.sin(math.pi * SKILL_IC / 6)
    against = {"momentum": [], "screen": [], "beyond": []}
    model_ic, added_ic, added_excess, used, spread = [], [], [], [], []
    for day in days:
        names = [row for row in drawn(panel[day], day, n) if row["growth"] is not None]
        used.append(len(names))
        growth = np.array([row["growth"] for row in names])
        outcome = rankdata(growth)
        own = opinion[:, [place[row["cik"]] for row in names]]
        if ranker == "fresh":
            own = rng.standard_normal(own.shape)
        elif ranker in ("size", "momentum"):
            field = "traded" if ranker == "size" else "momentum"
            lean = normal(np.array([row[field] for row in names]))
            own = LEAN * lean + math.sqrt(1 - LEAN**2) * own
        blind = rankdata(own, axis=-1)
        skilled = rankdata(rho * normal(growth) + math.sqrt(1 - rho**2) * own, axis=-1)
        ic = ics(skilled, outcome)
        model_ic.append(ic)
        added_ic.append(ic - ics(blind, outcome))
        fifth = len(names) - len(names) // 5
        gained, lost = ((ranked > fifth).astype(float) for ranked in (skilled, blind))
        added_excess.append(gained @ growth / gained.sum(-1) - lost @ growth / lost.sum(-1))
        spread.append(float(growth.std()))
        columns = [np.ones(len(names))]
        for name, field in (("momentum", "momentum"), ("screen", "score")):
            baseline = rankdata(np.array([row[field] for row in names]))
            against[name].append(ic - ics(baseline, outcome))
            columns.append(baseline)
        basis = np.linalg.qr(np.array(columns).T)[0]
        against["beyond"].append(ics(cleared(skilled, basis), cleared(outcome, basis)))
    per_ic = float(np.mean(added_excess) / np.mean(added_ic))
    series = {k: np.array(v).T for k, v in against.items()}  # reps x weeks
    weeks = len(days)
    check = newey_west_mean(series["screen"][0].tolist(), LAGS[0], alpha=ALPHA, min_points=3)
    _, se = newey_west(series["screen"][:1], LAGS[0])
    assert math.isclose(check.se or 0.0, float(se[0]), rel_tol=1e-9)
    paths = block_bootstrap_indices(weeks, block=BLOCK, n_boot=BOOTS, seed=SEED)
    centred = {k: (v - v.mean(-1, keepdims=True))[:, paths] for k, v in series.items()}
    found = {
        "names": n,
        "ranker": ranker,
        "graded_a_sheet": float(np.mean(used)),
        "sd_outcome": float(np.mean(spread)),
        "sd_weekly_difference": {k: float(v.std(-1).mean()) for k, v in series.items()},
        "excess_per_ic": per_ic,
        "cells": [],
    }
    for lags in LAGS:
        estimates = {k: newey_west(v, lags) for k, v in centred.items()}
        for tests in (1, 2):
            z = critical_value(ALPHA, tests)
            lower = {k: m - z * s for k, (m, s) in estimates.items()}
            lower["go on"] = np.minimum(lower["momentum"], lower["screen"])
            upper = {k: m + z * s for k, (m, s) in estimates.items()}
            upper["go on"] = np.minimum(upper["momentum"], upper["screen"])
            cell = {"lags": lags, "models": tests}
            for k, low in lower.items():
                d50, d80 = (-float(np.quantile(low, 1 - p)) for p in (0.5, 0.8))
                cell[k] = {
                    "d50": d50,
                    "d80": d80,
                    "d50_excess": d50 * per_ic,
                    "d80_excess": d80 * per_ic,
                    "finer_than_h15": H15 / (d50 * per_ic),
                    "false": float((low > 0).mean()),
                    "false_stop": float((upper[k] < 0).mean()),
                    "finds_theta": float((low + THETA / per_ic > 0).mean()),
                }
            found["cells"].append(cell)
    return found


def rounded(value: object) -> object:
    """``value`` with every float at five decimals, for the file."""
    if isinstance(value, float):
        return round(value, 5)
    if isinstance(value, dict):
        return {k: rounded(v) for k, v in value.items()}
    return [rounded(v) for v in value] if isinstance(value, list) else value


def main() -> None:
    folder, out = Path(sys.argv[1]), Path(sys.argv[2])
    panel: dict = {}
    for path in sorted(folder.glob("panel_after_*.pkl")):
        panel |= pickle.loads(path.read_bytes())
    jobs = [(n, ranker) for n in SIZES for ranker in RANKERS]
    with ProcessPoolExecutor(4) as pool:
        futures = [pool.submit(simulate, panel, n, ranker) for n, ranker in jobs]
        results = [future.result() for future in futures]
    pool_sizes = [len(sheet["rows"]) for sheet in panel.values()]
    body = {
        "sheets": len(panel),
        "first": min(panel).isoformat(),
        "last": max(panel).isoformat(),
        "ranked_names": [min(pool_sizes), float(np.median(pool_sizes)), max(pool_sizes)],
        "results": results,
    }
    lines = ",\n".join(json.dumps(rounded(r)) for r in body.pop("results"))
    out.write_text(f'{json.dumps(rounded(body))[:-1]}, "results": [\n{lines}\n]}}\n', "utf-8")
    for r in results:
        for cell in r["cells"]:
            g = cell["go on"]
            print(
                f"n={r['names']:3d} {r['ranker']:8s} lags {cell['lags']} models {cell['models']}: "
                f"go on d50 {g['d50']:.3f} d80 {g['d80']:.3f} IC = {g['d50_excess']:.4f} "
                f"{g['d80_excess']:.4f} a pick, x{g['finer_than_h15']:.1f}; false "
                f"mom {cell['momentum']['false']:.3f} scr {cell['screen']['false']:.3f} "
                f"both {g['false']:.3f} stop {g['false_stop']:.3f} theta {g['finds_theta']:.2f}; "
                f"beyond d50 {cell['beyond']['d50_excess']:.4f} "
                f"x{cell['beyond']['finer_than_h15']:.1f} false {cell['beyond']['false']:.3f} "
                f"theta {cell['beyond']['finds_theta']:.2f}"
            )


if __name__ == "__main__":
    main()
