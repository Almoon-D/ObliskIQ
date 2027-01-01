"""The report of each reading of the exam on companies' filings (H20), in plain words.

A result is given with what it does not say, as the registration fixes it, and with the two
comparisons with the world fund, H20's own and the one on picks chosen on their day; the owner
decides what follows. The first report says nothing about companies by size. Every number is the
grader's.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Final

from ...store.reading import ReadingReport
from ..prereg_reading import AnalystReadingSpec, EventKind, Group
from .read_exam import BAR, FEW, Figure, FundYardstick, GroupResult, KnownThen, Made, Why
from .read_run import FALLBACK

READING: Final = {"go_on": "Go on", "stop": "Stop", "cannot_tell": "Cannot tell"}
WHOSE: Final[dict[Group, str]] = {
    "all": "companies of every kind",
    "small": "small companies alone",
}
KIND_WORDS: Final[dict[EventKind, str]] = {
    "spin": "spin-offs",
    "merger": "mergers paid in shares",
    "tender_own": "offers for its own securities",
    "tender_target": "answers to somebody else's offer",
    "exit": "exits from bankruptcy",
    "sale": "sales of a business",
    "buyback": "purchases of its own shares approved",
    "buyback_results": "the same, with results",
    "cluster": "several insiders buying",
}


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:+.1%}"


class _Words:
    """A correlation of one group said in money: the excess of a pick, before costs."""

    def __init__(self, spec: AnalystReadingSpec, group: Group) -> None:
        self.spec = spec
        self.group: Group = group
        self.unit = float(spec.statistic.excess_per_unit[group])
        self.theta = float(spec.statistic.theta[group])
        self.sessions = spec.outcome.horizon_sessions

    def money(self, value: float | None) -> str:
        return "n/a" if value is None else _pct(value * self.unit)

    def said(self, value: float | None) -> str:
        return "not measured" if value is None else f"{value:+.3f} ({self.money(value)} a pick)"

    def figure(self, found: Figure | None) -> str:
        if found is None:
            return "could not be measured"
        return (
            f"{found.estimate:+.3f} over {found.n} filings in {found.months} months, interval "
            f"[{found.low:+.3f}, {found.high:+.3f}]: {self.money(found.estimate)} a pick, between "
            f"{self.money(found.low)} and {self.money(found.high)}"
        )


def plain(result: GroupResult, words: _Words) -> str:
    """What the reading says and what it does not, for a reader without statistics."""
    needed = words.money(words.theta)
    estimate = None if result.figure is None else result.figure.estimate
    said: dict[Why, str] = {
        "adds": (
            "From what companies file, this model reads something the simple facts about them do "
            f"not hold: about {words.money(estimate)} a pick over {words.sessions} sessions, "
            "before costs. It may pay for its own trading. This does not say that it beats an "
            "index fund: the comparison below does."
        ),
        "ruled_out": (
            f"An edge large enough to pay for its own trading ({needed} a pick) is ruled out for "
            "this model. This says nothing about a stronger model, and it is not proof that this "
            "one reads nothing: a smaller edge may exist, and it would not pay."
        ),
        "remembering": (
            "The exam did not decide. The answers are related to what happened, but not enough on "
            "the filings made after the model was public, the ones it cannot have seen: it may be "
            "memory. This is not evidence against the model."
        ),
        "undecided": (
            "The exam did not decide. A useful edge is possible and so is none. This is not "
            "evidence against the model."
        ),
        "few_months": (
            "The exam did not decide: too few months could be read once those the model remembers "
            "were left out. This is not evidence against the model."
        ),
        "few_graded": (
            "The exam did not decide: too many filings were left without a valid answer or without "
            "an outcome. This is not evidence against the model."
        ),
        "all_alike": (
            "The exam did not decide: once the simple facts are taken out, the model's answers do "
            "not tell one filing from another. This is not evidence against a stronger model."
        ),
        "not_evaluable": (
            "The exam could not be given: too few of its first answers were valid, twice. Nothing "
            "is concluded about what it reads."
        ),
    }
    return said[result.why]


def bar(result: GroupResult, words: _Words) -> str:
    """What the reading means for the owner's 50 % a year."""
    needed = BAR[words.group]
    if result.figure is None:
        return "Nothing can be said about the owner's 50 % a year."
    if result.figure.high < needed:
        return (
            "**This model cannot reach the owner's 50 % a year.** That needs "
            f"{words.money(needed)} a pick on this scale, and the most it may hold is "
            f"{words.money(result.figure.high)}."
        )
    return (
        f"The owner's 50 % a year needs {words.money(needed)} a pick on this scale: the interval "
        "does not rule it out"
        + (", and it is above it." if result.figure.low >= needed else ", nor shows it.")
    )


def against_fund(found: FundYardstick | None, words: _Words) -> list[str]:
    """The second yardstick: it does not decide, and real money is not proposed without it."""
    if found is None:
        return ["The comparison with the world fund could not be made."]
    fund = words.spec.yardsticks.fund
    cost = float(fund.round_trip_cost)
    return [
        f"The fifth it likes best ({found.picks} picks), held {words.sessions} sessions in euros, "
        f"less the world index fund ({fund.symbol}) over the same sessions: {_pct(found.gross)} a "
        f"pick before costs and **{_pct(found.net)} after a round trip of {cost:.0%}**: "
        + ("**they beat the fund.**" if found.beats else "**they do not beat the fund.**")
        + " Real money is not proposed without that.",
        "",
        f"- The average filing, whatever the model says: {_pct(found.every_event)} against the "
        "fund, before costs.",
        "- At the cost model's own round trip: " + _sizes(found.by_size) + ".",
    ]


def against_fund_then(found: KnownThen | None, words: _Words) -> list[str]:
    """The same comparison on the filings picked with what was known on their day."""
    asked = "**Chosen on their day**, with only what was known by then (DECISIONS D242): "
    if found is None:
        return [asked + "the comparison could not be made, which counts as not beating the fund."]
    cost = float(words.spec.yardsticks.fund.round_trip_cost)
    since, later = found.since_release
    return [
        asked + f"{found.graded} picks, {_pct(found.gross)} a pick less the fund before costs and "
        f"**{_pct(found.net)} after a round trip of {cost:.0%}**: "
        + ("**they beat the fund.**" if found.beats else "**they do not beat the fund.**")
        + " The fifth above is drawn at the end and nobody could have bought it; this list could "
        "be. Real money is not proposed without both.",
        "",
        *(
            []
            if found.enough
            else ["- Too many of the picks have no outcome for the comparison to count."]
        ),
        f"- Of the {found.picks} picks that count, {found.picks - found.graded} without an outcome "
        f"and {found.shared} in the fifth above too.",
        f"- With the same money each month: {_pct(found.by_month)} after costs. Picks filed since "
        f"{words.spec.model.weights_public_from.isoformat()}, which cannot be memory: "
        + ("none." if since is None else f"{_pct(since)} after costs ({later} picks)."),
        "- At the cost model's own round trip: " + _sizes(found.by_size) + ".",
        "- It is a mean over the picks and not an account: a book of a few holds some of them.",
    ]


def _sizes(by_size: Sequence[tuple[Decimal, float | None, int]]) -> str:
    return "; ".join(
        f"{_pct(net)} on EUR {value} ({priced} picks it can price)"
        for value, net, priced in by_size
    )


def follows(result: GroupResult, words: _Words) -> str:
    """What the registration says follows, always proposed and never applied."""
    first = result.group == "all"
    if result.reading == "go_on":
        reaches = result.figure is not None and result.figure.estimate >= words.theta
        beats = result.fund is not None and result.fund.beats
        then = result.known_then is not None and result.known_then.beats
        return (
            "This model reading special situations is proposed as a segment on paper, and the same "
            "exam again on later filings, registered before its first call; it cannot be read "
            "before the search ends on 31 July 2027, so the owner is asked whether to extend it. "
            + (
                "Real money then follows the steps the ROADMAP gives: eight clean weeks on paper "
                "and a round trip of 1 % or less."
                if reaches and beats and then
                else "It opens nothing for real money: "
                + " and ".join(
                    reason
                    for reason, holds in (
                        ("the estimate is under what pays for its trading", not reaches),
                        ("its favourites do not beat the world fund", not beats),
                        ("those chosen on their day do not beat it", not then),
                    )
                    if holds
                )
                + "."
            )
        )
    if first:
        return "The second reading is still made: it costs nothing, and it is the question."
    if result.reading == "stop":
        return "This model gets no slot. After both readings the ROADMAP's own steps apply."
    return (
        "After both readings: no real money and no new exam on this model unless the first one "
        "says otherwise; the ROADMAP's end of the search applies on 31 July 2027."
    )


def _memory(result: GroupResult, spec: AnalystReadingSpec) -> list[str]:
    if not result.recalls:
        return ["- Memory questions: not asked."]
    alpha = float(spec.probe.alpha_a_quarter)
    controls = [r for r in result.recalls if r.quarter in spec.probe.control_quarters]
    return [
        "- Memory questions, by quarter: "
        + "; ".join(
            f"{r.quarter} {r.hits} right of {r.answered} (saying always the same: {r.majority:.0%})"
            + (", left out" if r.quarter in result.trimmed else "")
            for r in result.recalls
        )
        + f". It remembers {sum(r.recalled(alpha) for r in controls)} of the {len(controls)} "
        "quarters its training covers; with none, the questions cannot tell whether it remembers."
    ]


def group_lines(result: GroupResult, words: _Words) -> list[str]:
    """The figures of a reading, and those beside it that never decide."""
    spec = words.spec
    setting = ", at the provider's own temperature" if result.state.setting == FALLBACK else ""
    since = spec.model.weights_public_from.isoformat()
    lines = [
        f"- **The reading**: {words.figure(result.figure)}. An edge pays for its trading from "
        f"{words.theta} ({words.money(words.theta)} a pick). "
        f"D62's outcome: {result.outcome.value}.",
        f"- Filed since {since}, when nothing new could enter the model: "
        f"{words.said(result.since_release)}; {words.theta / 2:.3f} needed. Before: "
        f"{words.said(result.before_release)}.",
        f"- Filings: {result.asked} asked{setting}, {result.asked - result.answered} without a "
        f"valid answer, {result.answered - result.graded} answered without an outcome, "
        f"{result.graded} graded, {result.kept} read; {result.unpriced} more had no price in any "
        f"source. {result.gone_share:.0%} of the graded are of companies no longer listed.",
    ]
    if result.asked_on is not None:
        first, last = result.asked_on
        lines.append(f"- Asked from {first.isoformat()} to {last.isoformat()}.")
    lines += [
        *_memory(result, spec),
        "",
        "Beside it, never decisive:",
        "",
        *(
            f"- Over {sessions} sessions: {words.figure(found)}."
            for sessions, found in result.beside.items()
        ),
        *(
            [f"- With the quarters it remembers: {words.figure(result.untrimmed)}."]
            if result.trimmed
            else []
        ),
        "- By kind of filing: "
        + "; ".join(
            f"{KIND_WORDS[kind.kind]} "
            + (
                f"({kind.events}): too few to say anything"
                if kind.events < FEW
                else f"({kind.events}): "
                + ("n/a" if kind.estimate is None else f"{kind.estimate:+.3f}")
            )
            for kind in result.kinds
        )
        + ".",
    ]
    return lines


def report_text(made: Made, spec: AnalystReadingSpec, *, as_of: date) -> str:
    result = made.result
    words = _Words(spec, result.group)
    lines = [
        f"# Whether a model that reads companies' filings picks the winners (H20): the "
        f"{spec.group(result.group).reading} reading",
        "",
        f"Graded on {as_of.isoformat()} from the replay's own store, under "
        "`research/preregistrations/analyst-reads-events.md` (locked). The record is the replay's: "
        "never pooled with shadow, paper or live, never read by another hypothesis, and it moves "
        "no capital. Not investment advice.",
        "",
        f"## {result.model_id}, {WHOSE[result.group]}: {READING[result.reading]}",
        "",
        plain(result, words),
        "",
        bar(result, words),
        "",
        "**What follows, for the owner to decide:** " + follows(result, words),
        "",
    ]
    if result.asked:
        lines += [
            "## Against the world index fund",
            "",
            *against_fund(result.fund, words),
            "",
            *against_fund_then(result.known_then, words),
            "",
            "## The figures",
            "",
            *group_lines(result, words),
            "",
        ]
    if made.again is not None:
        again = _Words(spec, "all")
        lines += [
            "Companies of all sizes again, the filings of the first reading on today's closes: "
            f"{again.figure(made.again.figure)}. Chosen on their day, against the world fund: "
            + (
                "not measured."
                if made.again.known_then is None
                else f"{_pct(made.again.known_then.net)} a pick after costs."
            ),
            "",
        ]
    return "\n".join(lines).rstrip() + "\n"


def as_record(made: Made, spec: AnalystReadingSpec, *, as_of: date) -> ReadingReport:
    result = made.result
    return ReadingReport(
        companies=result.group,
        read_on=as_of,
        reading=result.reading,
        estimate=None if result.figure is None else result.figure.estimate,
        beats_fund=None if result.fund is None else result.fund.beats,
        report=report_text(made, spec, as_of=as_of),
    )
