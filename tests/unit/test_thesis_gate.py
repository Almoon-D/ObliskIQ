"""The thesis book's engine: the draft screen, the gate's reason codes, sizes and slots, the
thesis's own exits and the grade of a closed thesis.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from thesis_rig import HORIZON, ISIN, NOW, TODAY, approved, draft, facts, fill, instrument, thesis

from obliskiq.config import ObliskConfig
from obliskiq.domain.thesis import Conviction, ThesisSource, ThesisState, View
from obliskiq.engines.fx.outlook import Kept
from obliskiq.engines.thesis.book import Slot, base_size, position_size
from obliskiq.engines.thesis.exits import exit_due
from obliskiq.engines.thesis.friction import RoundTrip
from obliskiq.engines.thesis.gate import (
    Reason,
    ThesisGate,
    describe,
    gain_to_loss,
    highest_entry,
    screen,
    view_findings,
)
from obliskiq.engines.thesis.grading import grade, payoff_words, record

D = Decimal


@pytest.fixture
def gate(shipped_settings: ObliskConfig) -> ThesisGate:
    return ThesisGate(shipped_settings.thesis)


def codes(found: Any) -> list[str]:
    return [finding.code.value for finding in found]


# ── the draft on its own words ──


def test_a_complete_draft_passes_the_screen() -> None:
    assert screen(draft(), today=TODAY) == []
    assert screen(draft(entry_max=D(50), enter_by=TODAY), today=TODAY) == []


@pytest.mark.parametrize(
    ("missing", "words"),
    [
        ({"target": None}, "it has no target"),
        ({"invalidation": None}, "it has no invalidation"),
        ({"horizon": None}, "it has no horizon"),
        ({"expectation": None}, "what is expected"),
        ({"expectation": "  "}, "what is expected"),
        ({"symbol": None}, "name one instrument"),
        ({"candidate": "US:APPLE", "isin": ISIN}, "name one instrument"),
        ({"symbol": None, "candidate": "US:APPLE"}, "needs its ISIN"),
    ],
)
def test_an_incomplete_idea_is_refused_with_its_reason(missing: dict[str, Any], words: str) -> None:
    found = screen(draft(**missing), today=TODAY)
    assert codes(found) == [Reason.INCOMPLETE.value]
    assert all(finding.permanent for finding in found)
    assert words in describe(found)


def test_every_missing_field_is_named_at_once() -> None:
    found = screen(draft(target=None, invalidation=None, horizon=None), today=TODAY)
    assert codes(found) == ["incomplete", "incomplete", "incomplete"]


def test_levels_that_describe_a_fall_are_a_short_and_are_refused() -> None:
    found = screen(draft(target=D(30), invalidation=D(40)), today=TODAY)
    assert codes(found) == [Reason.SHORT.value]
    assert "the book never shorts" in found[0].reason


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"target": D(0)}, "levels"),
        ({"invalidation": D("-1")}, "levels"),
        ({"entry_max": D(70)}, "levels"),
        ({"entry_max": D(40)}, "levels"),
        ({"horizon": TODAY}, "dates"),
        ({"enter_by": TODAY - timedelta(days=1)}, "dates"),
        ({"enter_by": HORIZON + timedelta(days=1)}, "dates"),
        ({"source": ThesisSource.ANALYST, "conviction": Conviction.MAX}, "conviction"),
    ],
)
def test_levels_dates_and_a_borrowed_conviction_are_refused(
    changes: dict[str, Any], code: str
) -> None:
    assert codes(screen(draft(**changes), today=TODAY)) == [code]


def test_a_bearish_idea_is_held_only_as_a_defensive_instrument() -> None:
    risky, gold = instrument(), instrument(symbol="SGLD", defensive=True)
    found = view_findings(View.BEARISH, risky)
    assert codes(found) == [Reason.BEARISH_NOT_DEFENSIVE.value]
    assert found[0].permanent
    assert "never shorts" in found[0].reason
    assert view_findings(View.BEARISH, gold) == []
    assert view_findings(View.BULLISH, risky) == []


# ── sizes and slots ──


def test_the_base_size_is_the_capital_over_the_positions(shipped_settings: ObliskConfig) -> None:
    config = shipped_settings.thesis
    assert base_size(D(1000), config) == D(125)
    assert position_size(D(1000), Conviction.NORMAL, config) == D(125)
    assert position_size(D(1000), Conviction.HIGH, config) == D("187.5")
    assert position_size(D(1000), Conviction.MAX, config) == D(250)


def test_max_conviction_never_passes_the_position_cap(shipped_settings: ObliskConfig) -> None:
    config = shipped_settings.thesis
    eager = config.model_copy(
        update={"conviction": config.conviction.model_copy(update={"max": D(5)})}
    )
    cap = config.caps.position * D(1000)
    assert position_size(D(1000), Conviction.MAX, eager) == cap == D(250)
    judged = ThesisGate(eager).evaluate(thesis(conviction=Conviction.MAX), facts())
    assert judged.passed
    assert judged.size_base == cap
    assert judged.quantity is not None
    assert judged.quantity * D(45) <= cap


@pytest.mark.parametrize("idea", [thesis(), approved()], ids=["new", "approved"])
def test_the_ideas_together_never_take_more_than_the_book_s_capital(
    gate: ThesisGate, idea: Any
) -> None:
    """DECISIONS D243: the last idea is cut to what the capital has left, down to half its size."""

    def judged(committed: str) -> Any:
        return gate.evaluate(idea, facts(committed=D(committed), minimum=D(40)))

    assert judged("875").size_base == D(125)  # exactly what is left
    assert judged("900").size_base == D(100)
    assert judged("937.5").size_base == D("62.5")  # half of it, the least it is bought at
    below = judged("937.6")
    assert (codes(below.findings), below.permanent) == (["book_capital"], ())
    assert (below.size_base, below.quantity) == (None, None)
    assert "62.40" in below.findings[0].reason
    assert codes(judged("1200").findings) == ["book_capital"]


# ── the gate ──


def test_an_idea_that_passes_is_sized_in_whole_units(gate: ThesisGate) -> None:
    judged = gate.evaluate(thesis(), facts())
    assert judged.passed
    assert judged.permanent == ()
    assert (judged.size_base, judged.quantity) == (D(125), D(2))  # two units at 45


def test_an_idea_in_tokyo_is_sized_by_the_hundred(gate: ThesisGate) -> None:
    """A lot of 100 at 45 yen is 27 euros at 0.006: 125 euros buy four of them, not 462 shares."""
    yen = {"reference": D(45), "rate": D("0.006"), "lot": D(100)}
    judged = gate.evaluate(thesis(), facts(**yen))
    assert (judged.size_base, judged.quantity) == (D(125), D(400))
    small = gate.evaluate(thesis(), facts(**yen, capital=D(200)))
    (finding,) = small.findings
    assert finding.code.value == "too_small"
    assert "less than one lot of 100" in finding.reason


def test_the_brake_s_share_sizes_a_new_entry_and_one_approved_before_it(gate: ThesisGate) -> None:
    braked = gate.evaluate(thesis(conviction=Conviction.MAX), facts(entry_size=D("0.5")))
    assert (braked.size_base, braked.quantity) == (D(125), D(2))  # half of 250, two units at 45
    small = gate.evaluate(thesis(), facts(entry_size=D("0.5"), minimum=D(100)))
    assert [(f.code.value, f.permanent) for f in small.findings] == [("too_small", False)]
    waiting = gate.evaluate(approved(), facts(entry_size=D("0.5"), minimum=D(40)))
    assert (waiting.size_base, waiting.quantity) == (D("62.5"), D(1))


@pytest.mark.parametrize(
    ("changes", "code", "permanent"),
    [
        ({"prohibited": ("X reads as a leveraged product",)}, "prohibited_product", True),
        ({"ineligible": "no KID"}, "ineligible", True),
        ({"held_elsewhere": "the core book holds EMIM"}, "held_elsewhere", True),
        ({"reference": D(60)}, "target_passed", True),
        ({"reference": D(40)}, "invalidated", True),
        ({"reference": None}, "no_quote", False),
        ({"rate": None}, "no_quote", False),
        ({"reference": D(55)}, "gain_to_loss", False),
        ({"capital": D(0)}, "no_capital", False),
        ({"daily_value": None}, "liquidity_unmeasured", False),
        ({"sessions": 19}, "liquidity_unmeasured", False),
        ({"daily_value": D(1000)}, "illiquid", True),
        ({"minimum": D(500)}, "too_small", False),
        ({"reference": D("41"), "capital": D(300)}, "too_small", False),
    ],
)
def test_each_finding_has_its_code(
    gate: ThesisGate, changes: dict[str, Any], code: str, permanent: bool
) -> None:
    judged = gate.evaluate(thesis(), facts(**changes))
    assert not judged.passed
    assert judged.size_base is None
    assert code in codes(judged.findings)
    found = next(f for f in judged.findings if f.code.value == code)
    assert found.permanent is permanent
    assert bool(judged.permanent) is any(f.permanent for f in judged.findings)


def trip(share: str, *, converts: bool = True, gaps: tuple[str, ...] = ()) -> Any:
    """Prices a round trip of any size at ``share`` of it, a tenth of that in conversions."""

    def price(quantity: Decimal) -> RoundTrip:
        value = quantity * 45
        cost = value * D(share)
        return RoundTrip(
            value=value,
            commission=cost * D("0.9"),
            friction=D(0),
            tax=D(0),
            conversion=cost * D("0.1"),
            converts=converts,
            gaps=gaps,
            conversion_gap=None,
            unverified=(),
        )

    return price


def test_real_money_opens_an_idea_whose_round_trip_is_at_the_ceiling(gate: ThesisGate) -> None:
    judged = gate.evaluate(thesis(), facts(real_money=True, trip=trip("0.02")))
    assert (judged.passed, judged.quantity) == (True, D(2))


@pytest.mark.parametrize(
    ("changes", "code", "words"),
    [
        (
            {"trip": trip("0.0201")},
            "round_trip_cost",
            "buying and selling 90.00 of EMIM costs 2.01% of it, converting the money each way, "
            "above the ceiling of 2.00%",
        ),
        (
            {"trip": trip("0.03", converts=False)},
            "round_trip_cost",
            "costs 2.70% of it, above the ceiling of 2.00%",
        ),
        (
            {"trip": trip("0.001", gaps=("no commission schedule for it",))},
            "cost_unpriced",
            "has no price (no commission schedule for it), and real money is not spent",
        ),
        ({"trip": None}, "cost_unpriced", "has no price (nothing prices it)"),
        # The minimum trade is asked first and stays beside the ceiling, never behind it.
        ({"trip": trip("0.001"), "minimum": D(100)}, "too_small", "below the minimum trade"),
    ],
)
def test_real_money_withholds_what_is_dear_or_has_no_price_and_other_money_does_not(
    gate: ThesisGate, changes: dict[str, Any], code: str, words: str
) -> None:
    judged = gate.evaluate(thesis(), facts(real_money=True, **changes))
    assert [(f.code.value, f.permanent) for f in judged.findings] == [(code, False)]
    assert words in judged.findings[0].reason
    assert (judged.size_base, judged.quantity) == (None, None)  # nothing an order could be made of
    # An approved idea that has not filled is asked again: its size is fixed, its cost is not.
    assert codes(gate.evaluate(approved(), facts(real_money=True, **changes)).findings) == [code]
    simulated = gate.evaluate(thesis(), facts(**changes))
    assert codes(simulated.findings) == (["too_small"] if code == "too_small" else [])


def test_an_entry_limit_withholds_above_it(gate: ThesisGate) -> None:
    judged = gate.evaluate(thesis(entry_max=D(44)), facts())
    assert codes(judged.findings) == [Reason.ABOVE_ENTRY_MAX.value]
    assert gate.evaluate(thesis(entry_max=D(45)), facts()).passed


def test_a_full_book_withholds_the_next_idea(gate: ThesisGate) -> None:
    slots = tuple(Slot(n, D(125), None, None, "EUR") for n in range(1, 9))
    judged = gate.evaluate(thesis(), facts(slots=slots))
    assert codes(judged.findings) == [Reason.BOOK_FULL.value]
    assert not judged.findings[0].permanent


def test_the_caps_keep_the_book_from_being_one_bet(gate: ThesisGate) -> None:
    tech = instrument(sector="technology", country="US", currency="USD")
    held = (
        Slot(1, D(250), "technology", "US", "USD"),
        Slot(2, D(250), "energy", "US", "USD"),
        Slot(3, D(250), None, "US", "USD"),
    )
    judged = gate.evaluate(thesis(instrument=tech), facts(slots=held))
    # 375 of 1,000 in technology is under the 40 % cap; 875 in the US and in dollars is over 80 %.
    assert codes(judged.findings) == ["country_cap", "currency_cap"]
    more = (*held[:1], Slot(4, D(250), "technology", None, None))
    assert codes(gate.evaluate(thesis(instrument=tech), facts(slots=more)).findings) == [
        "sector_cap"
    ]
    # The base currency is no currency risk, and an unstated sector or country counts nowhere.
    plain = thesis()
    assert gate.evaluate(plain, facts(slots=held)).passed


def test_an_approved_thesis_keeps_its_slot_and_is_sized_again_before_it_is_bought(
    gate: ThesisGate,
) -> None:
    full = tuple(Slot(n, D(125), None, None, "EUR") for n in range(2, 10))
    held = approved()
    judged = gate.evaluate(held, facts(slots=full))
    assert judged.passed
    assert judged.size_base == D(125)
    # The book lost its capital since: the size it was approved at buys nothing.
    gone = gate.evaluate(held, facts(slots=full, capital=D(0)))
    assert (codes(gone.findings), gone.permanent, gone.size_base) == (["no_capital"], (), None)
    # The book shrank: the idea is bought at what the rule gives now; it never grows past the
    # size it was approved at.
    assert gate.evaluate(held, facts(slots=full, capital=D(800))).size_base == D(100)
    assert gate.evaluate(held, facts(slots=full, capital=D(4000))).size_base == D(125)
    # What moves with the market is asked again: thin liquidity now withholds, it does not refuse.
    thin = gate.evaluate(held, facts(daily_value=D(1000)))
    assert codes(thin.findings) == ["illiquid"]
    assert thin.permanent == ()
    assert gate.evaluate(held, facts(reference=D(40))).permanent


def test_the_gain_to_loss_ratio_is_measured_at_the_price() -> None:
    idea = thesis()
    assert gain_to_loss(idea, D(45)) == D(3)
    assert gain_to_loss(idea, D(40)) is None
    assert gain_to_loss(idea, D(60)) is None


def test_the_most_an_entry_pays_is_the_last_price_the_gate_passes_and_its_spread(
    gate: ThesisGate,
) -> None:
    idea = thesis(target=D(70))
    last = highest_entry(idea, D(2), D(0), D(1))
    assert last == D(50)  # 20 to gain, 10 to lose
    assert gate.evaluate(idea, facts(reference=last)).passed
    above = gate.evaluate(idea, facts(reference=last + D("0.01")))
    assert codes(above.findings) == ["gain_to_loss"]
    assert highest_entry(idea, D(2), D("0.005"), D(1)) == D("50.25")
    # The idea's own entry limit is never passed, by the spread either.
    assert highest_entry(thesis(target=D(70), entry_max=D(48)), D(2), D("0.005"), D(1)) == D(48)
    limited = thesis(target=D(70), entry_max=D(55))
    assert highest_entry(limited, D(2), D("0.005"), D(1)) == D("50.25")


# ── what its currency is expected to lose ──


def losing(share: str) -> dict[str, Kept]:
    return {"kept": Kept(D(share), "TRY is expected to lose 22.5% a year against EUR")}


def test_an_idea_is_judged_again_after_what_its_currency_may_lose(gate: ThesisGate) -> None:
    """At 45, a target of 60 pays three times the loss in lira; kept at 80 % it is worth 48."""
    idea = thesis()
    assert gain_to_loss(idea, D(45), D("0.8")) == D(3) / D(13)
    judged = gate.evaluate(idea, facts(**losing("0.8")))
    assert codes(judged.findings) == ["currency_loss"]
    assert judged.permanent == ()  # another day's price or outlook may pass it
    (found,) = judged.findings
    assert "its 3.00 becomes a gain of 0.23 times the loss in EUR, below 2" in found.reason
    assert "keeps 80.0% of its value (TRY is expected to lose 22.5% a year" in found.reason
    gone = gate.evaluate(idea, facts(**losing("0.7")))
    assert "no gain in EUR" in gone.findings[0].reason
    assert gate.evaluate(idea, facts(**losing("0.98"))).passed


def test_an_idea_that_fails_in_its_own_currency_says_that_alone(gate: ThesisGate) -> None:
    judged = gate.evaluate(thesis(), facts(reference=D(55), **losing("0.8")))
    assert codes(judged.findings) == ["gain_to_loss"]


def test_a_currency_nothing_forecasts_withholds_the_idea(gate: ThesisGate) -> None:
    kept = Kept(None, "nothing says what XXX may lose against EUR")
    judged = gate.evaluate(thesis(), facts(kept=kept))
    assert codes(judged.findings) == ["currency_unknown"]
    assert judged.permanent == ()
    assert judged.findings[0].reason == kept.words
    # A price that is missing too is said beside it.
    both = gate.evaluate(thesis(), facts(kept=kept, reference=None))
    assert set(codes(both.findings)) == {"currency_unknown", "no_quote"}


def test_only_the_gain_of_a_put_shrinks_with_its_currency() -> None:
    """Its premium is paid today; what it brings is paid in the currency of that day."""
    put = thesis(target=D(30), invalidation=D(50), view="bearish", expression="option")
    assert gain_to_loss(put, D(45)) == D(3)
    assert gain_to_loss(put, D(45), D("0.8")) == D("2.4")


def test_the_most_an_entry_pays_falls_with_what_the_currency_keeps(gate: ThesisGate) -> None:
    idea = thesis(target=D(70))
    last = highest_entry(idea, D(2), D(0), D("0.9"))
    assert last == D(45)
    assert gate.evaluate(idea, facts(reference=last, **losing("0.9"))).passed
    above = gate.evaluate(idea, facts(reference=last + D("0.01"), **losing("0.9")))
    assert codes(above.findings) == ["currency_loss"]


# ── the premium of a line in New York (D244) ──


def dear(share: str) -> dict[str, Kept]:
    return {"premium": Kept(D(share), "SKHY costs 38.4% more than 000660.KS at home")}


def test_an_idea_is_judged_again_without_the_premium_expected_to_go(gate: ThesisGate) -> None:
    judged = gate.evaluate(thesis(), facts(**dear("0.86")))
    assert codes(judged.findings) == ["premium_loss"]
    assert judged.permanent == ()  # a smaller premium or another price may pass it
    assert "the gain left is 0.62 times the loss, below 2: SKHY costs 38.4% more" in (
        judged.findings[0].reason
    )
    gone = gate.evaluate(thesis(), facts(**dear("0.7")))
    assert "at 45 no gain is left: SKHY costs" in gone.findings[0].reason
    assert gate.evaluate(thesis(), facts(**dear("0.98"))).passed


def test_the_currency_and_the_premium_are_counted_together(gate: ThesisGate) -> None:
    """Either alone leaves two times the loss; both do not."""
    assert gate.evaluate(thesis(), facts(**losing("0.97"))).passed
    assert gate.evaluate(thesis(), facts(**dear("0.97"))).passed
    both = gate.evaluate(thesis(), facts(**losing("0.97"), **dear("0.97")))
    assert codes(both.findings) == ["premium_loss"]


def test_a_premium_nothing_measures_withholds_the_idea(gate: ThesisGate) -> None:
    unread = Kept(None, "000660.KS has no 5 recent closes")
    judged = gate.evaluate(thesis(), facts(premium=unread))
    assert codes(judged.findings) == ["premium_unknown"]
    assert (judged.permanent, judged.findings[0].reason) == ((), unread.words)


def test_a_share_whose_lot_is_not_held_waits(gate: ThesisGate) -> None:
    judged = gate.evaluate(thesis(), facts(lot=None))
    assert codes(judged.findings) == ["lot_unknown"]
    assert judged.permanent == ()
    assert "EMIM's is not held" in judged.findings[0].reason


# ── the thesis's own exits ──


def test_a_thesis_leaves_by_its_target_its_invalidation_or_its_horizon() -> None:
    idea = approved(state=ThesisState.ACTIVE, opened_at=NOW)
    assert exit_due(idea, D(50), TODAY) is None
    assert exit_due(idea, D(60), TODAY) == "target"
    assert exit_due(idea, D(40), TODAY) == "invalidation"
    assert exit_due(idea, D(50), HORIZON) is None
    assert exit_due(idea, D(50), HORIZON + timedelta(days=1)) == "time_window"
    # No price: a level is never judged, the horizon still ends it.
    assert exit_due(idea, None, TODAY) is None
    assert exit_due(idea, None, HORIZON + timedelta(days=1)) == "time_window"


# ── grading ──


def par(_: date) -> Decimal | None:
    """The base currency: one unit of it is worth one."""
    return D(1)


def test_a_closed_thesis_is_graded_against_what_it_wrote() -> None:
    idea = approved(state=ThesisState.ACTIVE, opened_at=NOW)
    later = NOW + timedelta(days=30)
    fills = [fill("BUY", "2", "44"), fill("BUY", "2", "46", n=2), fill("SELL", "4", "39.6", later)]
    # Graded three days after its last sale: the days held end at the sale.
    seen = later + timedelta(days=3)
    graded = grade(idea, fills, exit_reason="invalidation", at=seen, rate=par)
    assert (graded.quantity, graded.entry_price, graded.exit_price) == (D(4), D(45), D("39.6"))
    assert not graded.reached
    assert graded.payoff == D("39.6") / D(45) - 1
    assert graded.stated_payoff == D(60) / D(45) - 1
    assert (graded.days_held, graded.horizon_days) == (30, (HORIZON - NOW.date()).days)
    won = grade(
        idea, [fills[0], fill("SELL", "2", "59", later)], exit_reason="target", at=later, rate=par
    )
    assert won.reached  # its target exit, filled a touch below the level
    high = grade(
        idea, [fills[0], fill("SELL", "2", "61", later)], exit_reason="stop", at=later, rate=par
    )
    assert high.reached


def test_a_thesis_without_a_closed_position_is_not_graded() -> None:
    idea = approved(state=ThesisState.ACTIVE, opened_at=NOW)
    with pytest.raises(ValueError, match="no closed position"):
        grade(idea, [fill("BUY", "2", "44")], exit_reason="target", at=NOW, rate=par)
    with pytest.raises(ValueError, match="no closed position"):
        grade(
            approved(),
            [fill("BUY", "2", "44"), fill("SELL", "2", "50")],
            exit_reason="x",
            at=NOW,
            rate=par,
        )


def test_the_record_is_kept_per_source_and_conviction() -> None:
    assert record([]) == []
    idea = approved(state=ThesisState.ACTIVE, opened_at=NOW, conviction=Conviction.HIGH)
    other = approved(thesis_id=2, state=ThesisState.ACTIVE, opened_at=NOW)
    won = grade(
        idea,
        [fill("BUY", "2", "50"), fill("SELL", "2", "60")],
        exit_reason="target",
        at=NOW,
        rate=par,
    )
    lost = grade(
        other,
        [fill("BUY", "2", "50"), fill("SELL", "2", "40")],
        exit_reason="invalidation",
        at=NOW,
        rate=par,
    )
    groups = {group.group: group for group in record([won, lost])}
    assert list(groups) == ["book", "source owner", "conviction high", "conviction normal"]
    assert (groups["book"].closed, groups["book"].reached) == (2, 1)
    assert groups["book"].mean_payoff == D(0)
    assert groups["book"].mean_stated_payoff == D("0.2")
    assert groups["conviction high"].mean_payoff == D("0.2")
    assert groups["conviction normal"].reached == 0


def test_what_a_closed_thesis_made_is_told_in_the_base_currency() -> None:
    """Up 20 % in a currency that lost a quarter meanwhile is a loss of 10 %."""
    idea = approved(state=ThesisState.ACTIVE, opened_at=NOW)
    later = NOW + timedelta(days=30)
    rates = {NOW.date(): D("0.04"), later.date(): D("0.03")}
    fills = [fill("BUY", "2", "50"), fill("SELL", "2", "60", later)]
    graded = grade(idea, fills, exit_reason="target", at=later, rate=rates.get)
    assert (graded.reached, graded.payoff, graded.payoff_base) == (True, D("0.2"), D("-0.1"))
    assert payoff_words(graded, "EUR") == "20.00%, -10.00% in EUR,"
    (book, *_) = record([graded])
    assert (book.mean_payoff, book.mean_stated_payoff, book.basis) == (D("-0.1"), D("0.2"), "")
    # Two purchases on days of different rates weigh by what each cost in the base.
    second = NOW + timedelta(days=10)
    rates[second.date()] = D("0.02")
    bought = [*fills[:1], fill("BUY", "2", "50", second, n=2), fill("SELL", "4", "60", later, n=3)]
    both = grade(idea, bought, exit_reason="target", at=later, rate=rates.get)
    assert both.payoff_base == D("0.2")  # 1.80 a share for 1.50 on average


def test_a_grade_without_a_rate_stays_in_its_own_currency_and_says_so() -> None:
    idea = approved(state=ThesisState.ACTIVE, opened_at=NOW)
    fills = [fill("BUY", "2", "50"), fill("SELL", "2", "60", NOW + timedelta(days=30))]
    graded = grade(idea, fills, exit_reason="target", at=NOW, rate={NOW.date(): D("0.04")}.get)
    assert graded.payoff_base is None
    assert payoff_words(graded, "EUR") == "20.00% in its own currency (no rate to convert it)"
    known = grade(idea, fills, exit_reason="target", at=NOW, rate=par)
    (book, *_) = record([graded, known])
    assert book.mean_payoff == D("0.2")
    assert book.basis == " (1 of them in their own currency: no rate to convert them)"
    assert payoff_words(known, "EUR") == "20.00%"


def test_a_date_in_the_horizon_past_gives_no_negative_days() -> None:
    idea = approved(state=ThesisState.ACTIVE, opened_at=NOW)
    late = NOW.replace(year=2027, month=6)
    graded = grade(
        idea,
        [fill("BUY", "1", "50"), fill("SELL", "1", "55", late)],
        exit_reason="time_window",
        at=late,
        rate=par,
    )
    assert graded.days_held > graded.horizon_days
    assert date(2027, 6, 26) == late.date()
