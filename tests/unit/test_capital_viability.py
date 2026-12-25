"""What an account of a size can buy with real money and what it costs (DECISIONS D212, D216):
the figures measured for the replan, through the real allocation, gate and cost book; the entry
criterion of live-small; and the ceilings on the thesis book's live share.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import io
import logging
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from core_rig import eurusd

from obliskiq.capital.allocation import (
    THESIS_BOOK,
    LiveShares,
    first_live_shares,
    live_allocation,
    live_shares,
)
from obliskiq.capital.viability import (
    LARGEST_TRIED,
    FirstIdea,
    IdeaSize,
    Viability,
    analyst_settings,
    example_listing,
    first_idea,
    named_capital,
)
from obliskiq.cli.app import EXIT_OK, run
from obliskiq.config import ObliskConfig, load_config
from obliskiq.config.schema_runtime import H13_SHARE_CEILING, CapitalConfig
from obliskiq.config.schema_thesis import ThesisBookConfig
from obliskiq.domain.enums import AssetClass
from obliskiq.domain.orders import ExecutionMode
from obliskiq.domain.thesis import Conviction
from obliskiq.engines.thesis.friction import UNQUOTED, Listing, RoundTripPricer, Spread
from obliskiq.engines.thesis.gate import Reason
from obliskiq.scoreboard.rules import H13_PATH, load_locked_book
from obliskiq.store import breakers as breaker_repo
from obliskiq.store import open_store, repos
from obliskiq.store.breakers import ManagedReading

D = Decimal
REPO = Path(__file__).resolve().parents[2]
TODAY = date(2026, 12, 24)
#: One dollar in euros at 1.10 dollars a euro, the rate the figures were measured at.
RATES = {"USD": 1 / D("1.10")}
LARGE = D("100000000000")


def us_share(price: str = "5.5", **changes: Any) -> Listing:
    """A large US share; at USD 5.50 one costs EUR 5, so sizes come out near whole."""
    fields: dict[str, Any] = {
        "venue": "XNYS",
        "asset_class": AssetClass.STOCK,
        "currency": "USD",
        "price": D(price),
        "country": "US",
        "market_cap_usd": LARGE,
    }
    return Listing(**{**fields, **changes})


def viability(settings: ObliskConfig, rates: dict[str, Decimal] | None = None) -> Viability:
    return Viability(settings, rate_to_base=(RATES if rates is None else rates).get, on=TODAY)


def normal(
    settings: ObliskConfig,
    capital: int,
    listing: Listing,
    mode: ExecutionMode = ExecutionMode.LIVE,
) -> IdeaSize:
    shares = first_live_shares(settings, {})
    found = viability(settings).ideas(D(capital), mode, shares, listing, name="X")
    assert [idea.conviction for idea in found] == list(Conviction)
    return found[0]


# ── the figures of D212 ──


def test_a_normal_idea_is_a_sixteenth_of_the_account_and_too_small_at_five_hundred(
    shipped_settings: ObliskConfig,
) -> None:
    idea = normal(shipped_settings, 500, us_share())
    assert idea.size == D("31.25")
    assert idea.refusal is not None
    assert idea.refusal.code is Reason.TOO_SMALL
    assert idea.refusal_held == idea.refusal  # holding dollars does not help: it is the size


@pytest.mark.parametrize(
    ("price", "opens"), [("50", True), ("25", True), ("10", True), ("40", False), ("51", False)]
)
def test_at_eight_hundred_the_minimum_trade_passes_only_a_price_that_divides_fifty(
    shipped_settings: ObliskConfig, price: str, opens: bool
) -> None:
    euro = us_share(price, venue="XETR", currency="EUR", country="DE")
    idea = normal(shipped_settings, 800, euro)
    assert idea.size == D(50)
    assert idea.refusal is not None  # its cost refuses it in every case; its size only in some
    assert (idea.refusal.code is not Reason.TOO_SMALL) is opens


@pytest.mark.parametrize(
    ("position", "each_way", "held"),
    [(50, "0.097", None), (100, "0.059", None), (345, "0.020", None), (115, None, "0.020")],
)
def test_a_round_trip_in_a_large_us_share_costs_what_was_measured(
    shipped_settings: ObliskConfig, position: int, each_way: str | None, held: str | None
) -> None:
    trip = RoundTripPricer(shipped_settings).price(
        us_share(), D(position) / 5, on=TODAY, rate_to_base=RATES.get
    )
    assert trip.value == pytest.approx(D(position))
    for expected, converts in ((each_way, True), (held, False)):
        share = trip.share_when(converts=converts)
        assert share is not None
        if expected is not None:
            assert share.quantize(D("0.001")) == D(expected)


def test_the_smallest_account_for_a_normal_idea(shipped_settings: ObliskConfig) -> None:
    shares = first_live_shares(shipped_settings, {})
    reader = viability(shipped_settings)
    # Positions of 345 converting each way and of 115 with the dollars held, in shares of EUR 5.
    each_way = reader.smallest_capital(shares, us_share())
    held = reader.smallest_capital(shares, us_share(), held=True)
    assert (each_way, held) == (5520, 1840)
    below = normal(shipped_settings, each_way - 1, us_share())
    assert below.refusal is not None
    assert below.refusal.code is Reason.ROUND_TRIP_COST
    assert "converting the money each way, above the ceiling of 2.00%" in below.refusal.reason
    assert normal(shipped_settings, each_way, us_share()).refusal is None


def quoted(width: str) -> Spread:
    return Spread(D(width), "real-time quote")


def test_a_small_company_opens_on_the_spread_of_its_quote_and_never_on_the_assumed_one(
    shipped_settings: ObliskConfig,
) -> None:
    """D224: 0.2 % wide, it costs what a large company does; the wider, the larger the account."""
    shares = first_live_shares(shipped_settings, {})
    reader = viability(shipped_settings)
    small = us_share(market_cap_usd=D("2000000000"))

    def smallest(width: str) -> int | None:
        return reader.smallest_capital(shares, replace(small, spread=quoted(width)))

    assert reader.smallest_capital(shares, small) is None
    assert smallest("0.002") == reader.smallest_capital(shares, us_share()) == 5520
    narrow, wide = smallest("0.0005"), smallest("0.004")
    assert narrow is not None
    assert wide is not None
    assert narrow < 5520 < wide
    assert smallest("0.01") is None  # the spread and as much again, each way, are the ceiling


def test_a_large_company_with_a_wide_quote_is_refused(shipped_settings: ObliskConfig) -> None:
    """The quote's spread is taken when it is worse than the assumption as well."""
    assert normal(shipped_settings, 50000, us_share()).refusal is None
    wide = normal(shipped_settings, 50000, us_share(spread=quoted("0.02")))
    assert wide.refusal is not None
    assert wide.refusal.code is Reason.ROUND_TRIP_COST
    assert wide.refusal.reason.endswith("(its spread is 2.00%: real-time quote)")


@pytest.mark.parametrize("size", ["500000000", None])
def test_without_a_quote_to_trust_a_fund_is_priced_as_before(
    shipped_settings: ObliskConfig, size: str | None
) -> None:
    fund = us_share(
        "50",
        venue="XETR",
        currency="EUR",
        country="IE",
        asset_class=AssetClass.ETF,
        market_cap_usd=None if size is None else D(size),
    )
    pricer = RoundTripPricer(shipped_settings)
    unread = replace(fund, spread=Spread(None, "the quote is frozen"))
    bare, blind = (
        pricer.price(one, D(100), on=TODAY, rate_to_base=RATES.get) for one in (fund, unread)
    )
    assert bare.friction == blind.friction == D(100)  # 1 % a leg of 5,000
    assert (bare.spread, blind.spread) == (UNQUOTED, unread.spread)
    read = pricer.price(
        replace(fund, spread=quoted("0.001")), D(100), on=TODAY, rate_to_base=RATES.get
    )
    assert read.friction == D(15)  # 0.05 % to cross and 0.1 % of slippage a leg


def test_no_account_opens_an_idea_whose_spread_alone_is_above_the_ceiling(
    shipped_settings: ObliskConfig,
) -> None:
    small = us_share(market_cap_usd=D("2000000000"))
    shares = first_live_shares(shipped_settings, {})
    assert viability(shipped_settings).smallest_capital(shares, small) is None
    assert normal(shipped_settings, LARGEST_TRIED, small).refusal is not None


# ── what a round trip is made of ──


def test_the_paper_book_sizes_on_its_own_share_and_never_asks_the_ceiling(
    shipped_settings: ObliskConfig,
) -> None:
    paper = normal(shipped_settings, 1000, us_share(), ExecutionMode.PAPER)
    assert paper.size == D("118.75")  # the owner's whole share less the cash floor, over eight
    assert paper.refusal is None
    assert paper.trip is not None
    assert paper.trip.share is not None
    assert paper.trip.share > shipped_settings.thesis.max_round_trip_cost


def test_a_spanish_purchase_pays_its_tax_once_and_madrid_s_commission_twice(
    shipped_settings: ObliskConfig,
) -> None:
    madrid = us_share("10", venue="XMAD", currency="EUR", country="ES")
    trip = RoundTripPricer(shipped_settings).price(madrid, D(100), on=TODAY, rate_to_base={}.get)
    assert (trip.value, trip.commission, trip.tax, trip.conversion) == (D(1000), D(6), D(2), D(0))
    assert not trip.converts
    assert trip.share == D("0.012")  # 6 of commission, 4 of spread and slippage, 2 of tax


def test_a_share_of_unknown_size_is_liquid_only_on_what_it_trades_a_day(
    shipped_settings: ObliskConfig,
) -> None:
    pricer = RoundTripPricer(shipped_settings)

    def friction(daily: Decimal | None) -> Decimal:
        trip = pricer.price(
            us_share("100", market_cap_usd=None, daily_value=daily),
            D(11),
            on=TODAY,
            rate_to_base=RATES.get,
        )
        assert trip.friction is not None
        return trip.friction

    # EUR 1,000: 0.2 % a leg as a large company's (and a little impact), 1 % a leg otherwise.
    assert friction(D("100000000")) == pytest.approx(D("4.6"), abs=D("0.1"))
    assert friction(D("99999999")) == pytest.approx(D("20.6"), abs=D("0.1"))
    assert friction(None) == pytest.approx(D(20))


@pytest.mark.parametrize(
    ("changes", "rates", "why"),
    [
        ({"country": None}, RATES, "issuer country not given"),
        ({"venue": "XWBO"}, RATES, "no commission schedule"),
        ({}, {}, "no rate converts USD into EUR"),
        ({"venue": "XSWX", "currency": "CHF"}, {"CHF": D("1.05")}, "no rate values USD in EUR"),
        ({"asset_class": AssetClass.BOND}, RATES, "unpriced: no_friction_model"),
    ],
)
def test_a_part_without_a_price_leaves_the_round_trip_without_one(
    shipped_settings: ObliskConfig,
    changes: dict[str, Any],
    rates: dict[str, Decimal],
    why: str,
) -> None:
    trip = RoundTripPricer(shipped_settings).price(
        us_share(**changes), D(100), on=TODAY, rate_to_base=rates.get
    )
    assert trip.share is None
    assert why in trip.missing


def test_a_conversion_without_a_price_matters_only_when_one_is_paid(
    shipped_settings: ObliskConfig,
) -> None:
    trip = RoundTripPricer(shipped_settings).price(
        us_share(venue="XSWX", currency="CHF"),
        D(100),
        on=TODAY,
        rate_to_base={"CHF": D("1.05")}.get,
        converts=False,
    )
    assert trip.share is not None
    assert trip.missing == ""


# ── the shares and their ceilings ──


def test_the_live_share_is_the_recorded_one_else_the_one_it_starts_at_under_every_ceiling(
    shipped_settings: ObliskConfig,
) -> None:
    def share(recorded: dict[str, Decimal]) -> Decimal:
        shares = first_live_shares(shipped_settings, recorded)
        return live_allocation(shipped_settings, D(1), shares).thesis_book

    assert share({}) == D("0.50")  # the owner's 1, held by the ceiling
    assert share({THESIS_BOOK: D("0.60")}) == D("0.50")
    assert share({THESIS_BOOK: D("0.10")}) == D("0.10")
    assert share({THESIS_BOOK: D(0)}) == D(0)  # sent back to shadow: nothing, not a first share
    # What live does reads the recorded shares alone: none recorded is none given.
    assert live_allocation(shipped_settings, D(1), live_shares({})).thesis_book == D(0)


def test_an_allocation_above_h13_s_ceiling_is_refused(shipped_settings: ObliskConfig) -> None:
    locked = load_locked_book(REPO / H13_PATH).spec.step.share_ceiling
    assert locked == H13_SHARE_CEILING  # the constant is the lock's
    data = shipped_settings.capital.model_dump()
    allowed = CapitalConfig.model_validate(data | {"satellite_ceiling": str(locked)})
    with pytest.raises(ValueError, match="the most H13's pre-registration lets"):
        CapitalConfig.model_validate(data | {"satellite_ceiling": "0.51"})
    settings = shipped_settings.model_copy(update={"capital": allowed})
    greedy = LiveShares(D("0.90"), D(0), D("0.90"))
    assert live_allocation(settings, D(1000), greedy).thesis_book == D(500)


def test_a_book_with_no_live_share_opens_nothing(shipped_settings: ObliskConfig) -> None:
    (idea, *_) = viability(shipped_settings).ideas(
        D(100000), ExecutionMode.LIVE, LiveShares.none(), us_share(), name="X"
    )
    assert idea.refusal is not None
    assert (idea.refusal.code, idea.quantity, idea.trip) == (Reason.NO_CAPITAL, D(0), None)


# ── the entry into live-small ──


def named(settings: ObliskConfig, capital: str | None, mode: str = "cap") -> ObliskConfig:
    changed = settings.capital.model_copy(
        update={"mode": mode, "cap_base": None if capital is None else D(capital)}
    )
    return settings.model_copy(update={"capital": changed})


def opening(settings: ObliskConfig, rates: dict[str, Decimal] | None = None) -> FirstIdea:
    return first_idea(
        settings,
        first_live_shares(settings, {}),
        viability(settings, rates),
        named=named_capital(settings),
    )


def test_the_capital_named_for_live_must_open_one_normal_idea(
    shipped_settings: ObliskConfig,
) -> None:
    small = opening(shipped_settings)
    assert small.opens is False
    assert "1000 EUR makes a normal idea 62.50, which opens in none" in small.detail
    assert "the smallest account that does holds 5528 EUR (2037 with its currency" in small.detail
    enough = opening(named(shipped_settings, "6000"))
    assert enough.opens is True
    assert "6000 EUR opens a normal idea of 375.00 in a large US share" in enough.detail


def test_the_analyst_s_ideas_ask_for_a_cheaper_normal_idea(shipped_settings: ObliskConfig) -> None:
    strict = analyst_settings(shipped_settings)
    assert strict.thesis.max_round_trip_cost == D("0.01")
    # Enough for an idea of the owner's, whose limit is that of each single trade.
    assert opening(named(shipped_settings, "6000")).opens is True
    refused = opening(named(strict, "6000"))
    assert refused.opens is False
    assert "the smallest account that does holds 14546 EUR (4946 with its currency" in (
        refused.detail
    )
    assert opening(named(strict, "15000")).opens is True
    data = shipped_settings.thesis.model_dump(mode="json")
    with pytest.raises(ValueError, match="analyst_max_round_trip_cost is above"):
        ThesisBookConfig.model_validate(data | {"analyst_max_round_trip_cost": "0.021"})


def test_an_opening_nobody_can_price_is_unmeasured(shipped_settings: ObliskConfig) -> None:
    whole = opening(named(shipped_settings, None, mode="whole_account"))
    assert (whole.opens, "no capital is named" in whole.detail) == (None, True)
    dollars = shipped_settings.capital.viability.model_copy(
        update={
            "examples": [
                e for e in shipped_settings.capital.viability.examples if e.currency == "USD"
            ]
        }
    )
    capital = shipped_settings.capital.model_copy(update={"viability": dollars})
    blind = opening(shipped_settings.model_copy(update={"capital": capital}), {})
    assert (blind.opens, "USD has no rate to the base" in blind.detail) == (None, True)


def test_an_opening_no_account_reaches_says_so(shipped_settings: ObliskConfig) -> None:
    thesis = shipped_settings.thesis.model_copy(update={"max_round_trip_cost": D("0.001")})
    found = opening(shipped_settings.model_copy(update={"thesis": thesis}))
    assert found.opens is False
    assert "no size of account does" in found.detail


# ── the examples ──


def test_the_ladder_rises_and_the_examples_are_told_apart(
    shipped_settings: ObliskConfig,
) -> None:
    data = shipped_settings.capital.model_dump()
    shown = data["viability"]
    with pytest.raises(ValueError, match="ladder rises"):
        CapitalConfig.model_validate(data | {"viability": shown | {"ladder": ["2000", "1000"]}})
    with pytest.raises(ValueError, match="names a listing twice"):
        CapitalConfig.model_validate(
            data | {"viability": shown | {"examples": [shown["examples"][0]] * 2}}
        )


def test_every_example_has_a_price_in_the_cost_model(shipped_settings: ObliskConfig) -> None:
    pricer = RoundTripPricer(shipped_settings)
    for example in shipped_settings.capital.viability.examples:
        trip = pricer.price(example_listing(example), D(100), on=TODAY, rate_to_base=RATES.get)
        assert trip.share is not None, (example.name, trip.missing)


# ── the command ──


@pytest.fixture(autouse=True)
def _restore_root_logging() -> Iterator[None]:
    yield
    logging.getLogger().handlers.clear()


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config_dir: Path) -> Path:
    path = tmp_path / "data"
    path.mkdir()
    monkeypatch.setenv("OBLISK_DATA_DIR", str(path))
    monkeypatch.setenv("OBLISK_CONFIG_DIR", str(config_dir))
    return path


def command(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    status = run(["capital", "viability", *argv], env_file=None, stdout=out, stderr=out)
    return status, out.getvalue()


def seed_rate(data_dir: Path, config_dir: Path, rate: float = 1.10) -> None:
    day = datetime.now(UTC).date() - timedelta(days=1)
    with open_store(load_config(config_dir).settings, data_dir) as store:
        repos.upsert_macro(store, [eurusd(day, rate)])


def test_the_command_shows_the_managed_book_the_ladder_and_the_smallest_account(
    data_dir: Path, config_dir: Path
) -> None:
    seed_rate(data_dir, config_dir)
    status, said = command()
    assert status == EXIT_OK, said
    assert "With real money, ideas get 50% of the account (their share before any record)" in said
    assert "at most 2.0% of the position. The analyst's ideas also wait until a normal one" in said
    assert "1000.00 EUR, your managed book at its starting size:" in said
    assert "a max idea, 125.00:" in said
    lines = [" ".join(line.split()) for line in said.splitlines()]
    assert "20000 EUR:" in lines
    assert (
        "a large US share at USD 20 5528 EUR, or 2037 EUR with its currency already held" in lines
    )
    assert (
        "The smallest account whose normal idea costs at most 1.0% (the analyst's ideas need it in "
        "one of these):" in lines
    )
    assert (
        "a large US share at USD 20 14546 EUR, or 4946 EUR with its currency already held" in lines
    )
    assert "a small US company at USD 20 none, at any size" in lines
    assert (
        "a small US company at USD 20, quoted 0.4 % wide 7273 EUR, or 2619 EUR with its currency "
        "already held" in lines
    )
    assert "a large Spanish share at EUR 10 6880 EUR" in lines


def test_the_command_reads_the_last_close_and_takes_a_size_of_the_owner_s(
    data_dir: Path, config_dir: Path
) -> None:
    seed_rate(data_dir, config_dir)
    today = datetime.now(UTC).date()
    with open_store(load_config(config_dir).settings, data_dir) as store:
        reading = ManagedReading("shadow", today, D(7000), None, None, True, datetime.now(UTC))
        breaker_repo.record_reading(store, reading)
    assert f"7000.00 EUR, your managed book on {today.isoformat()}:" in command()[1]
    status, said = command("--capital", "7_000.50")
    assert status == EXIT_OK
    assert "7000.50 EUR, the account you named:" in said
    assert "only with its currency already held" in said


def test_the_command_says_a_rate_is_missing_and_still_prices_the_euros(data_dir: Path) -> None:
    said = command()[1]
    assert "no: no exchange rate is stored for its currency" in said
    assert "not known: no exchange rate is stored" in said
    assert "16000 EUR" in said


@pytest.mark.parametrize("amount", ["0", "-5", "lots", "NaN"])
def test_the_command_refuses_what_is_not_an_amount(
    data_dir: Path, capsys: pytest.CaptureFixture[str], amount: str
) -> None:
    with pytest.raises(SystemExit):
        command(f"--capital={amount}")
    assert "is not an amount of money above zero" in capsys.readouterr().err
