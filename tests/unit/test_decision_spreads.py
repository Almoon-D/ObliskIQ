"""When the spread of a quote is one to price a trade with (DECISIONS D224): every way it cannot be
trusted leaves no width, so the cost model goes back to its assumption, and says why.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from obliskiq.calendars.service import Calendars
from obliskiq.config import ObliskConfig
from obliskiq.decision.spreads import SpreadReader
from obliskiq.domain.enums import AssetClass, MarketDataStatus
from obliskiq.domain.instrument import TradedInstrument
from obliskiq.domain.orders import QuoteEvidence
from obliskiq.engines.thesis.friction import Spread
from obliskiq.execution.account import QuoteRead

D = Decimal
#: Monday 26 October 2026: New York trades from 13:30 to 20:00 UTC, Xetra from 08:00 to 16:30.
NEW_YORK = datetime(2026, 10, 26, 15, 0, tzinfo=UTC)
XETRA = datetime(2026, 10, 26, 10, 0, tzinfo=UTC)
DELAYED: dict[str, Any] = {"status": MarketDataStatus.DELAYED, "delay_seconds": 1200}


def share(**changes: Any) -> TradedInstrument:
    fields: dict[str, Any] = {
        "conid": 7089,
        "symbol": "FCX",
        "listing_exchange": "NYSE",
        "currency": "USD",
        "asset_class": AssetClass.STOCK,
        "description": "FREEPORT-MCMORAN INC",
        "multiplier": D(1),
        "underlying_conid": None,
        "expiry": None,
    }
    return TradedInstrument(**{**fields, **changes})


def fund(**changes: Any) -> TradedInstrument:
    listed = {"symbol": "SPPW", "listing_exchange": "IBIS2", "currency": "EUR"}
    return share(**{**listed, "asset_class": AssetClass.ETF, **changes})


def quoted(at: datetime = NEW_YORK, *, halted: bool = False, **changes: Any) -> QuoteRead:
    fields: dict[str, Any] = {
        "conid": 7089,
        "status": MarketDataStatus.REALTIME,
        "delay_seconds": 0,
        "observed_at": at,
        "bid": D("19.98"),
        "ask": D("20.02"),
        "last": D(20),
    }
    return QuoteRead(QuoteEvidence(**{**fields, **changes}), sigma=0.3, halted=halted)


@pytest.fixture
def spreads(shipped_settings: ObliskConfig, calendars: Calendars) -> SpreadReader:
    return SpreadReader(shipped_settings, calendars)


def test_a_real_time_quote_of_the_session_gives_its_spread_over_the_mid(
    spreads: SpreadReader,
) -> None:
    found = spreads.read(share(), quoted(), now=NEW_YORK + timedelta(seconds=60))
    assert found == Spread(D("0.002"), "real-time quote")
    assert found.half == D("0.001")
    assert found.words == "its spread is 0.20%: real-time quote"
    assert spreads.read(fund(), quoted(XETRA), now=XETRA).width == D("0.002")


def test_a_delayed_quote_the_live_policy_admits_gives_it_too_and_says_how_late(
    spreads: SpreadReader,
) -> None:
    found = spreads.read(share(), quoted(**DELAYED), now=NEW_YORK)
    assert found == Spread(D("0.002"), "delayed quote (1200 s)")


@pytest.mark.parametrize(
    ("quote", "why"),
    [
        (None, "it has no quote"),
        (quoted(NEW_YORK - timedelta(seconds=61)), "the instrument's quote is stale (61 s old"),
        (quoted(NEW_YORK + timedelta(seconds=5)), "stamped in the future"),
        (quoted(status=MarketDataStatus.FROZEN), "the quote is frozen"),
        (quoted(status=MarketDataStatus.NONE), "the quote is none"),
        (quoted(status=None, delay_seconds=None), "the quote is unknown"),
        (quoted(status=MarketDataStatus.DELAYED, delay_seconds=None), "does not say how late"),
        (quoted(status=MarketDataStatus.DELAYED, delay_seconds=1201), "beyond 1200 s"),
        (quoted(halted=True), "it is halted"),
        (quoted(bid=None), "does not show both a bid and an ask"),
        (quoted(ask=None), "does not show both a bid and an ask"),
        (quoted(bid=None, ask=None), "does not show both a bid and an ask"),
        (quoted(bid=D("20.03")), "crossed or locked (bid 20.03, ask 20.02)"),
        (quoted(bid=D("20.02")), "crossed or locked (bid 20.02, ask 20.02)"),
    ],
)
def test_a_quote_that_cannot_be_trusted_leaves_the_assumption_and_says_why(
    spreads: SpreadReader, quote: QuoteRead | None, why: str
) -> None:
    found = spreads.read(share(), quote, now=NEW_YORK)
    assert (found.width, found.half) == (None, None)
    assert why in found.basis
    assert found.words == f"its spread is assumed: {found.basis}"


@pytest.mark.parametrize(
    "at",
    [
        datetime(2026, 10, 26, 12, 0, tzinfo=UTC),  # before the open
        datetime(2026, 10, 26, 21, 0, tzinfo=UTC),  # after the close
        datetime(2026, 10, 25, 15, 0, tzinfo=UTC),  # a Sunday
        datetime(2026, 11, 26, 15, 0, tzinfo=UTC),  # Thanksgiving
        datetime(2026, 11, 27, 18, 30, tzinfo=UTC),  # after an early close
    ],
)
def test_a_real_time_quote_out_of_hours_is_not_the_sessions(
    spreads: SpreadReader, at: datetime
) -> None:
    found = spreads.read(share(), quoted(at), now=at)
    assert found.width is None
    assert "was not tradable" in found.basis


def test_a_quote_read_in_the_session_and_used_after_it_is_judged_where_it_was_read(
    spreads: SpreadReader, calendars: Calendars
) -> None:
    window = calendars.tradability("XNYS", NEW_YORK).window
    assert window is not None
    after = window.end + timedelta(seconds=30)
    assert spreads.read(share(), quoted(after), now=after).width is None
    before = window.end - timedelta(seconds=30)
    assert spreads.read(share(), quoted(before), now=after).width == D("0.002")


def test_a_delayed_quote_is_not_trusted_until_all_it_may_describe_is_in_the_session(
    spreads: SpreadReader, calendars: Calendars
) -> None:
    window = calendars.tradability("XNYS", NEW_YORK).window
    assert window is not None
    early = window.start + timedelta(seconds=1199)
    found = spreads.read(share(), quoted(early, **DELAYED), now=early)
    assert found.width is None
    assert "may be from before XNYS was tradable (1200 s late)" in found.basis
    assert spreads.read(share(), quoted(early), now=early).width == D("0.002")  # real time is
    later = window.start + timedelta(seconds=1200)
    assert spreads.read(share(), quoted(later, **DELAYED), now=later).width == D("0.002")


def test_a_delayed_quote_across_the_lunch_break_is_not_trusted(spreads: SpreadReader) -> None:
    """Tokyo stops from 11:30 to 12:30: at 12:40 a quote 20 minutes late is of the break."""
    listed = share(listing_exchange="TSEJ", currency="JPY")
    at = datetime(2026, 10, 26, 3, 40, tzinfo=UTC)
    assert "may be from before" in spreads.read(listed, quoted(at, **DELAYED), now=at).basis
    assert spreads.read(listed, quoted(at), now=at).width == D("0.002")


def test_a_venue_no_calendar_names_is_not_judged(spreads: SpreadReader) -> None:
    found = spreads.read(share(listing_exchange="NOWHERE"), quoted(), now=NEW_YORK)
    assert found.width is None
    assert "its venue cannot be judged" in found.basis


@pytest.mark.parametrize(
    "kind", [AssetClass.OPTION, AssetClass.BOND, AssetClass.FUND, AssetClass.FX]
)
def test_only_what_trades_like_a_share_has_a_spread_to_read(
    spreads: SpreadReader, kind: AssetClass
) -> None:
    instrument = share().model_copy(update={"asset_class": kind})
    found = spreads.read(instrument, quoted(), now=NEW_YORK)
    assert found == Spread(None, f"no spread is priced for a {kind.value}")


def test_paper_s_own_quote_policy_is_never_the_one_asked(
    shipped_settings: ObliskConfig, calendars: Calendars
) -> None:
    """The question is what real money would pay: a rule paper relaxes does not answer it."""
    execution = shipped_settings.execution
    late = [
        rule.model_copy(update={"max_delay_seconds": 1})
        if rule.policy == "realtime_preferred"
        else rule
        for rule in execution.quote_policy
    ]
    lax = [rule for rule in execution.quote_policy if rule.policy == "realtime_preferred"]
    strict = shipped_settings.model_copy(
        update={
            "execution": execution.model_copy(
                update={"quote_policy": late, "paper_quote_policy": lax}
            )
        }
    )
    found = SpreadReader(strict, calendars).read(share(), quoted(**DELAYED), now=NEW_YORK)
    assert found.width is None
    assert "beyond 1 s" in found.basis
