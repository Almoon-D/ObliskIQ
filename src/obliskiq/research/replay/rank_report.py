"""The exam's report (``research/reports/analyst-adds-sheet.md``; H18) and its cost, in plain words.

Every reading is given with what it does not say, as the registration fixes it, and what it
proposes; the owner decides. Every number is the grader's.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Sequence
from datetime import date
from typing import Final

from ...quant.inference import MeanEstimate
from ..prereg_ranking import AnalystRankingSpec
from .rank_grade import ModelResult, RankBook, Why
from .rank_run import FALLBACK, Quote

READING: Final = {"go_on": "Go on", "stop": "Stop", "cannot_tell": "Cannot tell"}


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:+.2%}"


class _Words:
    """A correlation said in money: the excess of a pick over the horizon, before costs."""

    def __init__(self, spec: AnalystRankingSpec) -> None:
        self.spec = spec
        self.unit = float(spec.statistic.excess_per_unit)
        self.theta = float(spec.statistic.theta)
        self.sessions = spec.outcome.horizon_sessions

    def money(self, value: float | None) -> str:
        return "n/a" if value is None else _pct(value * self.unit)

    def estimate(self, found: MeanEstimate) -> str:
        if found.mean is None or found.ci is None:
            return f"{found.n} weeks, too few to read ({self.spec.statistic.min_weeks} needed)"
        low, high = found.ci
        return (
            f"{found.mean:+.4f} over {found.n} weeks, interval [{low:+.4f}, {high:+.4f}]: "
            f"{self.money(found.mean)} a pick, between {self.money(low)} and {self.money(high)}"
        )


def plain(result: ModelResult, words: _Words) -> str:
    """What the reading says and what it does not, for a reader without statistics."""
    mean = result.after.mean or 0.0
    needed = words.money(words.theta)
    small = result.after.ci is not None and result.after.ci[0] > 0
    said: dict[Why, str] = {
        "adds": (
            "On dates it could not know, this model knew something about these companies that the "
            f"simple facts do not say: about {words.money(mean)} a pick over {words.sessions} "
            "sessions, before costs. "
            + (
                "That is enough to pay for its own trading, if it lasts."
                if mean >= words.theta
                else f"It may still be too small to pay for its own trading, which needs {needed}."
            )
        ),
        "ruled_out": (
            f"An edge large enough to pay for its own trading ({needed} a pick) is ruled out. "
            + (
                "That is not to say that it adds nothing: it adds something, too small to pay."
                if small
                else "That is not proof that it adds nothing at all: a smaller edge may exist, and "
                "it would not pay."
            )
        ),
        "remembering": (
            "What looks like knowledge is memory: it adds something on dates its training covers, "
            "nothing on later ones, and the drop itself is clear."
        ),
        "undecided": (
            "The exam did not decide. A useful edge is possible and so is none. This is not "
            "evidence against the model."
        ),
        "few_weeks": (
            "The exam did not decide: too few weeks could be graded. This is not evidence against "
            "the model."
        ),
        "control_unread": (
            "It seems to add something, but too few weeks before its cutoff could be graded to "
            "rule out memory, so the exam does not decide. This is not evidence against the model."
        ),
        "not_evaluable": (
            "The exam could not be given: its answers came back incomplete, twice. Nothing is "
            "concluded about what it knows."
        ),
    }
    return said[result.why]


def proposals(book: RankBook, theta: float) -> list[str]:
    """What the readings propose together, never applied."""
    going = [m for m in book.models if m.reading == "go_on"]
    stopped = [m for m in book.models if m.reading == "stop"]
    lines = []
    if going:
        reaches = any((m.after.mean or 0.0) >= theta for m in going)
        lines.append(
            f"{', '.join(m.model_id for m in going)}: proposed to the owner as the trading "
            "segment. "
            + (
                "The live share for ideas is put to the owner again."
                if reaches
                else "The live share for ideas stays as it is: the estimate does not reach what "
                "pays for its trading."
            )
        )
    if len(stopped) == len(book.models):
        lines.append(
            "The analyst takes no slot and spends nothing; the book takes the owner's ideas, the "
            "rest is the reserve, and a plain index fund is the alternative to weigh."
        )
    elif stopped:
        lines.append(f"{', '.join(m.model_id for m in stopped)}: proposed to lose its paid work.")
    if not going and len(stopped) < len(book.models):
        lines.append(
            "The cheapest segment goes on being graded forward; the paid ones pause to save money, "
            "not because they failed. One new registration at most follows, on company text."
        )
    return lines


def _beside(result: ModelResult, words: _Words) -> list[str]:
    found = result.beside
    lines = [
        f"- Cleared only of the screen's score and 12-1 momentum: {words.estimate(found.two)}.",
        "- Its ranking less the screen's own: "
        f"{words.estimate(found.screen)}; less momentum's: {words.estimate(found.momentum)}.",
        f"- Without its best week: {words.estimate(found.without_best)}.",
        f"- Untrimmed by the memory probe: {words.estimate(found.untrimmed)}.",
        f"- First half of the window: {words.estimate(found.halves[0])}; second half: "
        f"{words.estimate(found.halves[1])}.",
        "- The fifth it likes best, over the names asked: "
        f"{_pct(found.fifth_gross)} a pick before costs"
        + "".join(
            f"; {_pct(f.mean)} after them on EUR {f.trade_value} ({f.priced} picks"
            + (f", {f.unpriced} the cost model cannot price" if f.unpriced else "")
            + ")"
            for f in found.fifths
        )
        + ".",
    ]
    return lines


def _probe(result: ModelResult) -> str:
    if not result.probe:
        return "- Memory probe: not asked."
    return (
        "- Memory probe: "
        + "; ".join(
            f"{r.quarter} {r.hits}/{r.answered} hits against a majority of {r.majority:.0%}"
            + (" (trimmed)" if r.quarter in result.trimmed else "")
            for r in result.probe
        )
        + "."
    )


def model_lines(result: ModelResult, words: _Words) -> list[str]:
    state = result.state
    setting = ", on the fallback setting" if state.setting == FALLBACK else ""
    lines = [
        f"## {result.model_id}: {READING[result.reading]}",
        "",
        plain(result, words),
        "",
        f"- **After the cutoff, the reading that counts**: {words.estimate(result.after)}"
        + (f"; quarters trimmed: {', '.join(result.trimmed)}" if result.trimmed else "")
        + f". D62's outcome: {result.outcome.value}.",
        f"- Before the cutoff, the control: {words.estimate(result.before)}.",
        "- Before minus after: "
        + (
            "not measured"
            if result.leak is None
            else f"{result.leak.difference:+.4f}, interval [{result.leak.interval[0]:+.4f}, "
            f"{result.leak.interval[1]:+.4f}]"
        )
        + ("; **remembering**." if result.remembering else "; not remembering."),
        f"- Batches: {state.asked} asked{setting}, {state.valid} valid; {result.unanswered} names "
        f"without an answer, {result.no_outcome} without an outcome, {result.small_weeks} weeks "
        "with too few names.",
        f"- Asked from {result.asked_on[0].isoformat()} to {result.asked_on[1].isoformat()}.",
        _probe(result),
        "",
        "Beside it, never decisive:",
        "",
        *_beside(result, words),
        "",
    ]
    return lines


def report_text(book: RankBook, spec: AnalystRankingSpec, *, as_of: date) -> str:
    words = _Words(spec)
    missing = ", ".join(
        f"{side} the cutoff {'unknown' if share is None else f'{share:.0%}'}"
        for side, share in book.missing.items()
    )
    lines = [
        "# What the analyst's models add to the facts they are shown (H18)",
        "",
        f"Graded on {as_of.isoformat()} from the replay's own store, under "
        "`research/preregistrations/analyst-adds-sheet.md` (locked). The record is the replay's: "
        "never pooled with shadow, paper or live, never read by H13, H14 or H15, and it moves no "
        "capital. Not investment advice.",
        "",
        "**What follows, for the owner to decide:** " + " ".join(proposals(book, words.theta)),
        "",
        f"An edge pays for its own trading from {words.money(words.theta)} a pick over "
        f"{words.sessions} sessions, before costs (θ = {spec.statistic.theta}). The confidence "
        f"level is split over {book.tests} (the models past the minimum, at least one). The "
        f"replay's store has cost {book.spent:.2f} USD in all at the paid price, which a "
        "provider's free plan does not charge. Companies with no ticker or price "
        f"today are in no sheet: {missing}. Google states no cutoff for these models: "
        f"{spec.cutoff} is inherited from their base model's card.",
        "",
    ]
    for result in book.models:
        lines += model_lines(result, words)
    return "\n".join(lines).rstrip() + "\n"


def cost_lines(quotes: Sequence[Quote], *, spent: float, cap: float) -> list[str]:
    """The worst case of what is left, at each day's prices; nothing has been asked for it."""
    lines = []
    for on in sorted({q.on for q in quotes}):
        mine = [q for q in quotes if q.on == on]
        lines.append(f"At the prices of {on.isoformat()}, the most that is left can cost:")
        lines += [
            f"  {q.model}: {q.worst_usd:.2f} USD ({q.questions} memory questions, {q.batches} "
            f"batches: {q.calls} calls, on its {q.setting} setting)"
            + (
                f"; {q.fallback_usd:.2f} if its first check fails"
                if q.fallback_usd != q.worst_usd
                else ""
            )
            for q in mine
        ]
        total, most = sum(q.worst_usd for q in mine), sum(q.fallback_usd for q in mine)
        lines.append(
            f"  in all: {total:.2f} USD, or {most:.2f} if every first check fails; with the "
            f"{spent:.2f} spent so far, llm.replay.max_usd has to be at least {spent + total:.2f} "
            f"to run it and {spent + most:.2f} to finish it whatever happens (now {cap:.2f})"
        )
    return lines
