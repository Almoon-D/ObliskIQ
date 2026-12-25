"""What the owner's bar of 50 % a year asks of the ideas, and how much of the account a proof earns.

Exploration (DECISIONS D64), never evidence: arithmetic on ``hurdle.py``'s figures and assumptions.

- Growth is the whole account's, after costs and tax, with ideas at 95 % and the cash floor.
- An account's yearly swings join the market's to the ideas' own (``TRACKING``), as normal draws.
- H19 states its edge for the fifth of the names a model likes best. A book of eight holds the top
  of the ranking, where a linear signal is worth ``top_eight_over_fifth`` as much. Nobody has
  measured that the signal is linear out there.
- The share of the account that grows it most is the excess over the variance (the ideas' own and
  the doubt about their edge), on the two opinions of ``hurdle.py`` after each "go on". The haircut
  is what small US companies trailed a world fund by over ten years (the report).
- Borrowing to hold more of the index: the textbook optimum, before tax and margin calls.

Usage: python -I research/explore/index_hurdle/bar.py <results.json>
"""

import json
import math
import sys
from pathlib import Path
from statistics import NormalDist

sys.path.insert(0, str(Path(__file__).parent))

from hurdle import (
    GO_ON,
    INDEX,
    INDEX_BEFORE_TAX,
    KEPT,
    OPINIONS,
    THETA,
    TRACKING,
    account_over_index,
    ideas_over_index,
)

BAR = math.log(1.5)
MARKET = 0.16  # the world index's yearly volatility
ALL = 0.95  # all the account less the cash floor
HELD = 65
HAIRCUT = 0.132 - 0.109
NAMES, BOOK, FIFTH = 480, 8, 0.2
NORMAL = NormalDist()


def growth(share: float, edge: float, cost: float) -> float:
    """The account's yearly log growth with an index fund as the reserve."""
    return INDEX + account_over_index(share, INDEX, ideas_over_index(edge, cost, HELD))


def edge_for_bar(share: float, cost: float) -> float:
    low, high = 0.0, 1.0
    for _ in range(60):
        middle = (low + high) / 2
        low, high = (middle, high) if growth(share, middle, cost) < BAR else (low, middle)
    return high


def mean_of_top(part: float) -> float:
    """The mean, in standard deviations, of the top ``part`` of a normal ranking."""
    return NORMAL.pdf(NORMAL.inv_cdf(1 - part)) / part


def best_share(opinion: tuple[float, ...], exams: int, cost: float) -> dict[str, float]:
    weights = [prior * said**exams for prior, said in zip(opinion, GO_ON.values(), strict=True)]
    excess = [ideas_over_index(edge, cost, HELD) - KEPT * HAIRCUT for edge in GO_ON]
    total = sum(weights)
    mean = sum(w * x for w, x in zip(weights, excess, strict=True)) / total
    doubt = sum(w * (x - mean) ** 2 for w, x in zip(weights, excess, strict=True)) / total
    return {
        "ideas_over_index": round(mean, 3),
        "pays": round(sum(w for w, x in zip(weights, excess, strict=True) if x > 0) / total, 2),
        "share": round(min(ALL, max(0.0, mean / (TRACKING**2 + doubt))), 2),
    }


def main() -> None:
    out = Path(sys.argv[1])
    swing = math.hypot(MARKET, ALL * TRACKING)
    top = mean_of_top(BOOK / NAMES) / mean_of_top(FIFTH)
    drift = INDEX_BEFORE_TAX + MARKET**2 / 2
    found = {
        "top_eight_over_fifth": round(top, 2),
        "account": [
            {
                "edge": round(edge, 4),
                "round_trip": cost,
                "a_year": round(math.exp(grown) - 1, 3),
                "one_year_at_the_bar": round(1 - NORMAL.cdf((BAR - grown) / swing), 3),
                "three_years_at_the_bar": round(
                    1 - NORMAL.cdf((BAR - grown) * math.sqrt(3) / swing), 3
                ),
            }
            for cost in (0.006, 0.01, 0.02)
            for edge in (0.0, THETA, THETA * top, 2 * THETA, 0.04)
            for grown in (growth(ALL, edge, cost),)
        ],
        "edge_for_the_bar": [
            {
                "share": share,
                "round_trip": cost,
                "a_pick": round(edge, 4),
                "on_h19s_scale_if_the_top_holds": round(edge / top, 4),
            }
            for share in (0.20, 0.50, ALL)
            for cost in (0.006, 0.01, 0.02)
            for edge in (edge_for_bar(share, cost),)
        ],
        "share_a_proof_earns": [
            {"opinion": name, "go_ons": exams, "round_trip": cost, **best_share(prior, exams, cost)}
            for name, prior in OPINIONS.items()
            for exams in (0, 1, 2)
            for cost in (0.006, 0.01, 0.02)
        ],
        "borrowing_for_the_index": [
            {
                "rate": rate,
                "times_the_account": round((drift - rate) / MARKET**2, 1),
                "a_year": round(math.exp(rate + ((drift - rate) / MARKET) ** 2 / 2) - 1, 3),
            }
            for rate in (0.02, 0.035)
        ],
    }
    out.write_text(json.dumps(found, indent=1) + "\n")
    print(json.dumps(found, indent=1))


if __name__ == "__main__":
    main()
