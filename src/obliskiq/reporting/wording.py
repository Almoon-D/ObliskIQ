"""What an alert says to its reader: the owner's words, in Spanish.

An alert is raised with its kind and an English line that names conids, conditions and commands.
That line is what the record keeps (``reporting/record.py``) and what the owner reads when
``reporting.language`` is ``en``. In ``es`` the owner reads :data:`SPANISH` instead: what happened,
the order or the security it is about, whether money moved and whether anything waits for them,
short and without the technical line.

Wording only: which alerts exist, how severe they are and when they are sent is decided where they
are raised (``reporting/alerts.py``). An alert with no words here, or without a fact its words
name, is sent as it was raised: an alert is never lost to its wording.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final
from zoneinfo import ZoneInfo

from ..logging_setup import get_logger
from .alerts import BADGE, Alert, Severity
from .record import Told
from .spanish import shown

log = get_logger("reporting.wording")


@dataclass(frozen=True, slots=True)
class Words:
    """An alert's title and its three answers; ``{name}`` is one of the alert's facts."""

    title: str
    happened: str
    money: str
    act: str


_NO: Final = "No."
_ASK: Final = "pásale este mensaje a Claude"
_STOPS_STAY: Final = "No. Las protecciones siguen puestas en IBKR."
_VENUE_ACT: Final = f"No. Vuelve a operar ahí solo. Si mañana sigue igual, {_ASK}."

#: The owner's words by alert kind, or by ``kind:case`` where one kind covers situations that ask
#: different things of them.
SPANISH: Final[Mapping[str, Words]] = {
    # ── the connection to IBKR ──
    "session.session_lost": Words(
        "Se ha cortado la conexión con IBKR",
        "Suele ser el reinicio diario de IBKR. El bot vuelve a entrar solo.",
        _STOPS_STAY,
        "No. Si no lo consigue, te avisa.",
    ),
    "session.reauthentication_failed": Words(
        "El bot no consigue entrar en IBKR",
        "Mientras dure, ni compra ni vende. Lo sigue intentando solo.",
        _STOPS_STAY,
        "Todavía no. Si en un par de horas no te avisa de que ha vuelto, mira si el programa "
        "de IBKR (Gateway) está abierto y reinicia el bot.",
    ),
    "session.competing_session": Words(
        "Alguien ha entrado en IBKR con el usuario del bot",
        "IBKR solo deja una sesión por usuario, y esa ha echado al bot.",
        _NO,
        "Si has sido tú, para el bot mientras lo uses. Si no, cambia la contraseña de IBKR.",
    ),
    "session.reauthenticated": Words(
        "Conexión con IBKR recuperada",
        "El bot vuelve a trabajar con normalidad.",
        _NO,
        _NO,
    ),
    # ── markets ──
    "service.venue_blocked": Words(
        "{venue}: el bot no opera ahí por ahora",
        "No puede confirmar que el mercado esté abierto con normalidad.",
        _STOPS_STAY,
        _VENUE_ACT,
    ),
    "service.venue_blocked:incident_overlap": Words(
        "{venue}: mercado parado por una incidencia",
        "Hay un cierre extraordinario o una suspensión. El bot no envía órdenes allí mientras "
        "dure.",
        _STOPS_STAY,
        "No. Vuelve a operar ahí solo cuando acabe.",
    ),
    "service.venue_blocked:calendar_not_covered": Words(
        "{venue}: falta el horario de hoy",
        "Sin horario, el bot da el mercado por cerrado.",
        _STOPS_STAY,
        _VENUE_ACT,
    ),
    "service.venue_blocked:incident_file_invalid": Words(
        "{venue}: hay un error en tu archivo de incidencias",
        "El archivo donde apuntas a mano los cierres de mercado no se puede leer. Hasta que "
        "se corrija, el bot no opera ahí.",
        _STOPS_STAY,
        f"Sí: corrige ese archivo o {_ASK}.",
    ),
    "service.venue_blocked:source_disagreement": Words(
        "{venue}: horarios que no coinciden",
        "IBKR y el bot tienen horarios distintos. Por prudencia, no opera ahí.",
        _STOPS_STAY,
        _VENUE_ACT,
    ),
    "calendar.disagreement": Words(
        "{venue}: IBKR da otro horario",
        "No coincide con el del bot para el {day}.",
        _NO,
        "No. El bot sigue su calendario y solo frena lo que depende de la fecha exacta, como "
        "las opciones.",
    ),
    "halts.feed_failing": Words(
        "No se puede leer la lista de acciones suspendidas",
        "La página de EE. UU. no responde. El bot usa la última lista que leyó.",
        _NO,
        "No. Lo reintenta solo.",
    ),
    "market_alarm.blind": Words(
        "Alarma de caídas: sin precios de la bolsa",
        "Desde el {since} no llega un precio fiable de los índices que vigila. Si hay una caída "
        "fuerte, la alarma no la verá.",
        _NO,
        f"No. Lo sigue intentando sola. Si mañana sigue igual, {_ASK}.",
    ),
    # ── the shares themselves ──
    "shares.split": Words(
        "Una acción se ha dividido (split)",
        "Ahora hay {new} acciones por cada {old} de antes, y cada una vale menos en la misma "
        "medida. El bot ya ha pasado a las acciones nuevas sus compras, sus niveles y sus "
        "protecciones.",
        "No. En total vale lo mismo.",
        _NO,
    ),
    "shares.split:reverse": Words(
        "Una acción se ha agrupado (split inverso)",
        "Ahora hay {new} por cada {old} de antes, y cada una vale más en la misma medida. El bot "
        "ya ha pasado a las acciones nuevas sus compras, sus niveles y sus protecciones.",
        "No. En total vale lo mismo. Si sobra un trozo de acción, IBKR suele pagarlo en dinero.",
        _NO,
    ),
    "shares.doubt": Words(
        "Un precio ha dado un salto y puede ser un split",
        "Hasta saber si la acción se ha dividido o si el cambio es de verdad, el bot no compra ni "
        "vende ese valor.",
        _NO,
        "No. Lo resuelve solo, como tarde tras el cierre de esa bolsa.",
    ),
    "shares.doubt:unexplained": Words(
        "IBKR ha rehecho los precios pasados de un valor",
        "No encaja con un split: puede ser una fusión, o que la empresa haya separado una parte. "
        "Hasta saberlo, el bot no compra ni vende ese valor.",
        _NO,
        f"Sí, hoy si puedes: {_ASK}. Él mira qué ha pasado y se lo dice al bot.",
    ),
    "shares.ended": Words(
        "Un valor del libro simulado ya no existe",
        "IBKR ha retirado ese contrato, por una fusión o un cambio de empresa, o la opción ha "
        "caducado. El bot lo ha dado por vendido al último precio que tuvo.",
        "No. Es el libro simulado: no hay dinero real.",
        _NO,
    ),
    # ── orders ──
    "order.warning_declined": Words(
        "Orden parada por un aviso de IBKR",
        "IBKR pedía confirmar algo que el bot no puede aceptar por su cuenta. Si era un "
        "cambio en una orden ya puesta, esta queda como estaba.",
        _NO,
        f"No es urgente. Si se repite con el mismo valor, {_ASK}.",
    ),
    "order.warning_declined:late_quote": Words(
        "Orden parada: el precio llegaba con retraso",
        "El bot no opera sin el precio en directo. Si era un cambio en una orden ya puesta, "
        "esta queda como estaba.",
        _NO,
        "No. Si pasa siempre con el mismo valor, falta contratar en IBKR sus precios en directo.",
    ),
    "order.warning_declined:unverified": Words(
        "Una orden rechazada podría seguir en IBKR",
        "El bot la rechazó, pero no ha podido comprobar que quedara anulada.",
        "Puede que sí, si la orden seguía viva.",
        "Sí: mira en IBKR las órdenes abiertas. El bot también la busca.",
    ),
    "order.outcome_unknown": Words(
        "IBKR no ha dicho qué ha pasado con una orden",
        "El bot envió una orden, o un cambio en una, y la respuesta no quedó clara.",
        "Puede que sí: la orden puede estar puesta.",
        "No. El bot la busca y nunca la envía dos veces. Si te llega otro aviso sobre ella, "
        "mírala en IBKR.",
    ),
    "order.duplicate_coid": Words(
        "IBKR ya tenía esa orden",
        "El bot la repitió, e IBKR no aceptó la copia.",
        "No por la copia. La original puede haberse ejecutado.",
        "No. El bot sigue la original.",
    ),
    "order.option_close_blocked": Words(
        "No se ha podido vender una opción",
        "Su precio llegaba con retraso. Si vence con valor, IBKR puede ejercerla y comprar o "
        "vender las acciones.",
        "No. La opción sigue en la cuenta.",
        "Solo si vence en pocos días: véndela tú en IBKR. Si no, el bot lo vuelve a intentar.",
    ),
    "order.conversion_failed": Words(
        "No se ha podido cambiar moneda",
        "Si era para pagar una compra, esa compra tampoco se ha enviado.",
        "No, o solo una parte.",
        "No. El bot lo vuelve a intentar solo.",
    ),
    "order.resume_unresolved": Words(
        "Una orden a medias no aparece en IBKR",
        "Al arrancar, el bot no ha podido saber cómo quedó.",
        "Puede que sí, si llegó a ejecutarse.",
        f"Sí: mira en IBKR si está puesta o ejecutada, y {_ASK}.",
    ),
    # ── protective stops ──
    "order.stop_missing": Words(
        "Una posición está sin protección completa",
        "Le falta su orden de protección, o no la cubre entera, y el bot no ha podido arreglarlo.",
        "No. Pero si el precio cae, puede que nada la venda sola.",
        f"Vigílala. El bot lo reintenta cada pocos minutos. Si mañana sigue igual, {_ASK}.",
    ),
    "order.stop_missing:repaired": Words(
        "Protección repuesta",
        "A una posición le faltaba protección. El bot ya la ha puesto.",
        _NO,
        _NO,
    ),
    "order.stop_missing:unverified": Words(
        "No se han podido comprobar las protecciones",
        "IBKR no ha dado los datos.",
        "No. Las que estaban puestas siguen en IBKR.",
        "No. El bot lo reintenta en unos minutos.",
    ),
    "order.stop_missing:beyond": Words(
        "Una protección cubre más de lo que tienes",
        "Vendería más de lo que hay en la posición, y el bot no ha podido reducirla.",
        "No, mientras el precio no llegue a esa protección.",
        f"Sí: {_ASK} hoy mismo. El bot también lo reintenta.",
    ),
    "order.restore_failed": Words(
        "Una posición se ha quedado sin su protección",
        "El bot la quitó para vender, la venta no se completó y no ha podido volver a ponerla.",
        "Como mucho, una parte de esa venta.",
        f"Sí: vigila esa posición y {_ASK} hoy mismo. El bot también lo reintenta.",
    ),
    "order.stop_gapped": Words(
        "La protección ha saltado, pero no se ha vendido",
        "El precio cayó de golpe y nadie compra al mínimo fijado.",
        "Todavía no: la posición sigue en la cuenta.",
        "Sí, decide tú: esperar a que suba, o venderla más barata en IBKR.",
    ),
    "order.stop_gapped:spent": Words(
        "La protección ha saltado, pero no se ha vendido",
        "El precio cayó de golpe por debajo del mínimo fijado, y bajarlo un poco no ha bastado.",
        "Todavía no: la posición sigue en la cuenta.",
        "No. Si sigue tan abajo en la próxima revisión del día, el bot la vende.",
    ),
    # ── the account against the bot's records ──
    "order.reconciliation_drift": Words(
        "La cuenta y las notas del bot no cuadran",
        "Hasta que cuadren no compra nada nuevo. Las ventas y las protecciones siguen.",
        "El bot no ha movido nada por esto.",
        f"Sí: {_ASK}. Si has operado tú a mano, díselo también.",
    ),
    "order.reconciliation_drift:incomplete": Words(
        "IBKR no ha dado los datos completos",
        "El bot no ha podido comparar la cuenta con sus notas. Hasta entonces no compra nada "
        "nuevo.",
        _NO,
        "No. Lo reintenta cada pocos minutos.",
    ),
    "order.reconciliation_drift:cash": Words(
        "Ha entrado o salido dinero sin explicar",
        "Puede ser un interés, un dividendo, una comisión, o un ingreso o una "
        "retirada tuya. Hasta saberlo, el bot no compra nada nuevo.",
        "Sí, ha cambiado el saldo, pero no por una orden del bot.",
        "Sí: dile a Claude qué fue y si ese dinero es de la cartera del bot. Él lo apunta.",
    ),
    "order.book_cash_negative": Words(
        "El bot ha gastado más dinero del suyo",
        "Ha pasado de la parte de la cuenta que le toca. No compra nada nuevo hasta que una "
        "venta o un ingreso lo compense.",
        "Ahora no: salió en compras anteriores, o cambió la cuenta al corregir un apunte.",
        f"Sí, sin prisa: {_ASK} para revisar los apuntes de dinero.",
    ),
    # ── the brakes ──
    "kill_switch.sweep": Words(
        "Freno de emergencia: órdenes canceladas",
        "El bot ha cancelado en IBKR las compras pendientes ({cancelled}).",
        "No. No se ha vendido nada, y las protecciones siguen.",
        "No. Para quitar el freno, en el ordenador del bot: `uv run obliskiq kill off "
        '--reason "…"`.',
    ),
    "kill_switch.sweep:failed": Words(
        "Freno de emergencia: puede quedar alguna compra",
        "El bot no ha podido leer o cancelar alguna orden en IBKR.",
        "Puede que sí, si una de esas compras se ejecuta.",
        "Sí: cancela en IBKR las compras que queden abiertas.",
    ),
    "order.cancel_failed": Words(
        "Una compra no se ha podido cancelar",
        "El freno por pérdidas está puesto, y esa compra sigue esperando en IBKR.",
        "Todavía no, pero aún puede ejecutarse.",
        "Sí: cancélala en IBKR si sigue abierta. El bot también lo reintenta.",
    ),
    "breaker.hard_tripped": Words(
        "Freno por pérdidas: el bot pasa a modo simulado",
        "La cartera ha caído frente a la bolsa mundial más de lo permitido. El bot deja de "
        "enviar órdenes y solo mantiene las protecciones.",
        "No. No se ha vendido nada.",
        "Sí: mira con Claude qué ha caído. Este freno no se suelta solo: lo quitas tú.",
    ),
    "breaker.frozen": Words(
        "Freno por pérdidas: compras paradas",
        "La cartera ha caído frente a la bolsa mundial más de lo permitido. El bot no compra "
        "nada nuevo y cancela las compras que esperaban.",
        "No. No se ha vendido nada por esto.",
        "Sí: mira con Claude qué ha caído, y si el freno se suelta solo o lo quitas tú.",
    ),
    "breaker.unreadable": Words(
        "Compras paradas: no se sabe cuánto vale la cartera",
        "Falta un valor reciente, por ejemplo porque el bot ha estado apagado.",
        _NO,
        f"No. Suele arreglarse solo al final del día. Si mañana sigue igual, {_ASK}.",
    ),
    # ── your money and your answers ──
    "capital.question": Words(
        "Pregunta {number}: el bot necesita que decidas",
        "{question}",
        "Todavía no.",
        "Sí, antes del {deadline}: dile a Claude qué opción eliges. Si no contestas, se "
        "aplica «{default}».",
    ),
    "capital.question_expired": Words(
        "Pregunta {number}: se acabó el plazo",
        "Como no hubo respuesta, el bot aplica lo previsto: {default}.",
        "Todavía no, pero puede suponer ventas.",
        "Solo si no te parece bien: díselo a Claude.",
    ),
    "capital.reservation_short": Words(
        "No llega el dinero para una retirada",
        "Pediste {amount} para el {due}. Vendiendo todo lo posible a tiempo, faltan {missing}.",
        _NO,
        "Sí: cambia la fecha o la cantidad, o ingresa lo que falta.",
    ),
    # ── the service itself ──
    "service.cycle_failed": Words(
        "Una revisión del bot ha fallado",
        "La de {cycle} no ha terminado bien.",
        "Puede que sí, si alguna orden salió antes del error. En modo simulado, no.",
        "No. Lo intenta otra vez en la siguiente. Si fallan {limit} seguidas, pasa a modo "
        "simulado y te avisa.",
    ),
    "service.heartbeat_failed": Words(
        "Ha fallado una comprobación del bot",
        "Es la que revisa las órdenes y las protecciones cada pocos minutos.",
        "No que se sepa. Las protecciones siguen puestas en IBKR.",
        f"No. Lo reintenta en unos minutos. Si mañana sigue igual, {_ASK}.",
    ),
    "service.fell": Words(
        "El bot se paró solo",
        "La última señal que dio es del {seen}. Nadie lo apagó y el ordenador seguía encendido, o "
        "no hay forma de saber que no. Es un fallo serio: los días sin fallos que pide el dinero "
        "real vuelven a contar desde cero.",
        "No que se sepa. Las protecciones siguieron puestas en IBKR.",
        f"Sí: {_ASK} para encontrar la causa.",
    ),
    "service.fell:hung": Words(
        "El bot se quedó colgado",
        "La última señal que dio es del {seen}, con el ordenador encendido. Es un fallo serio: "
        "los días sin fallos que pide el dinero real vuelven a contar desde cero.",
        "No que se sepa. Las protecciones siguieron puestas en IBKR.",
        f"Sí: {_ASK} para encontrar la causa.",
    ),
    "service.downgraded": Words(
        "El bot ha pasado a modo simulado",
        "Han fallado varias revisiones seguidas. Deja de enviar órdenes y solo mantiene las "
        "protecciones.",
        "No. No se ha vendido nada.",
        f"Sí: {_ASK} para encontrar la causa y volver al modo de antes.",
    ),
    "service.stuck_intent": Words(
        "Una orden lleva demasiado tiempo abierta",
        "Sigue ahí después de su plazo.",
        "Puede que una parte. En modo simulado, no.",
        f"Sí: mira en IBKR si sigue abierta y {_ASK}.",
    ),
    "service.stuck_intent:unanswered": Words(
        "Una orden enviada sigue sin respuesta",
        "IBKR no ha confirmado qué hizo con ella.",
        "Puede que sí: puede estar puesta. En modo simulado, no.",
        f"Sí: mira en IBKR si esa orden existe y {_ASK}.",
    ),
    "service.target_unconfirmed": Words(
        "IBKR no confirma un fondo de la reserva",
        "El bot no ha podido comprobar que {fund} sea el fondo que cree, así que no lo "
        "compra. Usa el siguiente de la lista o deja ese dinero en efectivo.",
        _NO,
        f"Sí, sin prisa: {_ASK}.",
    ),
    "settings.invalid": Words(
        "Tus ajustes nuevos tienen un error",
        "Algo en {file} no es válido. El bot sigue con los ajustes de antes.",
        _NO,
        f"Sí: deshaz el cambio o {_ASK}.",
    ),
    "settings.applied": Words(
        "Ajustes nuevos aplicados",
        "El bot se reinicia con los cambios de {file}.",
        _NO,
        _NO,
    ),
    # ── tax records ──
    "tax.incomplete": Words(
        "Una operación no encaja en las cuentas de impuestos",
        "Falta parte de la historia de un valor (por ejemplo, se vendió algo que el bot no "
        "compró), y sus impuestos no están calculados.",
        _NO,
        "Ahora no. Tenlo en cuenta en la declaración.",
    ),
    "tax.incomplete:several": Words(
        "{count} operaciones no encajan en las cuentas de impuestos",
        "Falta parte de la historia de esos valores (por ejemplo, se vendió algo que el bot no "
        "compró), y sus impuestos no están calculados.",
        _NO,
        "Ahora no. Tenlo en cuenta en la declaración.",
    ),
    "tax.year_changed": Words(
        "Cambian tus impuestos de {year}",
        "El bot ha apuntado algo de ese año que no sabía (un dividendo, intereses o una compra "
        "antigua) y ha rehecho la cuenta.",
        _NO,
        "Solo si ya presentaste la declaración de {year}: revísala con el informe nuevo "
        "(`obliskiq tax report --year {year}`).",
    ),
    "tax.waiting": Words(
        "Las cuentas de impuestos esperan un dato",
        "Falta el cambio de moneda del día de una operación.",
        _NO,
        "No. Se apunta sola cuando llegue.",
    ),
    # ── the record of what works ──
    "scoreboard.active": Words(
        "Una parte del bot aprueba su examen",
        "Sus aciertos ya bastan para que {layer} cuente en las decisiones.",
        _NO,
        _NO,
    ),
    "scoreboard.shadow": Words(
        "Una parte del bot suspende su examen",
        "No ha rendido lo que debía: {layer}. Deja de contar en las decisiones y se sigue "
        "midiendo en simulado.",
        _NO,
        _NO,
    ),
    "scoreboard.freeze": Words(
        "Una parte del bot queda en pausa",
        "Los resultados de {layer} se han alejado demasiado de lo esperado.",
        _NO,
        f"Sí, sin prisa: {_ASK} para buscar la causa.",
    ),
    "scoreboard.unfreeze": Words(
        "Una parte del bot sale de la pausa",
        "Vuelve a contar como antes: {layer}.",
        _NO,
        _NO,
    ),
    "scoreboard.h13": Words(
        "Las ideas de inversión aprueban su examen",
        "Su historial permite dar un paso más ({group}).",
        _NO,
        _NO,
    ),
    "scoreboard.h13:back": Words(
        "Las ideas de inversión suspenden su examen",
        "Su historial no acompaña ({group}), y vuelven a modo simulado.",
        _NO,
        _NO,
    ),
    "scoreboard.allocation": Words(
        "Cambia cuánto dinero puede usar una parte del bot",
        "Con dinero real, {layer} podría usar ahora el {share} del total.",
        "No. Se aplica a las próximas compras y ventas.",
        _NO,
    ),
}

_MONEY: Final = "¿Se ha movido dinero?"
_ACT: Final = "¿Tienes que hacer algo?"
_NOTHING: Final = "No se ha movido dinero y no tienes que hacer nada."


def raised(alert: Alert) -> tuple[str, str]:
    """The alert as its source wrote it: the record's text."""
    return f"ObliskIQ alert: {alert.kind}", alert.message()


def headline(kind: str) -> str | None:
    """The title of an alert of ``kind``, for a list of the open ones; ``None`` when it has none
    or it names a fact (the list does not carry them)."""
    words = SPANISH.get(kind)
    return None if words is None or "{" in words.title else words.title


def told(severity: Severity, title: str, happened: str, *, money: str, act: str) -> Told:
    """A message in its usual shape: what happened, whether money moved, whether to act."""
    answers = _NOTHING if money == act == _NO else f"{_MONEY} {money}\n{_ACT} {act}"
    return Told(f"{BADGE[severity]} {title}", f"{happened}\n\n{answers}")


def in_spanish(alert: Alert, zone: ZoneInfo, *, about: str = "") -> Told | None:
    """``alert`` in the owner's words, ``about`` naming its order or security; ``None`` when they
    are missing or name a fact the alert does not carry (it is then sent as it was raised)."""
    words = SPANISH.get(f"{alert.kind}:{alert.case}") or SPANISH.get(alert.kind)
    if words is None:
        log.warning("an alert has no words for the owner", extra={"kind": alert.kind})
        return None
    facts = {name: shown(value, zone) for name, value in alert.facts.items()}
    try:
        title, happened, money, act = (
            text.format_map(facts) for text in (words.title, words.happened, words.money, words.act)
        )
    except (KeyError, ValueError, IndexError) as exc:
        log.warning(
            "an alert's words name a fact it does not carry",
            extra={"kind": alert.kind, "error": repr(exc)},
        )
        return None
    if about:
        happened = f"{happened}\n{about}"
    return told(alert.severity, title, happened, money=money, act=act)
