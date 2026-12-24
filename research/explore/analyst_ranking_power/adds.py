"""The power of H17 (what a model adds to the facts it is shown) before any call.

Exploration (DECISIONS D64): outside the coverage floor and never evidence. As ``power.py``, it
reads the names' real outcomes (``panel.py``) and a **simulated** model; no model is asked.

**The statistic.** On each sheet the first ``n`` names of the draw are asked in batches of
``BATCH`` (H17), or of as many as the third argument says (H18: a whole sheet, so any number of
at least 160). The answers' ranks and the outcomes' ranks are both cleared, by least squares, of the
batch each name was asked in and of the ranks of every number the question shows (``SHOWN``); the
week's figure is the correlation of what is left. The estimate is the weeks' mean with a
Newey-West error. ``two`` clears the screen's score and momentum alone, ``screen`` the screen's
inputs, momentum and size: what happens when volatility and last month are left out.

**The simulated model** holds a part of the name's real outcome (an IC of ``SKILL_IC``), an opinion
of its own and, per batch, a shift of level. Its opinion is ``sticky`` (one a name, kept through
the window: the case that governs), ``fresh`` (new every week), ``clumped`` (sticky, rounded to
about five different answers) or leans, with a correlation of ``LEAN``, on one fact (``LEANERS``)
or on a taste for whole industries (``division``).

**What is measured.** The weekly figures are centred, so nothing says how any fact did, and
resampled in blocks; a true effect is added and the registered readings are counted on every
resample: ``pays`` (L > 0 and U >= theta), ``small`` (L > 0 and U < theta), ``unknown`` (L <= 0 and
U >= theta) and ``none`` (L <= 0 and U < theta). Effects are in H15's unit, the excess log return
of a pick over the horizon: what the same skill adds to the mean outcome of the top fifth of the
cleared answers.

**H19** (a fourth argument, the names of a sheet after the cutoff) has fewer sheets and more names
on each. It adds the window without each of its quarters, which the memory probe may trim.

Usage: python -I research/explore/analyst_ranking_power/adds.py <dir of the panel files> <out>
[<names a batch> [<names a sheet after the cutoff>]]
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

from obliskiq.research.replay.probe import quarter_of
from obliskiq.research.stats import block_bootstrap_indices, critical_value

SEED = 17
SKILL_IC = 0.05
LEAN = 0.5
BATCH = 40
BATCH_SHIFT = 0.5
REPS = 200
BOOTS = 100
ALPHA = 0.05
#: Newey-West lags and bootstrap block, in sheets: weekly after the cutoff, fortnightly before.
RHYTHM = {"after": (4, 8), "before": (2, 4)}
#: The smallest gross excess a pick worth its cost (the pre-registration's theta).
THETA = 0.011
EFFECTS = (0.0, 0.0025, 0.005, 0.0075, THETA, 0.015)
SCREEN = ("earnings_yield", "gross_profitability", "industry_trend", "momentum", "traded")
SHOWN = (*SCREEN, "volatility", "last_month")
CLEARED = {"shown": SHOWN, "screen": SCREEN, "two": ("score", "momentum")}
LEANERS = ("traded", "momentum", "earnings_yield", "volatility", "last_month")
OPINIONS = ("sticky", "fresh", "clumped", *LEANERS, "division")


def order(cik: int, day: object) -> str:
    return hashlib.sha256(f"{SEED}:{day}:{cik}".encode()).hexdigest()


def normal(x: np.ndarray) -> np.ndarray:
    return norm.ppf((rankdata(x, axis=-1) - 0.5) / x.shape[-1])


def correlation(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Of rows whose mean is nothing."""
    return (a * b).sum(-1) / np.sqrt((a * a).sum(-1) * (b * b).sum(-1))


def newey_west(x: np.ndarray, lags: int) -> tuple[np.ndarray, np.ndarray]:
    """``quant.inference.newey_west_mean``, series by series (``power.py`` checks the same)."""
    n = x.shape[-1]
    mean = x.mean(-1, keepdims=True)
    d = x - mean
    own = (d * d).sum(-1) / n
    total = own.copy()
    for lag in range(1, lags + 1):
        total += 2 * (1 - lag / (lags + 1)) * (d[..., lag:] * d[..., :-lag]).sum(-1) / n
    return mean[..., 0], np.sqrt(np.maximum(total, own) / n)


def drawn(rows: list[dict], day: object, n: int) -> list[dict]:
    pool = [r for r in rows if r["momentum"] is not None and r["volatility"] is not None]
    return sorted(pool, key=lambda r: order(r["cik"], day))[:n]


def simulate(
    sheets: dict, side: str, n: int, opinion: str, cleared_of: str, names_a_batch: int
) -> dict:
    lags, block = RHYTHM[side.partition(",")[0]]
    rng = np.random.default_rng([SEED, n, OPINIONS.index(opinion)])
    everyone = [row for sheet in sheets.values() for row in sheet["rows"]]
    place = {cik: i for i, cik in enumerate(sorted({row["cik"] for row in everyone}))}
    industry = {code: i for i, code in enumerate(sorted({row["division"] for row in everyone}))}
    held = rng.standard_normal((REPS, len(place)))
    taste = rng.standard_normal((REPS, len(industry)))
    rho = 2 * math.sin(math.pi * SKILL_IC / 6)
    weekly, added, excess, graded = [], [], [], []
    for day in sorted(sheets):
        asked = [(i // names_a_batch, r) for i, r in enumerate(drawn(sheets[day]["rows"], day, n))]
        asked = [(batch, row) for batch, row in asked if row["growth"] is not None]
        batch = np.array([b for b, _ in asked])
        names = [row for _, row in asked]
        growth = np.array([row["growth"] for row in names])
        own = held[:, [place[row["cik"]] for row in names]]
        if opinion == "fresh":
            own = rng.standard_normal(own.shape)
        elif opinion in LEANERS or opinion == "division":
            if opinion == "division":
                leaned = taste[:, [industry[row["division"]] for row in names]]
            else:
                leaned = normal(np.array([row[opinion] for row in names]))
            own = LEAN * leaned + math.sqrt(1 - LEAN**2) * own
        shift = BATCH_SHIFT * rng.standard_normal((REPS, batch.max() + 1))[:, batch]
        blind = own + shift
        skilled = rho * normal(growth) + math.sqrt(1 - rho**2) * own + shift
        if opinion == "clumped":
            blind, skilled = np.round(blind), np.round(skilled)
        columns = [(batch == b).astype(float) for b in range(batch.max() + 1)]
        columns += [rankdata([row[fact] for row in names]) for fact in CLEARED[cleared_of]]
        basis = np.linalg.qr(np.array(columns).T)[0]
        left = [
            ranks - (ranks @ basis) @ basis.T
            for ranks in (
                rankdata(growth)[None, :],
                rankdata(skilled, axis=-1),
                rankdata(blind, axis=-1),
            )
        ]
        figure, nothing = correlation(left[1], left[0]), correlation(left[2], left[0])
        weekly.append(figure)
        added.append(figure - nothing)
        fifth = len(names) // 5
        gained, lost = (growth[np.argsort(-kept, axis=-1)[:, :fifth]].mean(-1) for kept in left[1:])
        excess.append(gained - lost)
        graded.append(len(names))
    series = np.array(weekly).T
    per_ic = float(np.mean(excess) / np.mean(added))
    paths = block_bootstrap_indices(len(sheets), block=block, n_boot=BOOTS, seed=SEED)
    mean, se = newey_west((series - series.mean(-1, keepdims=True))[:, paths], lags)
    found = {
        "side": side,
        "names": n,
        "opinion": opinion,
        "cleared_of": cleared_of,
        "sheets": len(sheets),
        "graded_a_sheet": float(np.mean(graded)),
        "excess_per_ic": per_ic,
        "sd_weekly": float(series.std(-1).mean()),
        "models": {},
    }
    for tests in (1, 2):
        z = critical_value(ALPHA, tests)
        low, high = (mean - z * se) * per_ic, (mean + z * se) * per_ic
        readings = {}
        for effect in EFFECTS:
            adds, pays = low + effect > 0, high + effect >= THETA
            readings[str(effect)] = {
                "pays": float((adds & pays).mean()),
                "small": float((adds & ~pays).mean()),
                "unknown": float((~adds & pays).mean()),
                "none": float((~adds & ~pays).mean()),
            }
        found["models"][str(tests)] = {
            "d50": -float(np.quantile(low, 0.5)),
            "d80": -float(np.quantile(low, 0.2)),
            "readings": readings,
        }
    return found


def rounded(value: object) -> object:
    if isinstance(value, float):
        return round(value, 5)
    if isinstance(value, dict):
        return {k: rounded(v) for k, v in value.items()}
    return value


def recent(panel: dict[str, dict], n: int, names_a_batch: int) -> list[tuple[str, int, str, str]]:
    """H19's cases; the window without a quarter is added to the panel under its own name."""
    jobs = [("after", n, opinion, "shown") for opinion in OPINIONS]
    jobs += [("after", m, "sticky", "shown") for m in (120, n - names_a_batch, n + names_a_batch)]
    for quarter in sorted({quarter_of(day) for day in panel["after"]}):
        kept = {day: v for day, v in panel["after"].items() if quarter_of(day) != quarter}
        panel[f"after, no {quarter}"] = kept
        jobs.append((f"after, no {quarter}", n, "sticky", "shown"))
    return [*jobs, ("before", names_a_batch, "sticky", "shown")]


def main() -> None:
    folder, out = Path(sys.argv[1]), Path(sys.argv[2])
    names_a_batch = int(sys.argv[3]) if len(sys.argv) > 3 else BATCH
    panel: dict[str, dict] = {"after": {}, "before": {}}
    for side, sheets in panel.items():
        for path in sorted(folder.glob(f"panel_{side}_*.pkl")):
            sheets |= pickle.loads(path.read_bytes())
    if len(sys.argv) > 4:
        jobs = recent(panel, int(sys.argv[4]), names_a_batch)
    else:
        jobs = [("after", n, opinion, "shown") for n in (80, 120, 160) for opinion in OPINIONS]
        jobs += [
            ("after", 120, opinion, cleared_of)
            for cleared_of in ("two", "screen")
            for opinion in ("sticky", "momentum", "volatility", "division")
        ]
        jobs += [("before", n, "sticky", "shown") for n in (80, 120, 160)]
    with ProcessPoolExecutor(4) as pool:
        futures = [pool.submit(simulate, panel[job[0]], *job, names_a_batch) for job in jobs]
        results = [future.result() for future in futures]
    lines = ",\n".join(json.dumps(rounded(r)) for r in results)
    out.write_text(f'{{"theta": {THETA}, "results": [\n{lines}\n]}}\n', "utf-8")
    for r in results:
        two = r["models"]["2"]
        shares = "; ".join(
            f"{effect}: " + "/".join(f"{share:.2f}" for share in two["readings"][effect].values())
            for effect in ("0.0", "0.005", str(THETA), "0.015")
        )
        print(
            f"{r['side']:6s} {r['sheets']} n={r['names']} {r['opinion']:14s} {r['cleared_of']:10s} "
            f"graded {r['graded_a_sheet']:.1f} per IC {r['excess_per_ic']:.3f} "
            f"sd {r['sd_weekly']:.3f} d50 {two['d50']:.4f} d80 {two['d80']:.4f} "
            f"pays/small/unknown/none {shares}"
        )


if __name__ == "__main__":
    main()
