"""The spread a quote shows, when it is one to price a trade with (MASTER_PLAN §5.5; DECISIONS
D224).

The quote read for an idea's price also shows what crossing its market costs. That spread takes the
place of the friction tier's assumption only when every one of these holds:

* the instrument trades like a share, which is what the cost model prices a spread for;
* the live quote policy would let an order rest on the quote (``execution/quotes.py``): fresh, and
  real-time or delayed by no more than the policy admits. The question is what real money would pay,
  so the policy that paper relaxes is never the one asked;
* the instrument is not halted;
* the venue was in one tradable window from the moment a delayed quote may describe to the moment it
  was read, so a spread of the pre-market, of a close or of a halt is never taken for the session's;
* it shows a bid and an ask above it. A crossed or locked book measures nothing.

A thin listing whose quote changes less often than the policy's age allows reads as stale and keeps
the assumption; the policy would not let its order rest either (docs/knowledge/costs.md, "Spreads
read in a session").

Anything else is a :class:`~obliskiq.engines.thesis.friction.Spread` without a width, which says
why: the cost model then goes back to the tiers it uses for a share nobody quoted.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from datetime import datetime, timedelta

from ..calendars.service import Calendars
from ..config.schema import ObliskConfig
from ..domain.instrument import TradedInstrument
from ..domain.orders import QuoteEvidence
from ..engines.thesis.friction import Spread
from ..errors import CalendarError
from ..execution.account import QuoteRead
from ..execution.quotes import QuotePolicy
from ..quant.costs import EQUITY_LIKE


class SpreadReader:
    """Reads the spread of an instrument from its quote, or why the quote cannot be trusted."""

    def __init__(self, settings: ObliskConfig, calendars: Calendars) -> None:
        self._policy = QuotePolicy(settings)
        self._calendars = calendars

    def read(
        self, instrument: TradedInstrument, quote: QuoteRead | None, *, now: datetime
    ) -> Spread:
        if instrument.asset_class not in EQUITY_LIKE:
            return Spread(None, f"no spread is priced for a {instrument.asset_class.value}")
        if quote is None:
            return Spread(None, "it has no quote")
        evidence = quote.evidence
        allowed = self._policy.check(instrument.asset_class, evidence, now=now)
        if not allowed.ok:
            return Spread(None, allowed.reason)
        if quote.halted:
            return Spread(None, "it is halted")
        outside = self._outside_session(instrument, evidence)
        if outside is not None:
            return Spread(None, outside)
        bid, ask = evidence.bid, evidence.ask
        if bid is None or ask is None:
            return Spread(None, "its quote does not show both a bid and an ask")
        if bid >= ask:
            return Spread(None, f"its quote is crossed or locked (bid {bid}, ask {ask})")
        return Spread(2 * (ask - bid) / (ask + bid), allowed.reason)

    def _outside_session(self, instrument: TradedInstrument, evidence: QuoteEvidence) -> str | None:
        """Why the quote may not be of the venue's session; ``None`` when all of it is."""
        read_at = evidence.observed_at
        late = evidence.delay_seconds or 0
        try:
            venue = self._calendars.venue_for_ibkr(instrument.listing_exchange)
            status = self._calendars.tradability(venue, read_at, conid=instrument.conid)
        except CalendarError as exc:
            return f"its venue cannot be judged: {exc}"
        if status.window is None:
            return f"its quote was read while {venue} was not tradable ({status.detail})"
        if not status.window.contains(read_at - timedelta(seconds=late)):
            return f"its quote may be from before {venue} was tradable ({late} s late)"
        return None
