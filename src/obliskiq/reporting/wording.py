"""What an alert says to its reader: the owner's words, in the owner's language.

An alert is raised with its kind and an English line that names conids, conditions and commands;
that line goes to the log and stays at the foot of every message. In ``reporting.alert_language``
``es`` the owner reads, before it, what happened, whether money moved and whether anything waits
for them (:data:`SPANISH`); in ``en`` the line is the whole message.

Wording only: which alerts exist, how severe they are and when they are sent is decided where they
are raised (``reporting/alerts.py``). An alert with no words here, or without a fact its words
name, is sent as it was raised: an alert is never lost to its wording.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from ..config.schema_runtime import AlertLanguage
from ..logging_setup import get_logger
from .alerts import BADGE, Alert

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
_VENUE_MONEY: Final = "No. Las protecciones que ya estén puestas en IBKR siguen ahí."
_VENUE_ACT: Final = (
    f"No. El bot vuelve a operar ahí solo, cuando se arregle. Si mañana sigue abierto, {_ASK}."
)

#: The owner's words by alert kind, or by ``kind:case`` where one kind covers situations that ask
#: different things of them.
SPANISH: Final[Mapping[str, Words]] = {
    # ── the connection to IBKR ──
    "session.session_lost": Words(
        "Se ha cortado la conexión con IBKR",
        "El bot ha perdido la conexión con IBKR. Suele ser el reinicio diario de IBKR.",
        "No. Las protecciones siguen puestas en IBKR aunque el bot no esté conectado.",
        "No. El bot vuelve a entrar solo; si no lo consigue, te llega otro aviso.",
    ),
    "session.reauthentication_failed": Words(
        "El bot no consigue volver a entrar en IBKR",
        "Ha intentado iniciar sesión otra vez y no ha podido. Mientras dure, ni compra ni vende.",
        "No. Las protecciones siguen puestas en IBKR.",
        "Todavía no: lo reintenta solo. Si en un par de horas no te llega el aviso de que ha "
        "vuelto, mira si el programa de IBKR (Gateway) está abierto y reinicia el bot.",
    ),
    "session.competing_session": Words(
        "Alguien ha entrado en IBKR con el usuario del bot",
        "IBKR solo deja una sesión por usuario, y otra ha ocupado la del bot. Puedes haber sido "
        "tú, desde la web o el móvil.",
        _NO,
        "Si has sido tú, sí: para el bot mientras uses ese usuario, o intentará recuperar la "
        "sesión y te echará. Si no sabes quién ha sido, cambia la contraseña de IBKR.",
    ),
    "session.reauthenticated": Words(
        "Conexión con IBKR recuperada",
        "El bot ha vuelto a entrar en IBKR y sigue trabajando.",
        _NO,
        _NO,
    ),
    # ── markets ──
    "service.venue_blocked": Words(
        "{venue}: el bot no opera ahí por ahora",
        "El bot no puede confirmar que {venue} esté abierta con normalidad, así que no envía "
        "órdenes allí.",
        _VENUE_MONEY,
        _VENUE_ACT,
    ),
    "service.venue_blocked:incident_overlap": Words(
        "{venue}: mercado parado por una incidencia",
        "Hay una incidencia en {venue} (un cierre extraordinario o una suspensión, por ejemplo). "
        "El bot no envía órdenes allí mientras dure.",
        _VENUE_MONEY,
        "No. El bot vuelve a operar ahí solo, cuando acabe la incidencia.",
    ),
    "service.venue_blocked:calendar_not_covered": Words(
        "{venue}: no hay horario para hoy",
        "El bot no tiene el horario de hoy de {venue}, así que la da por cerrada.",
        _VENUE_MONEY,
        _VENUE_ACT,
    ),
    "service.venue_blocked:incident_file_invalid": Words(
        "{venue}: hay un error en tu archivo de incidencias",
        "El archivo donde apuntas a mano los cierres de mercado no se puede leer. Hasta que se "
        "corrija, el bot no opera en {venue}.",
        _VENUE_MONEY,
        f"Sí: corrige ese archivo (abajo dice qué falla), o {_ASK}.",
    ),
    "service.venue_blocked:source_disagreement": Words(
        "{venue}: horarios que no coinciden",
        "IBKR y el calendario del bot dan horarios distintos para {venue}. Por prudencia, el bot "
        "no opera ahí.",
        _VENUE_MONEY,
        _VENUE_ACT,
    ),
    "calendar.disagreement": Words(
        "{venue}: IBKR da otro horario",
        "IBKR y el calendario del bot no coinciden en el horario de {venue} del {day}.",
        _NO,
        "No. El bot sigue su calendario y solo frena lo que depende de la fecha exacta, como las "
        "opciones.",
    ),
    "halts.feed_failing": Words(
        "No se puede leer la lista de acciones suspendidas",
        "La página que dice qué acciones de EE. UU. están suspendidas no responde. El bot sigue "
        "usando la última lista que leyó.",
        _NO,
        "No. Lo reintenta solo.",
    ),
    # ── orders ──
    "order.warning_declined": Words(
        "Orden parada: IBKR pedía una confirmación",
        "IBKR pidió confirmar un aviso que el bot no puede aceptar por su cuenta, y ha dicho que "
        "no. La orden no sigue adelante; si era un cambio en una orden ya puesta, esta queda como "
        "estaba.",
        _NO,
        f"No es urgente. Si se repite con el mismo valor, {_ASK}: abajo está lo que dijo IBKR.",
    ),
    "order.warning_declined:late_quote": Words(
        "Orden parada: el precio llegaba con retraso",
        "IBKR no tenía el precio en directo de ese valor, y el bot no opera a ciegas. La orden no "
        "sigue adelante; si era un cambio en una orden ya puesta, esta queda como estaba.",
        _NO,
        "No. Si pasa siempre con el mismo valor, lo que falta es contratar en IBKR sus precios en "
        "directo.",
    ),
    "order.warning_declined:unverified": Words(
        "Una orden rechazada podría seguir en IBKR",
        "El bot rechazó un aviso de IBKR sobre una orden, pero no ha podido comprobar que la orden "
        "quedara anulada.",
        "Puede que sí, si la orden seguía viva.",
        "Míralo en IBKR, en órdenes abiertas. El bot también la busca en su próxima revisión.",
    ),
    "order.outcome_unknown": Words(
        "IBKR no ha dicho qué ha pasado con una orden",
        "El bot envió una orden, o un cambio en una, y la respuesta de IBKR no lo dejó claro.",
        "Puede que sí: la orden puede estar puesta.",
        "Por ahora no. El bot la busca en IBKR antes de hacer nada más, y nunca la envía dos "
        "veces. Si te llega otro aviso sobre ella, mírala en IBKR.",
    ),
    "order.duplicate_coid": Words(
        "IBKR ya tenía esa orden",
        "El bot repitió una orden que IBKR ya tenía, e IBKR no aceptó la copia.",
        "No por la copia. La orden original puede haberse ejecutado.",
        "No. El bot busca la original y la sigue.",
    ),
    "order.option_close_blocked": Words(
        "No se ha podido vender una opción",
        "El bot quería vender una opción, pero su precio llegaba con retraso y no opera a ciegas. "
        "Si vence con valor, IBKR puede ejercerla y comprar o vender las acciones.",
        "No. La opción sigue en la cuenta.",
        "Sí, si vence en pocos días: véndela tú en IBKR. Si no, el bot lo vuelve a intentar.",
    ),
    "order.conversion_failed": Words(
        "No se ha podido cambiar moneda",
        "Un cambio de moneda no se ha completado. Si era para pagar una compra, esa compra "
        "tampoco se ha enviado.",
        "No, o solo una parte del cambio.",
        "No. El bot lo vuelve a intentar solo.",
    ),
    "order.resume_unresolved": Words(
        "Una orden a medias que no aparece en IBKR",
        "Al arrancar, el bot no ha podido comprobar en IBKR cómo quedó una orden que tenía a "
        "medias.",
        "Puede que sí, si la orden llegó a ejecutarse.",
        f"Sí: mira en IBKR si está puesta o ejecutada, y {_ASK}.",
    ),
    # ── protective stops ──
    "order.stop_missing": Words(
        "Una posición está sin protección completa",
        "A una posición le falta su orden de protección, o no la cubre entera, y el bot no ha "
        "podido arreglarlo.",
        "No. Pero si el precio cae, puede que nada la venda sola.",
        "Vigílala. El bot lo reintenta cada pocos minutos; si mañana sigue abierto en el resumen "
        f"diario, {_ASK}.",
    ),
    "order.stop_missing:repaired": Words(
        "Protección repuesta",
        "A una posición le faltaba su orden de protección, o no la cubría entera. El bot ya la ha "
        "puesto.",
        _NO,
        _NO,
    ),
    "order.stop_missing:unverified": Words(
        "No se han podido comprobar las protecciones",
        "IBKR no ha dado los datos para comprobar las órdenes de protección.",
        "No. Las que estaban puestas siguen en IBKR.",
        "No. El bot lo reintenta en unos minutos.",
    ),
    "order.stop_missing:beyond": Words(
        "Una protección cubre más de lo que tienes",
        "Una orden de protección vendería más de lo que hay en la posición, y el bot no ha podido "
        "reducirla.",
        "No, mientras el precio no llegue a esa protección.",
        f"Sí: {_ASK} hoy mismo. El bot también lo reintenta cada pocos minutos.",
    ),
    "order.restore_failed": Words(
        "No se ha repuesto la protección de una posición",
        "Una venta no se completó, y el bot no ha podido volver a poner la protección que quitó "
        "para hacerla.",
        "Como mucho, una parte de esa venta.",
        f"Vigila esa posición y {_ASK} hoy mismo. El bot también lo reintenta cada pocos minutos.",
    ),
    "order.stop_gapped": Words(
        "La protección ha saltado, pero no se ha vendido",
        "El precio cayó de golpe por debajo del mínimo que acepta la protección. La venta está "
        "puesta, pero nadie compra a ese precio.",
        "Todavía no: la posición sigue en la cuenta.",
        "Sí, decide tú: esperar a que el precio suba, o venderla a mano en IBKR más barata.",
    ),
    # ── the account against the bot's records ──
    "order.reconciliation_drift": Words(
        "La cuenta y las notas del bot no cuadran",
        "Lo que hay en IBKR no coincide con lo que el bot tiene apuntado. Hasta que cuadre no "
        "compra nada nuevo; las ventas y las protecciones siguen.",
        "El bot no ha movido nada por esto.",
        "Si has operado tú a mano, sí: para el bot y acepta el cambio con `uv run obliskiq "
        f'reconcile accept --reason "lo hice yo"`. Si no, {_ASK}.',
    ),
    "order.reconciliation_drift:incomplete": Words(
        "IBKR no ha dado los datos completos",
        "El bot no ha podido comparar la cuenta con sus notas. Hasta que pueda, no compra nada "
        "nuevo; las ventas y las protecciones siguen.",
        _NO,
        "No. Lo reintenta cada pocos minutos.",
    ),
    "order.reconciliation_drift:cash": Words(
        "Ha entrado o salido dinero sin explicar",
        "El saldo de IBKR ha cambiado y el bot no sabe por qué: puede ser un interés, un "
        "dividendo, una comisión, o un ingreso o una retirada tuya. Hasta saberlo no compra nada "
        "nuevo; las ventas y las protecciones siguen.",
        "Sí, ha cambiado el saldo, pero no por una orden que el bot conozca.",
        "Sí: dile al bot qué es. Copia la orden `obliskiq cash classify` del final, pon en lugar "
        "de <kind> una de estas palabras (interest, dividend, fee, deposit o withdrawal) y deja "
        "solo una de las dos opciones: --in-book si ese dinero es de la cartera del bot, "
        "--outside-book si no. Si dudas, --outside-book.",
    ),
    "order.book_cash_negative": Words(
        "El bot ha gastado más dinero del suyo",
        "La cartera del bot ha gastado más dinero del que le toca dentro de la cuenta. No compra "
        "nada nuevo hasta que una venta o un ingreso lo compense; las ventas y las protecciones "
        "siguen.",
        "Ahora no: salió en compras anteriores, o cambió la cuenta al corregir un apunte.",
        "Mira con `uv run obliskiq cash list` si hay algún ingreso o pago mal asignado al bot. Si "
        f"no lo ves claro, {_ASK}.",
    ),
    # ── the brakes ──
    "kill_switch.sweep": Words(
        "Freno de emergencia: órdenes canceladas",
        "El freno de emergencia está puesto, y el bot ha cancelado en IBKR las compras que "
        "quedaban pendientes ({cancelled}).",
        "No. No se ha vendido nada, y las protecciones siguen.",
        'No. Cuando quieras quitar el freno: `uv run obliskiq kill off --reason "…"`.',
    ),
    "kill_switch.sweep:failed": Words(
        "Freno de emergencia: no se ha podido comprobar todo",
        "El freno de emergencia está puesto, pero el bot no ha podido leer o cancelar alguna "
        "orden pendiente en IBKR.",
        "Puede que sí, si una de esas compras se ejecuta.",
        "Sí: mira las órdenes abiertas en IBKR y cancela las compras que queden.",
    ),
    "order.cancel_failed": Words(
        "Una compra no se ha podido cancelar",
        "El freno por pérdidas está puesto, y el bot no ha podido cancelar una compra que esperaba "
        "en IBKR.",
        "Todavía no, pero esa compra aún puede ejecutarse.",
        "Mírala en IBKR y cancélala si sigue abierta. El bot también lo reintenta en su próxima "
        "revisión.",
    ),
    "breaker.hard_tripped": Words(
        "Freno por pérdidas: el bot queda en modo simulado",
        "La cartera ha caído frente a la bolsa mundial más de lo permitido. El bot deja de enviar "
        "órdenes y solo mantiene las protecciones.",
        "No. No se ha vendido nada.",
        "Sí: mira qué ha caído antes de nada. Cuando lo tengas claro, `uv run obliskiq breakers "
        'reset --reason "…" --confirm`, y luego, si estaba en otro modo, vuelve a ponerlo con '
        "`uv run obliskiq mode set`.",
    ),
    "breaker.frozen": Words(
        "Freno por pérdidas: compras paradas",
        "La cartera ha caído frente a la bolsa mundial más de lo permitido. El bot no hace compras "
        "nuevas y cancela las que esperaban en IBKR; las ventas y las protecciones siguen.",
        "No. No se ha vendido nada por esto.",
        "Mira qué ha caído con `uv run obliskiq status`: ahí dice también si el freno se suelta "
        "solo o espera a que lo quites tú.",
    ),
    "breaker.unreadable": Words(
        "Compras paradas: no se sabe cuánto vale la cartera",
        "Al bot le falta un valor reciente de la cartera, por ejemplo porque ha estado apagado. "
        "Sin él no hace compras nuevas; las ventas siguen.",
        _NO,
        f"No. Suele arreglarse solo al final del día. Si mañana sigue abierto, {_ASK}.",
    ),
    # ── your money and your answers ──
    "capital.question": Words(
        "El bot necesita que decidas (pregunta {number})",
        "Para reunir el dinero de una retirada tendría que vender algo que prefiere no vender. "
        "Abajo están las opciones, con sus nombres.",
        "Todavía no.",
        "Sí, antes del {deadline}: `uv run obliskiq questions answer {number} <opción> "
        "--confirm`. Opciones: {options}. Si no contestas, se aplica {default}.",
    ),
    "capital.question_expired": Words(
        "Pregunta {number}: se acabó el plazo",
        "No hubo respuesta a tiempo, así que el bot aplica la opción prevista: {default}.",
        "Todavía no, pero esa opción puede suponer ventas.",
        "Solo si no te parece bien: mira tus retiradas con `uv run obliskiq cash list`.",
    ),
    "capital.reservation_short": Words(
        "No llega el dinero para una retirada",
        "Con lo que se puede vender a tiempo, el bot no reúne todo el dinero que pediste para esa "
        "fecha.",
        _NO,
        "Sí: cambia la fecha o la cantidad de la retirada, o ingresa la diferencia.",
    ),
    # ── the service itself ──
    "service.cycle_failed": Words(
        "Una revisión del bot ha fallado ({cycle})",
        "El bot ha tenido un error en una de sus revisiones del día y no la ha terminado bien.",
        "Puede que sí: alguna orden de esa revisión pudo salir antes del error. En modo simulado, "
        "no.",
        "No. Lo intenta otra vez en la siguiente. Si fallan {limit} seguidas, pasa solo a modo "
        "simulado y te avisa.",
    ),
    "service.heartbeat_failed": Words(
        "Ha fallado una comprobación del bot",
        "Cada pocos minutos el bot revisa las órdenes y las protecciones. Esta vez ha dado error.",
        "No que se sepa. Las protecciones puestas siguen en IBKR.",
        f"No. Lo reintenta en unos minutos. Si mañana sigue abierto, {_ASK}.",
    ),
    "service.downgraded": Words(
        "El bot ha pasado a modo simulado",
        "Han fallado varias revisiones seguidas. Por prudencia, el bot deja de enviar órdenes y "
        "solo mantiene las protecciones.",
        "No. No se ha vendido nada.",
        f"Sí: {_ASK} para encontrar la causa. Después, vuelve a poner el modo con `uv run "
        "obliskiq mode set`.",
    ),
    "service.stuck_intent": Words(
        "Una orden lleva demasiado tiempo sin cerrarse",
        "Una orden sigue abierta después de su plazo.",
        "Puede que una parte, si llegó a ejecutarse. En modo simulado, no.",
        f"Mira en IBKR si esa orden sigue abierta y {_ASK}.",
    ),
    "service.stuck_intent:unanswered": Words(
        "Una orden enviada sigue sin respuesta",
        "El bot envió una orden e IBKR todavía no ha confirmado qué hizo con ella.",
        "Puede que sí: la orden puede estar puesta. En modo simulado, no.",
        f"Mira en IBKR si esa orden existe y {_ASK}.",
    ),
    "service.target_unconfirmed": Words(
        "IBKR no confirma un fondo de la reserva ({fund})",
        "El bot no ha podido comprobar que {fund} sea el fondo que cree, así que no lo compra. Usa "
        "el siguiente de la lista o deja ese dinero en efectivo.",
        _NO,
        f"Sí, sin prisa: {_ASK}, por si hay que corregir ese fondo.",
    ),
    "settings.invalid": Words(
        "Tus ajustes nuevos tienen un error",
        "Has cambiado {file}, pero algo no es válido. El bot sigue con los ajustes de antes.",
        _NO,
        "Sí: corrige el archivo (abajo dice qué falla) y compruébalo con `uv run obliskiq config "
        "validate`.",
    ),
    "settings.applied": Words(
        "Ajustes nuevos aplicados",
        "Has cambiado {file}, y el bot se reinicia con los ajustes nuevos.",
        _NO,
        _NO,
    ),
    # ── tax records ──
    "tax.incomplete": Words(
        "Una operación que no encaja en las cuentas de impuestos",
        "El bot no puede calcular los impuestos de un valor porque le falta parte de su historia "
        "(una venta de algo que no compró él, por ejemplo).",
        _NO,
        "Ahora no. Tenlo en cuenta en la declaración: los impuestos de ese valor no están "
        "calculados.",
    ),
    "tax.waiting": Words(
        "Las cuentas de impuestos esperan un dato",
        "Falta el cambio de moneda del día de una operación para apuntarla.",
        _NO,
        "No. Se apunta sola cuando llegue el dato.",
    ),
    # ── the record of what works ──
    "scoreboard.active": Words(
        "Una parte del bot aprueba su examen",
        "Sus aciertos ya bastan para que «{layer}» cuente en las decisiones.",
        _NO,
        _NO,
    ),
    "scoreboard.shadow": Words(
        "Una parte del bot suspende su examen",
        "«{layer}» no ha rendido lo que debía. Deja de contar en las decisiones y se sigue "
        "midiendo en simulado.",
        _NO,
        _NO,
    ),
    "scoreboard.freeze": Words(
        "Una parte del bot queda en pausa",
        "Los resultados de «{layer}» se han alejado demasiado de lo esperado. Queda en pausa hasta "
        "saber por qué.",
        _NO,
        f"Sí, sin prisa: {_ASK} para buscar la causa.",
    ),
    "scoreboard.unfreeze": Words(
        "Una parte del bot sale de la pausa",
        "«{layer}» vuelve a contar como antes.",
        _NO,
        _NO,
    ),
    "scoreboard.h13": Words(
        "Las ideas de inversión aprueban su examen",
        "El historial de las ideas permite dar un paso más ({group}).",
        _NO,
        _NO,
    ),
    "scoreboard.h13:back": Words(
        "Las ideas de inversión suspenden su examen",
        "El historial de las ideas no acompaña ({group}), y vuelven a modo simulado.",
        _NO,
        _NO,
    ),
    "scoreboard.allocation": Words(
        "Cambia cuánto dinero puede usar una parte del bot",
        "«{layer}» puede usar ahora el {share} del dinero invertible de la cuenta real.",
        "No por este aviso. Las próximas compras y ventas seguirán el reparto nuevo.",
        _NO,
    ),
}


def _raised(alert: Alert) -> tuple[str, str]:
    """The alert as its source wrote it."""
    return f"ObliskIQ alert: {alert.kind}", alert.message()


def message(alert: Alert, language: AlertLanguage) -> tuple[str, str]:
    """``alert``'s subject and body in ``language``."""
    if language == "en":
        return _raised(alert)
    words = SPANISH.get(f"{alert.kind}:{alert.case}") or SPANISH.get(alert.kind)
    if words is None:
        log.warning("an alert has no words for the owner", extra={"kind": alert.kind})
        return _raised(alert)
    try:
        title, happened, money, act = (
            text.format_map(alert.facts)
            for text in (words.title, words.happened, words.money, words.act)
        )
    except (KeyError, ValueError, IndexError) as exc:
        log.warning(
            "an alert's words name a fact it does not carry",
            extra={"kind": alert.kind, "error": repr(exc)},
        )
        return _raised(alert)
    body = (
        f"{BADGE[alert.severity]} {happened}\n\n"
        f"¿Se ha movido dinero? {money}\n\n"
        f"¿Tienes que hacer algo? {act}\n\n"
        f"Detalle técnico: {alert.kind}: {alert.text}"
    )
    return f"ObliskIQ: {title}", body
