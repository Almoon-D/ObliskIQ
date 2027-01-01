"""What a line in New York or Europe costs above the company's home share (DECISIONS D244, D250).

A receipt can be turned into home shares and back, so its price follows theirs; where the turning
is closed or dear it does not, and the buyer pays a premium that has nothing to do with the
company. SK hynix traded 38 % above Seoul at the end of 2026.

The premium is the mean of the line's last ``premium.sessions`` closes over the mean of the home
share's, each in the base, times the home shares a unit stands for. From ``premium.counted_from``
on, ``premium.fades`` of it is expected to go by an idea's horizon: :meth:`Premiums.kept` is the
share of its price the line then keeps, which the thesis gate counts as it counts what a currency
is expected to lose (D239). A smaller premium is shown and not counted; a discount is never counted
in an idea's favour. A gap of ``premium.implausible_from`` either way is read as a change of the
shares a unit stands for, and then, as when a close or a rate is missing, there is no premium and
nothing says what the line keeps.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Final

from ...config.schema import ObliskConfig
from ...data.stocks.receipts import Receipt, receipt
from ...store import stocks as stocks_repo
from ...store.db import Store
from .outlook import WHOLE, Kept
from .rates import BaseRates

ONE: Final = Decimal(1)


@dataclass(frozen=True, slots=True)
class Premium:
    """A line's price over its home shares', less one (0.38: 38 % dearer); ``None`` when it cannot
    be read, and why."""

    value: Decimal | None
    words: str


class Premiums:
    """Reads the premium of the lines away from home on one day, each once."""

    def __init__(
        self, store: Store, settings: ObliskConfig, *, as_of: date, rates: BaseRates | None = None
    ) -> None:
        self._store = store
        self._settings = settings
        self._config = settings.sources.stocks.receipts.premium
        self._as_of = as_of
        self._rates = rates or BaseRates(store, settings, as_of=as_of)
        self._cache: dict[str, Premium] = {}

    def of(self, ticker: str) -> Premium | None:
        """The premium of ``ticker``; ``None`` for a name that has no home share to compare."""
        line = receipt(self._settings, ticker)
        if line is None or line.home is None:
            return None
        if ticker not in self._cache:
            self._cache[ticker] = self._read(line, line.home)
        return self._cache[ticker]

    def kept(self, ticker: str) -> Kept:
        """The share of its price ``ticker`` keeps when its premium goes as expected."""
        premium = self.of(ticker)
        if premium is None:
            return WHOLE
        value = premium.value
        if value is None:
            return Kept(None, premium.words)
        if value < self._config.counted_from:
            return Kept(ONE, premium.words)
        left = value * (ONE - self._config.fades)
        return Kept(
            (ONE + left) / (ONE + value),
            f"{premium.words}, and {self._config.fades:.0%} of that is expected to go",
        )

    def _read(self, line: Receipt, home: str) -> Premium:
        here, there = self._mean_close(line.ticker), self._mean_close(home)
        for symbol, mean in ((line.ticker, here), (home, there)):
            if mean is None:
                return Premium(
                    None,
                    f"{symbol} has no {self._config.sessions} recent closes to read the premium "
                    f"of {line.ticker} from",
                )
        for currency in (line.quoted, line.currency):
            reading = self._rates.reading(currency)
            if reading.value is None:
                return Premium(None, f"the premium of {line.ticker} is not read: {reading.reason}")
        paid, worth = self._rates.to_base(line.quoted), self._rates.to_base(line.currency)
        # Every one of them was read.
        assert here is not None
        assert there is not None
        assert paid is not None
        assert worth is not None
        ratio = here * paid / (there * worth * line.shares)
        most = ONE + self._config.implausible_from
        if not ONE / most < ratio < most:
            return Premium(
                None,
                f"{line.ticker} trades at {ratio:.2f} times {line.shares:g} of {home}: the "
                "shares a unit stands for have probably changed",
            )
        value = ratio - ONE
        side = "more" if value >= 0 else "less"
        return Premium(value, f"{line.ticker} costs {abs(value):.1%} {side} than {home} at home")

    def _mean_close(self, symbol: str) -> Decimal | None:
        """The mean of the newest closes held, when there are enough and the last is recent."""
        sessions = self._config.sessions
        bars: Sequence[stocks_repo.HeldBar] = stocks_repo.bars_of(
            self._store, symbol, as_of=self._as_of
        )[-sessions:]
        oldest = self._as_of - timedelta(
            days=self._settings.llm.analyst.fact_sheet.price_stale_after_days
        )
        if len(bars) < sessions or bars[-1].session < oldest:
            return None
        return sum((Decimal(repr(bar.close)) for bar in bars), Decimal(0)) / sessions
