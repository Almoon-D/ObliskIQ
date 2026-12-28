"""The reports as the owner reads them (``reporting/brief.py``): short, in Spanish, with what was
done, what needs a look and what waits for the owner, whatever is missing."""

import ast
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid7
from zoneinfo import ZoneInfo

import pytest
from board_rig import AT, digest, intent, plan

from obliskiq.capital.idle import IdleCash, IdleReason
from obliskiq.capital.planner import ReservationLine, ReservationPlan
from obliskiq.config import ObliskConfig
from obliskiq.config.schema_execution import CurrencyPair
from obliskiq.decision.breakers import BreakerReport, BreakerState, LossBrake
from obliskiq.decision.market_alarm import MarketHold
from obliskiq.decision.thesis_plan import ThesisPlan
from obliskiq.domain.capital import (
    CashEvent,
    OptionEffect,
    OwnerQuestion,
    QuestionKind,
    QuestionOption,
    WithdrawalReservation,
)
from obliskiq.domain.orders import (
    ExecutionMode,
    Fill,
    IntentRole,
    OrderSide,
    ReconcileFinding,
    ReconcileRun,
    ReconcileStatus,
)
from obliskiq.domain.thesis import Thesis
from obliskiq.execution.currency import ConversionOutcome
from obliskiq.execution.executor import CycleReport
from obliskiq.ibkr.orders import PlacementStatus
from obliskiq.reporting import brief
from obliskiq.reporting.bar import HuntReading
from obliskiq.reporting.digest import Digest, VenueLine, render_digest
from obliskiq.reporting.names import Names
from obliskiq.reporting.record import Told
from obliskiq.reporting.spanish import moment
from obliskiq.reporting.summary import QUIET_ACTIONS, CycleSummary
from obliskiq.store.market_alarm import (
    FALLING,
    HOLDING,
    INDEX,
    AlarmReading,
    MarketFall,
    Watched,
)
from obliskiq.store.runs import RunRow

D = Decimal
MADRID = ZoneInfo("Europe/Madrid")
SRC = Path(__file__).parents[2] / "src" / "obliskiq"


NAMES = Names(
    {163606916: "XDWD"}.get, [CurrencyPair(symbol="EUR.USD", conid=55, base="EUR", quote="USD")]
)


def day(found: Digest, *, rows: int = 10) -> Told:
    return brief.digest(
        found,
        rows=rows,
        currency="EUR",
        zone=MADRID,
        names=NAMES,
        venues={"XNYS": "New York Stock Exchange"},
    )


def reservation(**changes: Any) -> WithdrawalReservation:
    fields: dict[str, Any] = {
        "reservation_id": 1, "amount": D(800), "currency": "EUR", "due_date": date(2026, 12, 20),
        "reason": "car", "created_at": AT, "created_by": "owner", "updated_at": AT,
    }  # fmt: skip
    return WithdrawalReservation(**{**fields, **changes})


def question(kind: QuestionKind = QuestionKind.PROTECTED_CUT) -> OwnerQuestion:
    return OwnerQuestion(
        question_id=4, kind=kind, reservation_id=1, context="R1 needs 500 EUR", default="proceed",
        deadline=AT, created_at=AT,
        options=(
            QuestionOption(key="proceed", effect=OptionEffect.PROCEED, label="sell",
                           tax_cost=D("12.5"), strategy_cost=D(20)),
            QuestionOption(key="postpone", effect=OptionEffect.POSTPONE, label="later",
                           tax_cost=None, strategy_cost=None, due_date=date(2027, 1, 15)),
            QuestionOption(key="reduce", effect=OptionEffect.REDUCE, label="less",
                           tax_cost=None, strategy_cost=None, amount=D(300)),
            QuestionOption(key="after_year_end", effect=OptionEffect.AFTER_YEAR_END, label="wait",
                           tax_cost=None, strategy_cost=None, not_before=date(2027, 1, 4)),
        ),
    )  # fmt: skip


def fill(side: OrderSide = OrderSide.BUY, **changes: Any) -> Fill:
    fields: dict[str, Any] = {
        "execution_id": str(uuid7()), "coid": "c", "conid": 163606916, "side": side,
        "quantity": D(3), "price": D("177.6"), "commission": D(3), "executed_at": AT,
    }  # fmt: skip
    return Fill(**{**fields, **changes})


# ── an order and a question ──


def test_an_order_reads_as_what_it_does(shipped_settings: ObliskConfig) -> None:
    made = intent(shipped_settings)
    assert NAMES.order(made) == "compra de 2 XDWD"
    unknown = made.model_copy(update={"terms": made.terms.model_copy(update={"conid": 7})})
    assert NAMES.order(unknown) == "compra de 2 el valor 7 de IBKR"
    sell = made.model_copy(
        update={
            "terms": made.terms.model_copy(update={"side": OrderSide.SELL, "quantity": D("0.5")})
        }
    )
    assert NAMES.order(sell) == "venta de 0,5 XDWD"
    by_value = made.model_copy(
        update={"terms": made.terms.model_copy(update={"quantity": None, "cash_quantity": D(1500)})}
    )
    assert NAMES.order(by_value) == "compra de XDWD por 1.500,00"
    stop = made.model_copy(update={"role": IntentRole.PROTECTIVE})
    assert NAMES.order(stop) == "protección de XDWD"


@pytest.mark.parametrize(
    ("side", "words"),
    [
        (OrderSide.BUY, "cambio de 1.500,00 $ a EUR"),
        (OrderSide.SELL, "cambio de 1.500,00 € a USD"),
    ],
)
def test_a_conversion_reads_as_what_it_gives_up(side: OrderSide, words: str) -> None:
    """A conversion's order is sized in the currency it sells."""
    said = NAMES.trade(55, side, role=IntentRole.CONVERSION, quantity=None, cash=D(1500))
    assert said == words


def test_the_day_counts_orders_not_executions(shipped_settings: ObliskConfig) -> None:
    """Fills of one order are one trade at their average price; a change of currency is no
    purchase."""
    parts = [fill(price=D(100)), fill(price=D(103), quantity=D(6)), fill(coid="other")]
    change = fill(OrderSide.BUY, conid=55, quantity=D("10.5"), price=D("1.2"), coid="fx")
    found = digest(shipped_settings, fills=[*parts, change])
    lines = day(found).body.splitlines()
    assert "Hoy: 2 compras." in lines
    assert "• Compra de 9 XDWD a 102" in lines
    assert "• Compra de 3 XDWD a 177,6" in lines
    assert "• Cambio de 12,60 $ a EUR" in lines
    alone = day(digest(shipped_settings, fills=[change])).body.splitlines()
    assert "Hoy no ha comprado ni vendido nada." in alone
    assert "• Cambio de 12,60 $ a EUR" in alone


def test_a_question_says_why_and_what_each_option_does() -> None:
    asked = question()
    text = brief.question(asked, reservation(), currency="EUR", names=["SAN", "ASML"])
    assert text.splitlines() == [
        "Para la retirada de 800,00 € para el 20/12/2026, el bot tendría que vender SAN y ASML "
        "antes de lo que le conviene.",
        "• proceed: vender lo que haga falta y cobrar en la fecha prevista (impuestos 12,50 €, "
        "coste estimado 20,00 €)",
        "• postpone: cobrar el 15/01/2027",
        "• reduce: cobrar solo 300,00 € en la fecha prevista",
        "• after_year_end: vender a partir del 04/01/2027, para pagar el impuesto un año más tarde",
    ]
    later = brief.question(question(QuestionKind.LATER_DATE), None, currency="EUR")
    assert later.startswith("Para una retirada, el bot venderá algo en los últimos días posibles")
    assert "cobrar solo 300,00 en la fecha" in later
    assert brief.default_option(asked, None) == (
        "vender lo que haga falta y cobrar en la fecha prevista"
    )


# ── a cycle ──


def test_every_step_the_executor_reports_has_words() -> None:
    tree = ast.parse((SRC / "execution" / "executor.py").read_text(encoding="utf-8"))
    actions = {
        text.value
        for call in ast.walk(tree)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and call.func.attr == "add"
        and isinstance(call.func.value, ast.Name)
        and call.func.value.id == "report"
        for text in ast.walk(call.args[1])
        if isinstance(text, ast.Constant) and isinstance(text.value, str)
    }
    assert "not placed" in actions
    actions |= {status.value for status in PlacementStatus}  # how a placement ended
    assert actions - QUIET_ACTIONS == set(brief.STEPS)


def test_a_cycle_says_what_was_ordered_and_what_failed(shipped_settings: ObliskConfig) -> None:
    made = intent(shipped_settings)
    conversion = made.model_copy(update={"role": IntentRole.CONVERSION})
    other = made.model_copy(
        update={"terms": made.terms.model_copy(update={"conid": 7, "side": OrderSide.SELL})}
    )
    report = CycleReport()
    report.add(uuid7(), "placed", "order 1001")
    report.add(uuid7(), "placed", "order 1002")
    report.add(uuid7(), "waiting", "quiet")
    report.add(uuid7(), "something new", "x")
    report.conversions.append(ConversionOutcome("USD", None, D(187), "filled", "Filled"))
    report.conversions.append(ConversionOutcome("GBP", None, D(1), "failed", "no quote"))
    report.reconcile = ReconcileRun(
        at=AT,
        status=ReconcileStatus.DRIFT,
        findings=(ReconcileFinding(kind="position", detail="conid 1 differs", freezes=True),),
    )
    summary = CycleSummary(
        "us_late", ExecutionMode.PAPER, "partial", plan(), (made, other, conversion), report, ("x",)
    )
    told = brief.cycle(summary, names=NAMES, currency="EUR")
    assert told.subject == ("Revisión de EE. UU. (última hora): 1 compra y 1 venta, con errores")
    assert told.body.splitlines() == [
        "• Compra de 2 XDWD, unos 245 €",
        "• Venta de 2 el valor 7 de IBKR",
        "• Órdenes enviadas a IBKR: 2",
        "• Otros movimientos de órdenes: 1",
        "• Cambio de moneda a USD: hecho",
        "• Cambio de moneda a GBP: no se ha podido",
        "La cuenta y las notas del bot no cuadran: no compra nada nuevo.",
        "La reserva se queda como está por ahora.",
        "Algo ha fallado. El detalle está en el registro que lee Claude.",
        "",
        "Modo de prueba: órdenes en IBKR con dinero ficticio.",
    ]
    quiet = CycleSummary("mine", ExecutionMode.SHADOW, "ok", None, (), None)
    assert brief.cycle(quiet, names=NAMES, currency="EUR") == Told(
        "Revisión de mine: sin órdenes nuevas", "Modo simulado: no se envía nada a IBKR."
    )
    green = replace(
        summary,
        report=CycleReport(
            reconcile=ReconcileRun(at=AT, status=ReconcileStatus.GREEN, findings=())
        ),
    )
    assert "no cuadran" not in brief.cycle(green, names=NAMES, currency="EUR").body
    unread = replace(green, report=CycleReport())
    assert "no cuadran" not in brief.cycle(unread, names=NAMES, currency="EUR").body


# ── the day ──


def test_the_day_says_how_much_cash_earns_nothing_and_why(shipped_settings: ObliskConfig) -> None:
    parts = (
        (IdleReason.WITHDRAWAL, D("300.40")),
        (IdleReason.FLOOR, D(10)),
        (IdleReason.REMAINDER, D("0.30")),
    )
    idle = replace(plan(), idle=IdleCash(D("310.70"), parts))
    found = digest(shipped_settings, plan=idle)
    assert (
        "idle cash 310.70: withdrawal 300.40"
        in render_digest(found, rows=5, base_currency="EUR")[1]
    )
    told = day(found)
    assert "En efectivo: 311 € (300 € para tus retiradas y 10 € para comisiones)." in told.body
    none = replace(plan(), idle=IdleCash(D(0), ()))
    assert "En efectivo" not in day(digest(shipped_settings, plan=none)).body


def test_every_reason_for_idle_cash_is_told_in_spanish(shipped_settings: ObliskConfig) -> None:
    parts = tuple((reason, D(10)) for reason in IdleReason)
    idle = replace(plan(), idle=IdleCash(D(70), parts))
    body = day(digest(shipped_settings, plan=idle)).body
    assert body.count("10 €") == len(IdleReason)


def test_a_quiet_day_is_four_lines(shipped_settings: ObliskConfig) -> None:
    hunt = HuntReading(
        ExecutionMode.PAPER, D(1), D(250), D(750), D("0.1"), 90, D("0.0123"), True, ""
    )
    told = day(digest(shipped_settings, hunt=hunt, venues=[], alerts={}, problems=[]))
    assert told == Told(
        "Resumen del 16/11/2026: todo en orden",
        "La cartera del bot vale 1.000,00 € (+1,2 % este año).\n"
        "En ideas: 250,00 €. En la reserva: 750,00 €.\n"
        "Hoy no ha comprado ni vendido nada.\n"
        "\n"
        "No tienes que hacer nada.\n"
        "\n"
        "Modo de prueba: órdenes en IBKR con dinero ficticio.",
    )


def test_a_busy_day_says_what_was_traded_and_what_to_look_at(
    shipped_settings: ObliskConfig,
) -> None:
    thesis = cast(Thesis, SimpleNamespace(instrument=SimpleNamespace(symbol="SAN")))
    run = RunRow("r", "cycle:europe", AT.date(), AT, AT, "partial", 3, 3, 1, {})
    due = reservation()
    found = digest(
        shipped_settings,
        kill_on=True,
        reconcile=ReconcileRun(at=AT, status=ReconcileStatus.INCOMPLETE, findings=()),
        fills=[fill(simulated=True), fill(OrderSide.SELL), fill(OrderSide.SELL, conid=9)],
        theses=ThesisPlan(
            ExecutionMode.PAPER, AT, decisions=[cast(Any, SimpleNamespace(thesis=thesis))]
        ),
        ended=[(thesis, None)],
        reservations=ReservationPlan(
            ExecutionMode.PAPER,
            AT,
            lines=[
                ReservationLine(due, D(800), shortfall=D(120)),
                ReservationLine(due, D(800)),
            ],
        ),
        questions=[question()],
        cash_events=[
            CashEvent(event_id=2, currency="USD", amount=D("4.1"), detected_at=AT, updated_at=AT)
        ],
        runs=[run, run],
        venues=[VenueLine("XNYS", "🚨", "x", True), VenueLine("XETR", "🚨", "x", True)],
        alerts={
            "service.venue_blocked:XNYS": "service.venue_blocked",
            "order.stop_missing:1": "order.stop_missing",
            "order.stop_missing:2": "order.stop_missing",
            "x": "service.unheard_of",
        },
    )
    told = day(found)
    assert told.subject == "Resumen del 16/11/2026: 9 cosas que mirar"
    assert told.body.splitlines() == [
        "La cartera del bot vale 1.000,00 €.",
        "Hoy: 1 compra y 2 ventas.",
        "• Compra de 3 XDWD a 177,6 (simulada)",
        "• Venta de 3 XDWD a 177,6",
        "• Venta de 3 el valor 9 de IBKR a 177,6",
        "Ideas abiertas: SAN.",
        "Ideas terminadas hoy: SAN.",
        "Retirada de 800,00 € para el 20/12/2026: faltan 120,00 €.",
        "Retirada de 800,00 € para el 20/12/2026: el dinero estará a tiempo.",
        "",
        "Qué mirar:",
        "• El freno de emergencia está puesto: no compra nada nuevo.",
        "• IBKR no ha dado los datos completos: no compra nada nuevo.",
        "• Pregunta Q4: contesta antes del 16/11/2026 a las 22:00.",
        "• Dinero sin explicar: +4,10 $. Dile a Claude qué fue.",
        "• 2 tareas del bot con errores hoy.",
        "• No opera por ahora en: New York Stock Exchange, XETR.",
        "• Una posición está sin protección completa (2).",
        "• Otro aviso sin resolver.",
        "• Algún dato del día no se ha podido leer.",
        "",
        "Modo de prueba: órdenes en IBKR con dinero ficticio.",
    ]
    short = day(found, rows=2).body
    assert "• Y 1 más" in short
    assert "• Y 7 más" in short


def test_a_day_with_nothing_read_says_so(shipped_settings: ObliskConfig) -> None:
    told = day(Digest(day=AT.date(), at=AT, kill_on=False))
    assert told.subject.endswith("todo en orden")
    assert "No se ha podido saber cuánto vale la cartera del bot." in told.body
    assert "Modo" not in told.body


def test_the_whole_account_is_not_taken_for_the_book_the_bot_manages(
    shipped_settings: ObliskConfig,
) -> None:
    lines = day(digest(shipped_settings, plan=None)).body.splitlines()
    assert lines[:2] == [
        "No se ha podido saber cuánto vale la cartera del bot.",
        "La cuenta entera de IBKR vale 1.000,00 €.",
    ]


def _state(status: str) -> BreakerState:
    return BreakerState("rolling", status, D("0.15"), 5, None, "r")


@pytest.mark.parametrize(
    ("status", "brake", "said"),
    [
        ("tripped", None, "El freno por pérdidas está puesto"),
        ("unreadable", None, "falta un valor reciente de la cartera"),
        ("ok", "0", "no entra en ninguna nueva hasta que se recuperen o quites el freno"),
        ("ok", "unreadable", "falta un precio reciente de las que tiene"),
        ("ok", "0.5", "con menos dinero"),
        ("ok", "1", None),
        ("ok", None, None),
    ],
)
def test_the_brakes_are_said_once(
    shipped_settings: ObliskConfig, status: str, brake: str | None, said: str | None
) -> None:
    brakes = {None: None, "unreadable": LossBrake("unreadable", D(0), "no close")}
    report = BreakerReport(
        book="shadow", at=AT, rolling=_state(status), hard=_state("ok"), latched=None, action="a",
        brake=brakes[brake] if brake in brakes else LossBrake("on", D(str(brake)), "fell"),
    )  # fmt: skip
    told = day(digest(shipped_settings, breakers=report, venues=[], alerts={}, problems=[]))
    if said is None:
        assert told.subject.endswith("todo en orden")
    else:
        assert told.subject.endswith("1 cosa que mirar")
        assert said in told.body


def _fall(name: str, kind: Watched, hours: int = 3) -> MarketFall:
    until = AT + timedelta(hours=hours)
    return MarketFall(len(name), name, kind, AT.date(), AT, until, D("0.05"), "it fell")


@pytest.mark.parametrize(
    ("falls", "waiting", "said"),
    [
        (
            (_fall("S&P 500", INDEX), _fall("MSCI World", INDEX, 1), _fall("NVDA", HOLDING)),
            True,
            [
                "Caída fuerte de S&P 500 y MSCI World: no compra nada nuevo hasta el {last}.",
                "Caída fuerte de NVDA: no compra más hasta el {last}.",
            ],
        ),
        ((), True, ["Posible caída fuerte de S&P 500, sin confirmar: las compras esperan."]),
        ((), False, []),
    ],
)
def test_what_the_off_hours_alarm_holds_is_in_the_day(
    shipped_settings: ObliskConfig, falls: tuple[MarketFall, ...], waiting: bool, said: list[str]
) -> None:
    seen = AlarmReading(
        7, "S&P 500", INDEX, AT, FALLING, "it fell", AT.date(), AT + timedelta(hours=3), AT,
        D("0.04"),
    )  # fmt: skip
    report = BreakerReport(
        book="shadow", at=AT, rolling=_state("ok"), hard=_state("ok"), latched=None, action="a",
        alarm=MarketHold(falls, (seen,) if waiting else (), {}),
    )  # fmt: skip
    told = day(digest(shipped_settings, breakers=report, venues=[], alerts={}, problems=[]))
    last = moment(AT + timedelta(hours=3), MADRID)
    for line in said:
        assert line.format(last=last) in told.body
    assert ("todo en orden" in told.subject) == (not said)
    assert "falta un valor reciente" not in told.body  # the breakers themselves are clear


def test_the_dashboards_caption() -> None:
    assert brief.dashboard(date(2026, 12, 24)) == "Panel del 24/12/2026"


def test_the_clock_is_the_owners() -> None:
    summer = datetime(2027, 7, 1, 7, 30, tzinfo=UTC) + timedelta(0)
    asked = question().model_copy(update={"deadline": summer})
    told = day(Digest(day=AT.date(), at=AT, kill_on=False, questions=[asked]))
    assert "antes del 01/07/2027 a las 09:30" in told.body
