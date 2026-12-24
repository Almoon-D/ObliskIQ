"""What the owner calls what the bot trades: a security by its symbol, a spot currency pair by the
change of currency it makes (the owner never reads an IBKR id that has a name).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Final, Self

from ..capital.allocation import THESIS_BOOK
from ..config import ObliskConfig
from ..config.schema_execution import CurrencyPair
from ..domain.orders import IntentRole, OrderIntent, OrderSide
from ..execution.fx import ConversionLeg
from ..execution.instruments import InstrumentDirectory
from .spanish import money, number, units

ZERO = Decimal(0)
#: The scoreboard's layers as the owner knows them.
_LAYERS: Final = {THESIS_BOOK: "la cartera de ideas"}


@dataclass(frozen=True, slots=True)
class Names:
    """The names of the IBKR ids: ``symbol`` answers ``None`` for one nothing describes."""

    symbol: Callable[[int], str | None]
    pairs: Sequence[CurrencyPair]

    @classmethod
    def of(cls, directory: InstrumentDirectory, settings: ObliskConfig) -> Self:
        def symbol(conid: int) -> str | None:
            instrument = directory.describe(conid)
            return None if instrument is None else instrument.symbol

        return cls(symbol, settings.execution.currency.pairs)

    def security(self, conid: int) -> str:
        return self.symbol(conid) or f"el valor {conid} de IBKR"

    def conversion(self, conid: int, side: OrderSide) -> ConversionLeg | None:
        """The change of currency a trade on ``conid`` makes; ``None`` for a security."""
        found = (pair for pair in self.pairs if pair.conid == conid)
        return next((ConversionLeg(pair, side) for pair in found), None)

    def order(self, intent: OrderIntent) -> str:
        """An order in words: ``compra de 5 VWCE``, ``cambio de 100,00 € a USD``."""
        terms = intent.terms
        return self.trade(
            intent.conid,
            intent.side,
            role=intent.role,
            quantity=terms.quantity,
            cash=terms.cash_quantity,
        )

    def trade(
        self,
        conid: int,
        side: OrderSide,
        *,
        role: IntentRole,
        quantity: Decimal | None,
        cash: Decimal | None,
    ) -> str:
        leg = self.conversion(conid, side)
        if leg is not None:
            return changed(leg, cash or ZERO)
        name = self.security(conid)
        if role is IntentRole.PROTECTIVE:
            return f"protección de {name}"
        what = "compra" if side is OrderSide.BUY else "venta"
        if quantity is None:
            return f"{what} de {name} por {number(cash or ZERO)}"
        return f"{what} de {units(quantity)} {name}"


def layer(name: str) -> str:
    """A layer of the scoreboard; one with no name for the owner keeps its own, in quotes."""
    return _LAYERS.get(name, f"«{name}»")


def changed(leg: ConversionLeg, amount: Decimal) -> str:
    """A change of currency by the ``amount`` it gives up."""
    return f"cambio de {money(amount, leg.source)} a {leg.target}"
