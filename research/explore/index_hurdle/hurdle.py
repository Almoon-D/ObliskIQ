"""What the ideas must earn for the whole live account to match an index fund.

Exploration (DECISIONS D64), never evidence: arithmetic on figures the project already holds.

- The growth of each reserve after costs and Spanish tax is Session 4c's median
  (``research/reports/core-allocation.md``, "Portfolios after tax").
- What an idea's round trip costs comes from the live gate's own code (``capital/viability.py``)
  for a large US share, with the money converted each way and with the dollars held.
- The edge is stated as H19 states it: excess return a pick over 20 sessions, before costs. It is
  taken as an edge over the index, which H19 does not measure (it reads an edge over the other
  names asked), and as lasting as long as an idea is held. Both favour the ideas.
- Growth rates are mixed by weight, less half the variance the ideas add.
- What a "go on" of H19 is worth is Bayes' rule on that registration's own power table and two
  declared opinions of how common an edge is. The opinions are assumptions, not data.
- The tax account is Spain's Cuenta Financia Europa (Real Decreto-ley 29/2026), read in secondary
  sources (docs/knowledge/tax-es.md): one contribution, held ten years, sold whole.

Usage: python -I research/explore/index_hurdle/hurdle.py <repo> <results.json>
"""

import json
import math
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from statistics import NormalDist

from obliskiq.capital.viability import Viability, example_listing
from obliskiq.config.loader import load_config
from obliskiq.domain.thesis import Conviction

INDEX = 0.0713
RESERVES = {"A (today)": 0.0322, "D50": 0.0649, "index fund": INDEX}
#: Cash after tax: what is left of D10 (20 % equities, 80 % cash) once its equities are taken out.
CASH = (0.0195 - 0.2 * INDEX) / 0.8
CASH_FLOOR = 0.05  # config/defaults/capital.yaml
DEFERRAL = 0.0045  # hunter-feasibility.md: what a book that realises every year loses to one held
KEPT = 0.79  # es.yaml, the 21 % band; a loss offsets a gain at the same rate
YEAR = 252
PERIOD = 20
TRACKING = 0.15 * 19 / 15  # thesis-book.md, Power: eight positions fully invested, 19 % a year
THETA = 0.011
EUR_PER_USD = 1 / 1.1028  # hunter-feasibility.md, 2026-11-13
ACCOUNTS = (5_000, 14_000, 50_000, 100_000)
SHARES = (0.20, 0.50, 0.95)
HELD = {"13 weeks": 65}
#: H19, Power: how often the exam reads "go on" at each true edge a pick.
GO_ON = {0.0: 0.01, 0.0025: 0.05, 0.005: 0.22, 0.0075: 0.59, 0.011: 0.95, 0.015: 1.0}
OPINIONS = {
    "sceptical": (0.80, 0.08, 0.06, 0.03, 0.02, 0.01),
    "hopeful": (0.50, 0.15, 0.13, 0.10, 0.08, 0.04),
}
INDEX_BEFORE_TAX = 0.0836  # core-allocation.md, "Portfolios before tax"
BRACKETS = ((6_000, 0.19), (50_000, 0.21), (200_000, 0.23), (300_000, 0.27), (math.inf, 0.30))


def ideas_over_index(edge: float, cost: float, held: float) -> float:
    """The ideas' yearly growth over the index after costs and tax."""
    return KEPT * (YEAR / PERIOD * edge - YEAR / held * cost) - DEFERRAL


def account_over_index(share: float, reserve: float, excess: float) -> float:
    """The account's yearly growth over the index: the ideas, the cash floor and the reserve."""
    drag = 0.5 * (share * TRACKING) ** 2
    rest = 1 - share - CASH_FLOOR
    return share * excess + CASH_FLOOR * (CASH - INDEX) + rest * (reserve - INDEX) - drag


def edge_needed(share: float, reserve: float, cost: float, held: float) -> float:
    """The edge a pick, over 20 sessions and before costs, at which the account ties the index."""
    zero = account_over_index(share, reserve, 0.0)
    return ((-zero / share + DEFERRAL) / KEPT + YEAR / held * cost) * PERIOD / YEAR


def after_go_on(opinion: tuple[float, ...], exams: int) -> dict[str, float]:
    """How likely the edge is to reach H19's theta once ``exams`` exams in a row read "go on"."""
    weights = [prior * said**exams for prior, said in zip(opinion, GO_ON.values(), strict=True)]
    enough = sum(w for w, edge in zip(weights, GO_ON, strict=True) if edge >= THETA)
    return {
        "chance_of_go_on": round(sum(weights), 3),
        "edge_reaches_theta": round(enough / sum(weights), 2),
    }


def savings_tax(gain: float) -> float:
    owed, below = 0.0, 0.0
    for top, rate in BRACKETS:
        owed += rate * max(0.0, min(gain, top) - below)
        below = top
    return owed


def tax_account(amount: float, years: int = 10) -> dict[str, float]:
    gain = amount * (math.exp(INDEX_BEFORE_TAX * years) - 1)
    usual = savings_tax(gain)
    inside = savings_tax(0.8 * max(0.0, gain - 10_000))
    grown = amount + gain
    return {
        "amount": amount,
        "gain": round(gain),
        "tax_outside": round(usual),
        "tax_inside": round(inside),
        "a_year": round(math.log((grown - inside) / (grown - usual)) / years, 4),
    }


def main() -> None:
    repo, out = Path(sys.argv[1]), Path(sys.argv[2])
    settings = load_config(repo / "config").settings
    dollars = Decimal(str(EUR_PER_USD))
    viability = Viability(
        settings,
        rate_to_base=lambda code: dollars if code == "USD" else None,
        on=date(2026, 12, 25),
    )
    large_us = example_listing(settings.capital.viability.examples[0])
    levels = json.loads((out.parent / "holding.json").read_text())["levels"][0]
    HELD["10/20 levels"] = levels["mean_sessions_held"]

    def cost(account: float, share: float) -> tuple[Decimal, float | None, float | None]:
        book = Decimal(str(account * share))
        idea = viability.idea(book, Conviction.NORMAL, large_us, real_money=True, name="")
        if idea.trip is None:
            return idea.size, None, None
        shares = [idea.trip.share_when(converts=flag) for flag in (True, False)]
        return idea.size, *(None if s is None else float(s) for s in shares)

    found: dict[str, object] = {"theta": THETA, "cash_after_tax": round(CASH, 4)}
    found["round_trip"] = [
        {
            "account": account,
            "share": share,
            "idea_eur": float(cost(account, share)[0]),
            "converting": cost(account, share)[1],
            "dollars_held": cost(account, share)[2],
        }
        for account in ACCOUNTS
        for share in SHARES
    ]
    found["account_over_index"] = [
        {
            "reserve": reserve,
            "share": share,
            "round_trip": trip,
            "held": held,
            **{
                f"edge_{edge:.3f}": round(
                    account_over_index(share, growth, ideas_over_index(edge, trip, HELD[held])),
                    4,
                )
                for edge in (0.0, 0.005, THETA, 0.022)
            },
            "edge_needed": round(edge_needed(share, growth, trip, HELD[held]), 4),
        }
        for reserve, growth in RESERVES.items()
        for share in SHARES
        for trip in (0.02, 0.006)
        for held in HELD
    ]
    # An index fund as the reserve: how often the account is ahead of the fund after some years.
    normal = NormalDist()
    found["ahead_of_the_index"] = [
        {
            "edge": edge,
            "share": share,
            "round_trip": trip,
            **{
                f"after_{years}y": round(
                    normal.cdf(
                        account_over_index(share, INDEX, ideas_over_index(edge, trip, 65))
                        * math.sqrt(years)
                        / (share * TRACKING)
                    ),
                    2,
                )
                for years in (1, 3, 5, 10)
            },
        }
        for edge in (0.0, THETA)
        for share in (0.20, 0.50)
        for trip in (0.02, 0.006)
    ]
    found["by_account"] = [
        {
            "account": account,
            "reserve": reserve,
            "edge": edge,
            "a_year": round(gain, 4),
            "eur_a_year": round(gain * account),
        }
        for account in ACCOUNTS
        for reserve in ("A (today)", "index fund")
        for edge in (0.0, THETA)
        if (trip := cost(account, 0.20)[2]) is not None
        for gain in (account_over_index(0.20, RESERVES[reserve], ideas_over_index(edge, trip, 65)),)
    ]
    found["if_the_gap_halves"] = [
        {
            "share": share,
            "round_trip": trip,
            "edge_theta": round(
                account_over_index(
                    share,
                    (RESERVES["A (today)"] + INDEX) / 2,
                    ideas_over_index(THETA, trip, 65),
                ),
                4,
            ),
        }
        for share in SHARES
        for trip in (0.02, 0.006)
    ]
    found["after_go_on"] = [
        {"opinion": name, "exams": exams, **after_go_on(opinion, exams)}
        for name, opinion in OPINIONS.items()
        for exams in (1, 2)
    ]
    found["tax_account"] = [tax_account(amount) for amount in (14_000, 50_000, 100_000)]
    out.write_text(json.dumps(found, indent=1) + "\n")
    print(json.dumps(found, indent=1))


if __name__ == "__main__":
    main()
