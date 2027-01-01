"""What the tax record counts beside the account's trades: the lots held before them and the income
its cash showed (MASTER_PLAN §5.16, DECISIONS D249).

* **An opening lot** is a purchase on the day it was made, so the order of sale and the two-month
  rule see it as they see any other. The owner enters the units the account shows that day; where
  the bot knows of a split since the purchase, they are put back on the shares bought.
* **Income** is a dividend or interest the owner classified, before tax and at the rate of the day
  it was paid. Income in a foreign currency leaves what arrived as a lot of that currency.
* **Tax withheld** counts toward the credit up to the rate the profile states for dividends of that
  country: a source that kept more than its treaty allows owes the rest itself. Where the profile
  states no rate nothing is credited, and the record says so.
* **Money out** (interest paid, a dividend taken back, tax kept apart from its income) lowers
  nothing here: it is listed as left out, never lost.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Sequence
from datetime import UTC, date, datetime, time
from decimal import Decimal

from ..domain.capital import AdjustmentKind
from ..domain.share_change import ShareChange
from ..domain.tax import IncomeEvent, OpeningLot
from ..jurisdiction.tax import TaxPolicy
from ..store.tax_entries import CountedIncome, IncomeFlow

ZERO = Decimal(0)


def start_of(day: date) -> datetime:
    """Where an entry of ``day`` stands among the trades: before those of its day."""
    return datetime.combine(day, time.min, tzinfo=UTC)


def units_bought(opening: OpeningLot, changes: Sequence[ShareChange]) -> Decimal:
    """``opening``'s units on the shares of the day they were bought: the splits between that day
    and the day it was entered, which the record goes through again, undone."""
    units = opening.quantity
    for change in changes:
        if start_of(opening.acquired_on) <= change.effective_at <= opening.entered_at:
            units = units * change.old_shares / change.new_shares
    return units


def left_out(item: IncomeFlow, *, paper: bool) -> str | None:
    """Why ``item`` is no income of the record; ``None`` when it is."""
    if paper and not item.flow.in_book:
        return "not money of the managed book: left out on paper"
    if item.flow.category is AdjustmentKind.WITHHOLDING_TAX:
        return (
            "tax withheld counts with the income it was kept from: say it there "
            "(`cash reclassify F<number> dividend --gross … --withheld … --country …`)"
        )
    if item.flow.amount < ZERO:
        return "money paid out: it lowers no income here"
    return None


def amounts(item: IncomeFlow) -> tuple[Decimal, Decimal, str | None]:
    """The income before tax, what its source kept and the country, in the flow's currency."""
    said = item.terms
    if said is None:
        return item.flow.amount, ZERO, None
    return said.gross, said.withheld, said.source_country


def counted(item: IncomeFlow, rate: Decimal, policy: TaxPolicy) -> tuple[CountedIncome, str]:
    """``item`` in the base currency at ``rate``, and what the record says of the tax withheld."""
    gross, withheld, country = amounts(item)
    credited = ZERO
    detail = "counted; no tax withheld was stated"
    if withheld > ZERO:
        assert country is not None  # the terms refuse tax withheld by no country
        dividend = item.flow.category is AdjustmentKind.DIVIDEND
        ceiling = policy.withholding_rate(country) if dividend else None
        if ceiling is None:
            detail = f"counted; the tax {country} kept is not credited: the profile states no rate"
        else:
            credited = min(withheld, gross * ceiling) * rate
            over = withheld > gross * ceiling
            detail = f"counted; the tax {country} kept is credited" + (
                f" up to {ceiling:%} of the income" if over else ""
            )
    return (
        CountedIncome(
            received_on=item.received_on,
            gross=gross * rate,
            withheld=withheld * rate,
            credited=credited,
            source_country=country,
        ),
        detail,
    )


def ledger_event(item: IncomeFlow, income: CountedIncome) -> IncomeEvent:
    """``income`` as the ledger takes it: only income whose tax is credited is foreign there."""
    return IncomeEvent(
        security=f"F{item.flow_id}",
        received_on=income.received_on,
        gross=income.gross,
        withheld=income.credited,
        source_country=income.source_country,
    )


def arrived(item: IncomeFlow) -> Decimal:
    """What is left of the income in the account, in the flow's currency."""
    gross, withheld, _ = amounts(item)
    return gross - withheld
