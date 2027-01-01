"""The bot's reports as the owner reads them: a decision cycle, the day, the week or the month, the
bot's questions and the off-hours alarm's falls, short and in Spanish.

Each one stands beside its English original (``reporting/summary.py``, ``reporting/digest.py``,
``reporting/scoreboard.py``), which the record keeps in full: these say what was done with the
money, what needs a look and what waits for the owner, and leave the reasons to the record.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Final
from zoneinfo import ZoneInfo

from ..capital.allocation import THESIS_BOOK
from ..capital.idle import IdleCash, IdleReason
from ..decision.breakers import UNREADABLE, BreakerReport
from ..domain.capital import (
    OptionEffect,
    OwnerQuestion,
    QuestionKind,
    QuestionOption,
    WithdrawalReservation,
)
from ..domain.orders import ExecutionMode, Fill, IntentRole, OrderSide, ReconcileStatus
from ..research.decide import Outcome
from ..store.market_alarm import INDEX, MarketFall
from .alerts import Severity
from .digest import FAILED_RUNS, Digest
from .names import Names, changed, layer
from .record import Told
from .scoreboard import ReportInputs
from .spanish import counted, day, listed, moment, money, percent, portion, sentence, units
from .summary import QUIET_ACTIONS, CycleSummary
from .wording import headline, told

ONE = Decimal(1)
ZERO = Decimal(0)

#: Where the orders of each mode go.
MODES: Final[Mapping[ExecutionMode, str]] = {
    ExecutionMode.SHADOW: "Modo simulado: no se envía nada a IBKR.",
    ExecutionMode.PAPER: "Modo de prueba: órdenes en IBKR con dinero ficticio.",
    ExecutionMode.LIVE_SMALL: "Dinero real, con un límite pequeño.",
    ExecutionMode.LIVE: "Dinero real.",
}
_MODE_NAMES: Final[Mapping[ExecutionMode, str]] = {
    ExecutionMode.SHADOW: "modo simulado",
    ExecutionMode.PAPER: "modo de prueba",
    ExecutionMode.LIVE_SMALL: "dinero real con límite",
    ExecutionMode.LIVE: "dinero real",
}
#: The shipped cycles (``runtime.cycles``) as the owner knows them; another keeps its name.
_CYCLES: Final[Mapping[str, str]] = {
    "asia": "Asia",
    "europe": "Europa",
    "us": "EE. UU.",
    "us_late": "EE. UU. (última hora)",
}
#: What the executor did with an order, or how its placement ended, counted in the cycle's
#: message.
STEPS: Final[Mapping[str, str]] = {
    "placed": "Órdenes enviadas a IBKR",
    "shadow fill": "Órdenes cumplidas en simulado",
    "shadow, unfilled": "Órdenes simuladas sin cumplir",
    "not placed": "Órdenes que no se han podido enviar",
    "not_sent": "Órdenes que no se han podido enviar",
    "already_placed": "Órdenes que ya estaban en IBKR",
    "duplicate": "Órdenes que ya estaban en IBKR",
    "rejected": "Órdenes rechazadas",
    "declined": "Órdenes paradas por un aviso de IBKR",
    "unknown": "Órdenes sin respuesta clara de IBKR",
    "not simulated": "Órdenes que no se han podido simular",
    "repriced": "Órdenes con el precio ajustado",
    "repriced in shadow": "Órdenes simuladas con el precio ajustado",
    "retried": "Órdenes que se vuelven a intentar",
    "not retried": "Órdenes que no se vuelven a intentar",
    "recalled": "Ventas que no llegaron a IBKR: se vuelven a intentar",
    "expired": "Órdenes caducadas",
    "cancelled": "Órdenes canceladas",
    "cancelled in shadow": "Órdenes simuladas canceladas",
    "cancel failed": "Órdenes que no se han podido cancelar",
    "frozen": "Órdenes retenidas por el freno",
}
_OTHER_STEPS: Final = "Otros movimientos de órdenes"
#: How a currency conversion ended.
_CONVERSIONS: Final[Mapping[str, str]] = {"filled": "hecho", "working": "en marcha"}
#: The shipped references (``scoreboard.references``) as the owner knows them.
_REFERENCES: Final[Mapping[str, str]] = {
    "global equity": "la bolsa mundial",
    "global 60/40": "60 % bolsa y 40 % bonos",
}
#: Open alerts the digest already says in its own lines.
_SAID_ELSEWHERE: Final = frozenset(
    {
        "breaker.frozen",
        "breaker.unreadable",
        "order.reconciliation_drift",
        "service.cycle_failed",
        "service.venue_blocked",
    }
)
#: What each part of the book's idle cash waits for.
_IDLE: Final[Mapping[IdleReason, str]] = {
    IdleReason.WITHDRAWAL: "para tus retiradas",
    IdleReason.DEPOSIT: "de un ingreso que entra por partes",
    IdleReason.BUYS: "para compras en marcha",
    IdleReason.CAPS: "para compras que se hacen por partes",
    IdleReason.IDEAS: "para ideas aprobadas",
    IdleReason.FLOOR: "para comisiones",
    IdleReason.FROZEN: "a la espera de que se pueda volver a comprar",
    IdleReason.REMAINDER: "que no llegan para otra compra",
}
#: What a reconciliation that is not green means for the owner.
_NOT_GREEN: Final[Mapping[ReconcileStatus, str]] = {
    ReconcileStatus.INCOMPLETE: "IBKR no ha dado los datos completos: no compra nada nuevo.",
    ReconcileStatus.DRIFT: "La cuenta y las notas del bot no cuadran: no compra nada nuevo.",
}
#: Decimals of the average price of an order filled in parts.
_PRICE_DIGITS: Final = 4
#: The most falls one message lists.
_FALL_ROWS: Final = 5
_NOTHING_TO_DO: Final = "No tienes que hacer nada."


def cycle_name(name: str) -> str:
    return _CYCLES.get(name, name)


def reconciled(status: ReconcileStatus) -> str | None:
    """What a reconciliation that is not green means for the owner; ``None`` for a green one."""
    return _NOT_GREEN.get(status)


def _trades(buys: int, sells: int) -> str:
    counts = [
        counted(count, one, many)
        for count, one, many in ((buys, "compra", "compras"), (sells, "venta", "ventas"))
        if count
    ]
    return listed(counts)


def cycle(summary: CycleSummary, *, names: Names, currency: str) -> Told:
    """What one decision cycle did."""
    trades = [i for i in summary.made if i.role is not IntentRole.CONVERSION]
    buys = sum(1 for intent in trades if intent.side is OrderSide.BUY)
    what = _trades(buys, len(trades) - buys) or "sin órdenes nuevas"
    failed = bool(summary.errors) or summary.status != "ok"
    title = f"Revisión de {cycle_name(summary.name)}: {what}" + (", con errores" if failed else "")
    values = (
        {}
        if summary.plan is None
        else {d.conid: d.notional for d in summary.plan.trades if d.conid is not None}
    )
    lines = []
    for intent in trades:
        value = values.get(intent.conid)
        about = "" if value is None else f", unos {money(value, currency, places=0)}"
        lines.append(f"• {sentence(names.order(intent))}{about}")
    report = summary.report
    if report is not None:
        done = Counter(
            STEPS.get(step.action, _OTHER_STEPS)
            for step in report.steps
            if step.action not in QUIET_ACTIONS
        )
        lines += [f"• {name}: {count}" for name, count in done.items()]
        lines += [
            f"• Cambio de moneda a {conversion.currency}: "
            f"{_CONVERSIONS.get(conversion.status, 'no se ha podido')}"
            for conversion in report.conversions
        ]
        if report.reconcile is not None:
            lines += filter(None, [reconciled(report.reconcile.status)])
    if summary.plan is not None and summary.plan.blocked is not None:
        lines.append("La reserva se queda como está por ahora.")
    if failed:
        lines.append("Algo ha fallado. El detalle está en el registro que lee Claude.")
    lines += ["", MODES[summary.mode]]
    return Told(title, "\n".join(lines).strip())


# ── the off-hours alarm ──


def market_falls(falls: Sequence[MarketFall], *, zone: ZoneInfo) -> Told:
    """The sharp falls the alarm confirmed since its last message, in one."""
    market = [fall for fall in falls if fall.kind == INDEX]
    shown = _first([_fallen(fall) for fall in (*market, *_holdings(falls))], _FALL_ROWS)
    if market:
        until = moment(max(fall.until for fall in market), zone)
        return told(
            Severity.CRITICAL,
            "Caída fuerte de la bolsa: compras paradas",
            "\n".join(
                [
                    *shown,
                    f"El bot no compra nada nuevo hasta el {until} y cancela las compras que "
                    "esperaban. Luego sigue solo.",
                ]
            ),
            money="No. La alarma no vende nada.",
            act="No hace falta. Si quieres vender algo, o que vuelva a comprar antes, díselo a "
            "Claude.",
        )
    until = moment(max(fall.until for fall in falls), zone)
    return told(
        Severity.WARNING,
        f"Caída fuerte de {listed([fall.name for fall in falls][:_FALL_ROWS])}",
        "\n".join(
            [
                *shown,
                f"Hasta el {until}, el bot no compra más de lo que ha caído. Puede ser una mala "
                "noticia, pero también un dividendo grande o un cambio en el número de acciones.",
            ]
        ),
        money="No. La alarma no vende nada.",
        act="Míralo. Vender es decisión tuya: si quieres hacerlo, díselo a Claude.",
    )


def _holdings(falls: Sequence[MarketFall]) -> list[MarketFall]:
    return [fall for fall in falls if fall.kind != INDEX]


def _fallen(fall: MarketFall) -> str:
    return f"{fall.name}: ha caído un {portion(fall.fall)} o más desde su último cierre."


def _held(report: BreakerReport | None, zone: ZoneInfo) -> list[str]:
    """What the alarm holds now."""
    if report is None or report.alarm is None:
        return []
    lines = []
    hold = report.alarm
    if hold.market:
        until = moment(max(fall.until for fall in hold.market), zone)
        names = listed([fall.name for fall in hold.market])
        lines.append(f"Caída fuerte de {names}: no compra nada nuevo hasta el {until}.")
    elif hold.suspected:
        names = listed([reading.name for reading in hold.suspected])
        lines.append(f"Posible caída fuerte de {names}, sin confirmar: las compras esperan.")
    lines += [
        f"Caída fuerte de {fall.name}: no compra más hasta el {moment(fall.until, zone)}."
        for fall in _holdings(hold.falls)
    ]
    return lines


# ── the day ──


def digest(
    found: Digest,
    *,
    rows: int,
    currency: str,
    zone: ZoneInfo,
    names: Names,
    venues: Mapping[str, str],
) -> Told:
    """The day: what the bot is worth, what it traded, and what needs a look."""
    look = _to_look_at(found, zone=zone, venues=venues)
    state = counted(len(look), "cosa que mirar", "cosas que mirar") if look else "todo en orden"
    lines = [*_worth(found, currency), *_traded(found, rows, names), *_ideas(found)]
    lines += _withdrawals(found, currency)
    lines.append("")
    if look:
        lines += ["Qué mirar:", *_first(look, rows)]
    else:
        lines.append(_NOTHING_TO_DO)
    if found.mode is not None:
        lines += ["", MODES[found.mode]]
    return Told(f"Resumen del {day(found.day)}: {state}", "\n".join(lines))


def _first(items: Sequence[str], rows: int) -> list[str]:
    more = len(items) - rows
    return [f"• {item}" for item in items[:rows]] + ([f"• Y {more} más"] if more > 0 else [])


def _worth(found: Digest, currency: str) -> list[str]:
    lines = []
    hunt = found.hunt
    if found.plan is not None and found.plan.capital is not None:
        year = "" if hunt is None or hunt.year is None else f" ({percent(hunt.year)} este año)"
        lines.append(
            f"La cartera del bot vale {money(found.plan.capital.managed, currency)}{year}."
        )
    else:
        lines.append("No se ha podido saber cuánto vale la cartera del bot.")
        if found.nav is not None:
            whole = money(found.nav.nav_base, found.nav.currency)
            lines.append(f"La cuenta entera de IBKR vale {whole}.")
    if hunt is not None and hunt.in_reserve is not None:
        lines.append(
            f"En ideas: {money(hunt.in_theses, currency)}. En la reserva: "
            f"{money(hunt.in_reserve, currency)}."
        )
    if found.plan is not None and found.plan.idle is not None:
        lines += _idle(found.plan.idle, currency)
    return lines


def _idle(idle: IdleCash, currency: str) -> list[str]:
    """How much cash earns nothing and what it waits for, in whole units of the currency."""
    parts = [
        f"{money(amount, currency, places=0)} {_IDLE[reason]}"
        for reason, amount in idle.parts
        if round(amount) > ZERO
    ]
    if not parts:
        return []
    return [f"En efectivo: {money(idle.total, currency, places=0)} ({listed(parts)})."]


def _traded(found: Digest, rows: int, names: Names) -> list[str]:
    """The day's executions, those of one order together, and how many were not the bot's."""
    orders: dict[tuple[str, int, OrderSide], list[Fill]] = {}
    for fill in found.fills:
        orders.setdefault((fill.coid or fill.execution_id, fill.conid, fill.side), []).append(fill)
    trades, changes, buys = [], [], 0
    for (_, conid, side), fills in orders.items():
        leg = names.conversion(conid, side)
        simulated = " (simulada)" if fills[0].simulated else ""
        if leg is not None:
            changes.append(sentence(changed(leg, leg.spent(fills))) + simulated)
            continue
        buys += side is OrderSide.BUY
        size = sum((fill.quantity for fill in fills), ZERO)
        price = sum((fill.quantity * fill.price for fill in fills), ZERO) / size
        what = "Compra" if side is OrderSide.BUY else "Venta"
        what += f" de {units(size)} {names.security(conid)}"
        trades.append(f"{what} a {units(round(price, _PRICE_DIGITS))}{simulated}")
    done = (
        f"Hoy: {_trades(buys, len(trades) - buys)}."
        if trades
        else "Hoy no ha comprado ni vendido nada."
    )
    foreign = found.foreign_fills
    others = [f"Operaciones de la cuenta que no son del bot: {foreign}."] if foreign else []
    return [done, *_first([*trades, *changes], rows), *others]


def _ideas(found: Digest) -> list[str]:
    lines = []
    if found.theses is not None and found.theses.decisions:
        names = [decision.thesis.instrument.symbol for decision in found.theses.decisions]
        lines.append(f"Ideas abiertas: {listed(names)}.")
    if found.ended:
        names = [thesis.instrument.symbol for thesis, _ in found.ended]
        lines.append(f"Ideas terminadas hoy: {listed(names)}.")
    return lines


def _withdrawals(found: Digest, currency: str) -> list[str]:
    if found.reservations is None:
        return []
    return [
        f"{sentence(withdrawal(line.reservation))}: "
        + (
            f"faltan {money(line.shortfall, currency)}."
            if line.shortfall > ZERO
            else "el dinero estará a tiempo."
        )
        for line in found.reservations.lines
    ]


def _brakes(report: BreakerReport | None) -> list[str]:
    if report is None:
        return []
    if report.hard.tripped or report.rolling.tripped:
        return ["El freno por pérdidas está puesto: no compra nada nuevo."]
    if report.breaker_refusal is not None:
        return ["Compras paradas: falta un valor reciente de la cartera."]
    if report.brake is not None and report.brake.status == UNREADABLE:
        return ["No entra en ideas nuevas: falta un precio reciente de las que tiene."]
    if report.entry_size <= ZERO:
        return [
            "Por lo que han perdido las ideas, no entra en ninguna nueva hasta que se recuperen o "
            "quites el freno."
        ]
    if report.entry_size < ONE:
        return ["Por lo que han perdido las ideas, entra en las nuevas con menos dinero."]
    return []


def _to_look_at(found: Digest, *, zone: ZoneInfo, venues: Mapping[str, str]) -> list[str]:
    items = []
    if found.kill_on:
        items.append("El freno de emergencia está puesto: no compra nada nuevo.")
    items += [*_brakes(found.breakers), *_held(found.breakers, zone)]
    if found.reconcile is not None:
        items += filter(None, [reconciled(found.reconcile.status)])
    items += [
        f"Pregunta Q{question.question_id}: contesta antes del {moment(question.deadline, zone)}."
        for question in found.questions
    ]
    items += [
        f"Dinero sin explicar: {money(event.amount, event.currency, signed=True)}. Dile a Claude "
        "qué fue."
        for event in found.cash_events
    ]
    failed = sum(1 for run in found.runs if run.status in FAILED_RUNS)
    if failed:
        items.append(f"{sentence(counted(failed, 'tarea', 'tareas'))} del bot con errores hoy.")
    blocked = [venues.get(line.venue, line.venue) for line in found.venues if line.blocked]
    if blocked:
        items.append(f"No opera por ahora en: {', '.join(blocked)}.")
    titles = Counter(
        headline(kind) or "Otro aviso sin resolver"
        for kind in found.alerts.values()
        if kind not in _SAID_ELSEWHERE
    )
    items += [f"{title}." if n == 1 else f"{title} ({n})." for title, n in titles.items()]
    if found.problems:
        items.append("Algún dato del día no se ha podido leer.")
    return items


# ── the week and the month ──


def scoreboard(inputs: ReportInputs, *, kind: str) -> Told:
    """The week or the month: the book the bot manages beside the references over the same days,
    and what passed its exam. The whole account is not its result: on a capped book it holds money
    the bot does not manage (DECISIONS D230)."""
    book = inputs.performance.book(inputs.mode)
    growth = None if book is None else book.growth.growth
    lines = [
        "La cartera del bot: todavía sin datos suficientes."
        if growth is None
        else f"La cartera del bot: {percent(growth)}."
    ]
    compared = [
        f"{_REFERENCES.get(series.name, series.name)}, {percent(series.growth)}"
        for series in (() if book is None else book.references)
        if series.growth is not None
    ]
    if compared:
        lines.append(f"Para comparar: {'; '.join(compared)}.")
    lines.append(_exams(inputs))
    verdict = inputs.promotion
    if verdict is not None:
        missing = sum(1 for criterion in verdict.criteria if criterion.passed is not True)
        lines.append(
            f"Siguiente paso, {_MODE_NAMES[verdict.target]}: "
            + ("ya cumple todo." if verdict.passed else f"todavía no (le falta: {missing}).")
        )
    if inputs.analyst is not None:
        short = sum(1 for criterion in inputs.analyst.criteria if criterion.passed is not True)
        lines.append(
            "Ideas de la IA con dinero real: "
            + ("ya cumplen todo." if not short else f"todavía no (les falta: {short}).")
        )
    breaches = sum(1 for look in inputs.looks if look.breached)
    if breaches:
        lines.append(f"Resultados que se alejan de lo esperado: {breaches}.")
    for event in inputs.allocation:
        share, ceiling = event.share, inputs.thesis_live_share
        if event.layer == THESIS_BOOK and ceiling is not None:
            share = min(share, ceiling)
        lines.append(
            f"Con dinero real, {layer(event.layer)} puede usar ahora el {portion(share)} del total."
        )
    period = "del mes" if kind == "monthly" else "de la semana"
    return Told(f"Resumen {period} hasta el {day(inputs.as_of)}", "\n".join(lines))


def _exams(inputs: ReportInputs) -> str:
    if inputs.grades is None:
        return "Hoy no se ha podido poner nota a las partes del bot."
    outcomes = Counter(
        None if record.decision is None else record.decision.outcome
        for record in inputs.grades.records.values()
    )
    passed, failed = outcomes[Outcome.SUFFICIENT], outcomes[Outcome.INSUFFICIENT]
    waiting = outcomes.total() - passed - failed
    return (
        f"Exámenes de las partes del bot: {counted(passed, 'aprobado', 'aprobados')}, "
        f"{counted(failed, 'suspenso', 'suspensos')} y {waiting} sin datos suficientes."
    )


def dashboard(on: date) -> str:
    """The caption of the day's dashboard."""
    return f"Panel del {day(on)}"


# ── the bot's questions ──


def withdrawal(reservation: WithdrawalReservation) -> str:
    return (
        f"retirada de {money(reservation.amount, reservation.currency)} para el "
        f"{day(reservation.due_date)}"
    )


def option(choice: QuestionOption, reservation: WithdrawalReservation | None) -> str:
    """What an option does, without its cost."""
    match choice.effect:
        case OptionEffect.POSTPONE if choice.due_date is not None:
            return f"cobrar el {day(choice.due_date)}"
        case OptionEffect.REDUCE if choice.amount is not None:
            currency = "" if reservation is None else reservation.currency
            return f"cobrar solo {money(choice.amount, currency).strip()} en la fecha prevista"
        case OptionEffect.AFTER_YEAR_END if choice.not_before is not None:
            return (
                f"vender a partir del {day(choice.not_before)}, para pagar el impuesto un año "
                "más tarde"
            )
        case _:
            return "vender lo que haga falta y cobrar en la fecha prevista"


def default_option(question: OwnerQuestion, reservation: WithdrawalReservation | None) -> str:
    """What happens without an answer."""
    return option(next(o for o in question.options if o.key == question.default), reservation)


def question(
    asked: OwnerQuestion,
    reservation: WithdrawalReservation | None,
    *,
    currency: str,
    names: Sequence[str] = (),
) -> str:
    """Why the bot asks, and the options with their costs in ``currency``; ``names`` are the
    securities it would sell."""
    which = "una retirada" if reservation is None else f"la {withdrawal(reservation)}"
    sold = listed(list(names)) or "algo"
    why = (
        f"Para {which}, el bot venderá {sold} en los últimos días posibles porque espera que suba. "
        "¿Prefieres cobrar más tarde?"
        if asked.kind is QuestionKind.LATER_DATE
        else f"Para {which}, el bot tendría que vender {sold} antes de lo que le conviene."
    )
    lines = [why]
    for choice in asked.options:
        costs = [
            f"{name} {money(cost, currency)}"
            for name, cost in (
                ("impuestos", choice.tax_cost),
                ("coste estimado", choice.strategy_cost),
            )
            if cost is not None
        ]
        cost = f" ({', '.join(costs)})" if costs else ""
        lines.append(f"• {choice.key}: {option(choice, reservation)}{cost}")
    return "\n".join(lines)
