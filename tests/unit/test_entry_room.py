"""What an idea's entry may take of the book's cash, and what must be raised for it: one in another
currency also needs its conversion's allowance and that currency's working balance (D240).

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from decimal import Decimal
from uuid import uuid4

import pytest

from obliskiq.decision.book_cash import CashRoom, EntryRoom

D = Decimal
ZERO = D(0)


def room(cash: str, **foreign: str) -> EntryRoom:
    held = {currency: D(amount) for currency, amount in foreign.items()}
    return EntryRoom(D(cash), "EUR", D(100), D("0.002"), held)


def test_an_entry_in_the_base_currency_takes_its_size() -> None:
    assert room("500").takes("EUR", D(400)) == 400
    assert room("500").largest("EUR", D(50)) == 450
    assert room("500").short("EUR", D(400), ZERO) == -100
    assert room("500").short("EUR", D(600), ZERO) == 100


def test_an_entry_in_another_currency_needs_its_conversion_and_working_balance_too() -> None:
    found = room("500")
    assert found.takes("USD", D(1000)) == 1002
    assert found.largest("USD", ZERO) == D(400) / D("1.002")
    assert found.short("USD", D(1000), ZERO) == 1002 - 400
    # Raised, that is exactly enough: the next cycle enters.
    after = room("1102")
    assert after.short("USD", D(1000), ZERO) == 0
    assert after.largest("USD", ZERO) == 1000


def test_the_working_balances_of_other_currencies_pay_for_nothing() -> None:
    # 60 of dollars and 300 of pounds: the pounds beyond their balance come home.
    found = room("500", USD="60", GBP="300", EUR="140")
    assert found.free("EUR", ZERO) == 500 - 60 - 100
    assert found.free("USD", ZERO) == 500 - 100 - 100  # its own balance is counted once
    assert room("500", USD="-20").free("EUR", ZERO) == 500


def test_a_currency_nobody_knows_is_counted_as_another() -> None:
    assert room("500").largest(None, ZERO) == room("500").largest("USD", ZERO)


def test_cash_below_the_floor_buys_nothing_and_the_floor_is_raised_with_the_entry() -> None:
    assert room("-30").largest("EUR", ZERO) == 0
    assert room("-30").short("EUR", D(400), ZERO) == 430


@pytest.mark.parametrize(
    ("account", "book", "spendable"),
    [("1000", "600", 250), ("300", "600", 50), ("1000", "200", 0)],
)
def test_the_book_spends_what_no_claim_takes(account: str, book: str, spendable: int) -> None:
    found = CashRoom(D(account), D(book), D(100), ZERO, {uuid4(): D(225)}, D(25))
    assert found.spendable == spendable
