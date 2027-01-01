"""What the owner reads of the service's messages: every one in short Spanish, naming the order,
the security or the money it is about, beside the full English text of the record.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from order_rig import terms
from service_rig import IBGM, IWDA, ServiceRig

from obliskiq.domain.orders import Fill, IntentState, OrderSide, ReconcileStatus
from obliskiq.execution.boundary import OrderAlert, OrderAlertKind
from obliskiq.reporting import digest as digest_module
from obliskiq.store import capital as capital_repo
from obliskiq.store import orders as orders_repo

BEFORE_EUROPE = datetime(2026, 10, 26, 8, 55, tzinfo=UTC)
DIGEST = datetime(2026, 10, 26, 20, 30, tzinfo=UTC)


async def run_until(s: ServiceRig, start: datetime, until: datetime) -> None:
    s.clock.wall.now = start
    await s.service.run(asyncio.Event(), until=until)


async def heard_of(
    s: ServiceRig,
    kind: OrderAlertKind,
    *,
    intent_id: UUID | None = None,
    conid: int | None = None,
    case: str = "",
) -> str:
    """What the owner reads of an order alert, its title first."""
    s.hooks.order(OrderAlert(kind, intent_id, "the detail", BEFORE_EUROPE, case, conid))
    await s.reporter.flush()
    told = s.notifier.told[-1]
    assert told is not None
    return f"{told.subject}\n{told.body}"


async def test_a_day_of_the_service_is_told_in_spanish(make: Any) -> None:
    s = await make(paper=True)
    s.broker.settle_cash = True
    await run_until(s, BEFORE_EUROPE, BEFORE_EUROPE + timedelta(minutes=20))
    s.fill_working()
    await run_until(s, DIGEST - timedelta(minutes=1), DIGEST + timedelta(minutes=1))
    assert None not in s.notifier.told  # nothing fell back to the record's English

    (cycle,) = s.notifier.heard("ObliskIQ europe cycle")
    assert cycle is not None
    assert cycle.subject == "Revisión de Europa: 3 compras"
    assert "• Compra de 1 IWDA, unos 126 €" in cycle.body
    assert "• Cambio de moneda a USD: hecho" in cycle.body
    assert cycle.body.endswith("Modo de prueba: órdenes en IBKR con dinero ficticio.")

    (digest,) = s.notifier.heard("ObliskIQ daily digest")
    assert digest is not None
    assert digest.subject == "Resumen del 26/10/2026: todo en orden"
    assert "Hoy: 3 compras.\n• Compra de 1 IWDA a 146,58" in digest.body
    assert "• Cambio de 227,00 € a USD" in digest.body
    assert "conid" not in digest.body
    assert "conid" in s.notifier.digest()  # the record keeps every detail
    assert s.notifier.captions == ["Panel del 26/10/2026"]

    (week,) = s.notifier.heard("ObliskIQ weekly scoreboard")
    (month,) = s.notifier.heard("ObliskIQ monthly scoreboard")
    assert week is not None
    assert month is not None
    assert week.subject == "Resumen de la semana hasta el 26/10/2026"
    assert month.subject == "Resumen del mes hasta el 26/10/2026"


async def test_the_digest_tells_the_bots_trades_from_the_others(make: Any) -> None:
    s = await make(paper=True)
    by_hand = [
        Fill(
            execution_id=f"hand-{n}", coid=coid, conid=IWDA, side=OrderSide.BUY,
            quantity=Decimal(1), price=Decimal(100), commission=Decimal(1),
            executed_at=DIGEST - timedelta(hours=n),
        )
        for n, coid in ((1, None), (2, "another-program"))
    ]  # fmt: skip
    await s.rig.store(orders_repo.upsert_fills, by_hand)
    await run_until(s, DIGEST - timedelta(minutes=1), DIGEST + timedelta(minutes=1))
    (told,) = s.notifier.heard("ObliskIQ daily digest")
    assert told is not None
    assert (
        "Hoy no ha comprado ni vendido nada.\nOperaciones de la cuenta que no son del bot: 2."
        in (told.body)
    )
    assert "Fills today (0):" in s.notifier.digest()
    assert "Fills today the bot did not order: 2" in s.notifier.digest()


async def test_an_alert_names_its_security_or_its_order(make: Any) -> None:
    s = await make()
    kind = OrderAlertKind.STOP_MISSING
    assert "Valor: IBGM." in await heard_of(s, kind, conid=IBGM)
    assert "Valor: el valor 7 de IBKR." in await heard_of(s, kind, conid=7, intent_id=uuid4())
    stored = await s.rig.intent(
        terms(conid=IWDA, quantity="5", limit="146.6", side=OrderSide.BUY),
        state=IntentState.SUBMITTED,
    )
    intent_id = stored.intent.intent_id
    unknown = OrderAlertKind.OUTCOME_UNKNOWN
    assert "Orden: compra de 5 IWDA." in await heard_of(s, unknown, intent_id=intent_id)
    # An order the store does not know, and an alert about none, name nothing.
    assert "Orden:" not in await heard_of(s, unknown, intent_id=uuid4())
    assert "Orden:" not in await heard_of(s, OrderAlertKind.BOOK_CASH_NEGATIVE)


async def test_unexplained_cash_says_how_much(make: Any) -> None:
    s = await make()
    kind = OrderAlertKind.RECONCILIATION_DRIFT
    assert "Cantidad:" not in await heard_of(s, kind, case=ReconcileStatus.INCOMPLETE.value)
    for currency, amount in (("EUR", "12.34"), ("USD", "-5")):
        await s.rig.store(
            capital_repo.note_unexplained, currency, Decimal(amount), at=BEFORE_EUROPE
        )
    s.reporter.book.end_round("order", set())
    text = await heard_of(s, kind, case="cash")
    assert "Cantidad: +12,34 € y -5,00 $." in text


async def test_an_alert_whose_order_cannot_be_read_still_goes_out(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = await make()

    async def broken(*_: Any, **__: Any) -> Any:
        raise RuntimeError("the store is locked")

    monkeypatch.setattr(s.path.worker, "run", broken)
    text = await heard_of(s, OrderAlertKind.OUTCOME_UNKNOWN, intent_id=uuid4())
    assert text.startswith("🚨 ")
    assert "Orden:" not in text


async def test_what_the_digest_cannot_read_is_said_in_both_texts(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: Any, **__: Any) -> Any:
        raise RuntimeError("no table")

    monkeypatch.setattr(digest_module, "screen_summary", broken)
    monkeypatch.setattr(digest_module, "source_health", broken)
    s = await make()
    await run_until(s, DIGEST - timedelta(minutes=1), DIGEST + timedelta(minutes=1))
    assert "the stock screen cannot be read: RuntimeError" in s.notifier.digest()
    assert "the events cannot be read: RuntimeError" in s.notifier.digest()
    (told,) = s.notifier.heard("ObliskIQ daily digest")
    assert told is not None
    assert "• Algún dato del día no se ha podido leer." in told.body
    assert "RuntimeError" not in told.body
