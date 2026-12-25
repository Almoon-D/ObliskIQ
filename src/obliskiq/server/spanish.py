"""The Telegram bot's answers in the owner's Spanish (``reporting.language`` ``es``).

Each function words one of the cockpit's answers, the same the English reply is made from; the
record keeps the English one.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any, Final
from zoneinfo import ZoneInfo

from ..config.schema_execution import CurrencyPair
from ..domain.capital import OwnerQuestion, WithdrawalReservation
from ..domain.orders import ExecutionMode, IntentRole, IntentState, OrderSide, ReconcileStatus
from ..reporting import brief
from ..reporting.names import Names
from ..reporting.spanish import day, listed, moment, money, sentence, units

HELP: Final = """\
Puedes escribirme esto:
/status: cómo está el bot
/positions: lo que tiene
/intents: órdenes abiertas
/theses: ideas abiertas
/questions: preguntas para ti
/answer <pregunta> <opción>
/deposit <cantidad> [moneda]: has metido dinero
/withdraw <cantidad> [moneda] <AAAA-MM-DD> [motivo]: vas a sacar dinero
/settings: tus ajustes
/set <ajuste> <valor> [motivo]
/confirm <código>: hacer lo que te he repetido
/pause [motivo] y /pause off: parar y seguir
/kill [motivo]: freno de emergencia
O dilo con tus palabras: «he metido 1.000 €», «en 15 días necesito retirar 500 €».\
"""
NOT_UNDERSTOOD: Final = "No te he entendido."
REFUSED: Final = "No se ha hecho nada: el bot no lo acepta. Claude puede ver el motivo."
SETTING_REFUSED: Final = (
    "No se ha cambiado nada. Desde aquí solo valen los ajustes que salen en /settings, y dentro de "
    "sus límites."
)
FAILED: Final = "No se ha podido hacer. Claude puede ver el motivo."
NO_CODE: Final = "Ese código no vale, o ha caducado. Vuelve a escribir la orden."
PAUSED: Final = "En pausa: el bot no decide nada nuevo hasta que escribas /pause off."
RESUMED: Final = "Sin pausa: el bot sigue trabajando."
KILLED: Final = (
    "Freno de emergencia puesto: el bot cancela las compras pendientes y no hace nuevas. Las "
    "protecciones siguen. Para quitarlo, en el ordenador del bot: `uv run obliskiq kill off "
    '--reason "…"`.'
)

_STATES: Final = {
    IntentState.PROPOSED: "propuesta",
    IntentState.APPROVED: "aprobada",
    IntentState.STAGED: "preparada",
    IntentState.SUBMITTED: "enviada a IBKR, sin respuesta todavía",
    IntentState.WORKING: "puesta en IBKR",
    IntentState.PARTIALLY_FILLED: "cumplida en parte",
}


def _when(text: str, zone: ZoneInfo) -> str:
    return moment(datetime.fromisoformat(text), zone)


def echo(what: str, code: str, minutes: int) -> str:
    return (
        f"{what}\nTodavía no se ha hecho nada. Para hacerlo, escribe /confirm {code} antes de "
        f"{minutes} minutos."
    )


def done(what: str) -> str:
    return f"Hecho. {what}"


def setting(details: dict[str, Any]) -> str:
    return f"Cambio de ajuste: {details['changes']}. Vale desde la próxima revisión del bot."


def deposit(details: dict[str, Any]) -> str:
    amount = money(Decimal(details["amount"]), details["currency"])
    return f"Has metido {amount} el {_day(details['on'])}: el bot lo invertirá."


def withdraw(details: dict[str, Any]) -> str:
    amount = money(Decimal(details["amount"]), details["currency"])
    return (
        f"Vas a sacar {amount} el {_day(details['due_date'])}: el bot lo aparta ya y vende lo que "
        "haga falta. Si tiene que vender algo que no le conviene, te pregunta antes."
    )


def _day(text: str) -> str:
    return day(datetime.fromisoformat(text).date())


def answer(asked: OwnerQuestion, option: str, reservation: WithdrawalReservation | None) -> str:
    chosen = next(o for o in asked.options if o.key == option)
    return f"Pregunta Q{asked.question_id}: {brief.option(chosen, reservation)}."


def status(found: dict[str, Any], zone: ZoneInfo) -> str:
    beat = found["heartbeat"]
    if beat["at"] is None:
        alive = "El bot todavía no ha arrancado."
    elif beat["stale"]:
        alive = f"OJO: el bot no da señales desde el {_when(beat['at'], zone)}."
    else:
        alive = f"El bot está en marcha (última señal, el {_when(beat['at'], zone)})."
    mode = ExecutionMode(str(found["mode"]).split(" ", 1)[0])
    lines = [alive, brief.MODES[mode]]
    if found["kill_switch"] == "ON":
        lines.append("El freno de emergencia está puesto.")
    if found["paused"]:
        lines.append("Está en pausa.")
    run = found["reconciliation"]
    if run is not None:
        lines += filter(None, [brief.reconciled(ReconcileStatus(run["status"]))])
    nav = found["nav"]
    if nav is not None:
        whole = money(Decimal(str(nav["value"])), nav["currency"])
        lines.append(f"La cuenta entera de IBKR vale {whole}.")
    lines.append(
        f"Órdenes abiertas: {found['open_intents']}. Preguntas para ti: {found['open_questions']}."
    )
    return "\n".join(lines)


def positions(found: dict[str, Any], zone: ZoneInfo) -> str:
    if "positions" not in found:
        return "Todavía no hay datos: el bot los escribe cada día después de su resumen."
    currency = found["base_currency"]
    lines = [f"Según el bot, el {_when(found['read_by_service_at'], zone)}:"]
    if found.get("stale"):
        lines[0] = f"OJO, datos antiguos, del {_when(found['read_by_service_at'], zone)}:"
    capital = found.get("capital")
    if capital is not None:
        lines.append(f"La cartera vale {money(Decimal(capital['managed']), currency)}.")
    held = [p for p in found["positions"] if Decimal(p["held"]) != 0]
    for position in held:
        value = position["value"]
        worth = "sin precio" if value is None else money(Decimal(value), currency)
        lines.append(f"• {position['symbol']}: {units(Decimal(position['held']))} ({worth})")
    if not held:
        lines.append("Ahora mismo no tiene nada en la reserva.")
    waiting = [
        p["symbol"]
        for p in found["positions"]
        if p["conid"] is not None and Decimal(p["held"]) == 0 and Decimal(p["target_value"]) > 0
    ]
    if waiting:
        lines.append(f"Quiere comprar: {listed(waiting)}.")
    if found.get("blocked"):
        lines.append("La reserva se queda como está por ahora.")
    return "\n".join(lines)


def intents(found: dict[str, Any], pairs: Sequence[CurrencyPair]) -> str:
    if not found["count"]:
        return "No hay órdenes abiertas."
    lines = [f"Órdenes abiertas: {found['count']}"]
    for intent in found["intents"]:
        names = Names({intent["conid"]: intent["symbol"]}.get, pairs)
        quantity, cash = (
            None if intent[key] is None else Decimal(intent[key])
            for key in ("quantity", "cash_quantity")
        )
        order = names.trade(
            intent["conid"],
            OrderSide(intent["side"]),
            role=IntentRole(intent["role"]),
            quantity=quantity,
            cash=cash,
        )
        lines.append(f"• {sentence(order)}: {_STATES[IntentState(intent['state'])]}")
    return "\n".join(lines)


def theses(found: dict[str, Any]) -> str:
    if not found["open"]:
        return "No hay ideas abiertas."
    lines = [f"Ideas abiertas: {len(found['open'])}"]
    lines += [
        f"• {thesis['ref']} {thesis['symbol']}: objetivo {units(Decimal(str(thesis['target'])))}, "
        f"se abandona en {units(Decimal(str(thesis['invalidation'])))}, hasta el "
        f"{_day(thesis['horizon'])}"
        for thesis in found["open"]
    ]
    return "\n".join(lines)


def question(
    asked: OwnerQuestion,
    reservation: WithdrawalReservation | None,
    *,
    currency: str,
    zone: ZoneInfo,
) -> str:
    """A question with its options, how to answer it and what happens without an answer."""
    return (
        f"Pregunta Q{asked.question_id}\n"
        f"{brief.question(asked, reservation, currency=currency)}\n"
        f"Contesta antes del {moment(asked.deadline, zone)}, por ejemplo: "
        f"/answer Q{asked.question_id} {asked.default}\n"
        f"Si no contestas, se aplica «{brief.default_option(asked, reservation)}»."
    )


def settings(found: dict[str, Any]) -> str:
    lines = ["Tus ajustes:"]
    lines += [f"• {setting['key']}: {setting['value']}" for setting in found["owner_settings"]]
    lines.append("Los que puedes cambiar desde aquí con /set:")
    for rule in found["remote_changeable"]:
        if "tighter" in rule:
            how = "solo bajar" if rule["tighter"] == "lower" else "solo subir"
        else:
            how = f"entre {rule['min']} y {rule['max']}"
        lines.append(f"• {rule['key']}: {rule['value']} ({how})")
    if not found["service_runs_on_these"]:
        lines.append("El bot todavía usa los de antes: los nuevos valen desde su próxima revisión.")
    return "\n".join(lines)
