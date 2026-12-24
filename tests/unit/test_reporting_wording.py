"""The owner's words for an alert (``reporting/wording.py``): every kind the code raises has them,
every fact they name is carried where the alert is raised, every command they give exists, and
wording changes nothing else about an alert."""

import argparse
import ast
import re
import shlex
import string
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import get_args
from uuid import uuid7
from zoneinfo import ZoneInfo

import pytest
from service_rig import RecordingNotifier

from obliskiq.calendars.status import BlockReason, Disagreement, DisagreementKind
from obliskiq.cli.app import build_parser
from obliskiq.config.schema import ObliskConfig
from obliskiq.execution.boundary import OrderAlert, OrderAlertKind
from obliskiq.ibkr.session import SessionAlert, SessionAlertKind
from obliskiq.orchestration.assemble import build_reporter
from obliskiq.reporting.alerts import Alert, Severity, from_disagreement, from_order, from_session
from obliskiq.reporting.record import Told
from obliskiq.reporting.wording import SPANISH, Words, headline, in_spanish, raised
from obliskiq.store.scoreboard import LayerEventKind

AT = datetime(2026, 12, 23, 9, 30, tzinfo=UTC)
SRC = Path(__file__).parents[2] / "src" / "obliskiq"
MADRID = ZoneInfo("Europe/Madrid")
MONEY = "¿Se ha movido dinero? "
ACT = "¿Tienes que hacer algo? "
NOTHING = "No se ha movido dinero y no tienes que hacer nada."
#: The most an alert may take of the owner's screen, its facts apart.
BRIEF = 480

#: The alerts raised under a kind composed from an enumeration, by its prefix.
COMPOSED = {
    "order.": tuple(OrderAlertKind),
    "session.": tuple(SessionAlertKind),
    "scoreboard.": get_args(LayerEventKind.__value__),
}
#: The facts of the alerts whose raise site names its kind in a variable: none.
FACTLESS = ("order.", "session.", "breaker.")


def _spanish(alert: Alert, about: str = "") -> Told:
    told = in_spanish(alert, MADRID, about=about)
    assert told is not None
    return told


def _texts(words: Words) -> tuple[str, ...]:
    return words.title, words.happened, words.money, words.act


def _names(words: Words) -> set[str]:
    """The facts ``words`` take."""
    return {
        name for text in _texts(words) for _, name, _, _ in string.Formatter().parse(text) if name
    }


def _raises() -> Iterator[tuple[list[str], set[str]]]:
    """Every ``Alert(...)`` in the source: its kinds as written, and the facts it carries."""
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for function in ast.walk(tree):
            if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            assigned = {
                target.id: node.value
                for node in ast.walk(function)
                if isinstance(node, ast.Assign)
                for target in node.targets
                if isinstance(target, ast.Name)
            }
            for call in ast.walk(function):
                if not (
                    isinstance(call, ast.Call)
                    and isinstance(call.func, ast.Name)
                    and call.func.id == "Alert"
                ):
                    continue
                kind = call.args[0]
                if isinstance(kind, ast.Name):
                    kind = assigned[kind.id]
                facts = {
                    str(key.value)
                    for keyword in call.keywords
                    if keyword.arg == "facts" and isinstance(keyword.value, ast.Dict)
                    for key in keyword.value.keys
                    if isinstance(key, ast.Constant)
                }
                yield _kinds(kind), facts


def _kinds(node: ast.expr) -> list[str]:
    match node:
        case ast.Constant(value=str(kind)):
            return [kind]
        case ast.IfExp(body=body, orelse=orelse):
            return _kinds(body) + _kinds(orelse)
        case ast.JoinedStr(values=[ast.Constant(value=str(prefix)), ast.FormattedValue()]):
            return [f"{prefix}{value}" for value in COMPOSED[prefix]]
    raise AssertionError(f"an alert's kind this test cannot read: {ast.dump(node)}")


def _facts() -> dict[str, set[str]]:
    """The facts every raise of a kind carries."""
    found: dict[str, set[str]] = {}
    for kinds, facts in _raises():
        for kind in kinds:
            found[kind] = found[kind] & facts if kind in found else set(facts)
    return found


def test_every_alert_the_code_raises_has_the_owners_words_and_no_words_are_left_over() -> None:
    raised = set(_facts())
    assert {"service.venue_blocked", "order.warning_declined", "session.session_lost"} <= raised
    assert raised - set(SPANISH) == set()
    assert {key.partition(":")[0] for key in SPANISH} - raised == set()


def test_every_fact_the_words_name_is_carried_where_the_alert_is_raised() -> None:
    facts = _facts()
    missing = {
        key: names - facts[key.partition(":")[0]]
        for key, words in SPANISH.items()
        if (names := _names(words)) - facts[key.partition(":")[0]]
    }
    assert missing == {}


def test_every_case_with_words_is_raised_somewhere() -> None:
    literals = {
        node.value
        for path in SRC.rglob("*.py")
        if path.name != "wording.py"
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }
    for key in SPANISH:
        kind, _, case = key.partition(":")
        if kind == "service.venue_blocked" and case:
            assert case in set(BlockReason)
        elif case:
            assert case in literals


def _commands() -> list[tuple[str, str]]:
    return [
        (key, command)
        for key, words in SPANISH.items()
        for text in _texts(words)
        for command in re.findall(r"`(?:uv run )?obliskiq ([^`]+)`", text)
    ]


@pytest.mark.parametrize(("key", "command"), _commands())
def test_every_command_the_words_give_exists(key: str, command: str) -> None:
    parser: argparse.ArgumentParser = build_parser()
    options: set[str] = set()
    for word in shlex.split(command):
        subcommands = next(
            (a for a in parser._actions if isinstance(a, argparse._SubParsersAction)), None
        )
        if subcommands is not None:
            assert word in subcommands.choices, key
            parser = subcommands.choices[word]
            options = set(parser._option_string_actions)
        elif word.startswith("--"):
            assert word in options, key


@pytest.mark.parametrize("key", sorted(SPANISH))
def test_every_message_is_brief_and_says_whether_money_moved_and_what_to_do(key: str) -> None:
    kind, _, case = key.partition(":")
    facts = {name: f"[{name}]" for name in _names(SPANISH[key])}
    alert = Alert(kind, kind, "the raised line", Severity.WARNING, AT, case=case, facts=facts)
    told = _spanish(alert)
    assert told.subject.startswith("⚠️ ")
    happened, answers = told.body.rsplit("\n\n", 1)
    assert happened
    if answers != NOTHING:
        money, act = answers.split("\n")
        assert money.startswith(MONEY)
        assert len(money) > len(MONEY)
        assert act.startswith(ACT)
        assert len(act) > len(ACT)
    shown = told.subject + told.body
    assert all(f"[{name}]" in shown for name in facts)
    assert "{" not in shown
    assert "the raised line" not in shown
    assert kind not in shown
    assert len(shown) <= BRIEF


def test_a_closed_venue_a_late_quote_and_a_lost_session_read_as_the_owner_speaks() -> None:
    closed = Alert(
        "service.venue_blocked",
        "service.venue_blocked:XHKG",
        "⛔ XHKG incident_overlap: typhoon",
        Severity.WARNING,
        AT,
        case="incident_overlap",
        facts={"venue": "Hong Kong Exchange"},
    )
    told = _spanish(closed)
    assert told.subject == "⚠️ Hong Kong Exchange: mercado parado por una incidencia"
    assert "no envía órdenes allí" in told.body
    assert f"{ACT}No." in told.body

    late = from_order(
        OrderAlert(
            OrderAlertKind.WARNING_DECLINED, uuid7(), "o354 declined", at=AT, case="late_quote"
        )
    )
    told = _spanish(late, about="Orden: compra de 5 VWCE.")
    assert told.subject == "⚠️ Orden parada: el precio llegaba con retraso"
    assert "\nOrden: compra de 5 VWCE.\n\n" in told.body
    assert f"{MONEY}No." in told.body

    lost = from_session(SessionAlert(kind=SessionAlertKind.SESSION_LOST, detail="401", at=AT))
    told = _spanish(lost)
    assert told.subject == "⚠️ Se ha cortado la conexión con IBKR"
    assert f"{ACT}No." in told.body

    back = from_session(SessionAlert(kind=SessionAlertKind.REAUTHENTICATED, detail="ok", at=AT))
    assert _spanish(back) == Told(
        "🔵 Conexión con IBKR recuperada", f"El bot vuelve a trabajar con normalidad.\n\n{NOTHING}"
    )


def test_facts_read_on_the_owners_calendar_and_clock() -> None:
    found = Disagreement(
        "XETR", date(2026, 12, 30), DisagreementKind.IS_SESSION, "ibkr", "closed", "open"
    )
    told = _spanish(from_disagreement(found, AT, venue="Xetra"))
    assert told.subject == "⚠️ Xetra: IBKR da otro horario"
    assert "30/12/2026" in told.body
    asked = Alert(
        "capital.question", "k", "Q3", Severity.CRITICAL, AT,
        facts={"number": "3", "question": "¿?", "deadline": AT, "default": "cobrar"},
    )  # fmt: skip
    assert "antes del 23/12/2026 a las 10:30" in _spanish(asked).body


def test_an_alert_without_words_or_facts_is_read_as_it_was_raised(
    caplog: pytest.LogCaptureFixture,
) -> None:
    unknown = Alert("service.unheard_of", "k", "what happened", Severity.CRITICAL, AT)
    assert in_spanish(unknown, MADRID) is None
    assert "no words for the owner" in caplog.text
    venue = Alert("service.venue_blocked", "k", "XETR is blocked", Severity.WARNING, AT)
    assert in_spanish(venue, MADRID) is None
    assert "a fact it does not carry" in caplog.text
    assert raised(venue) == (
        "ObliskIQ alert: service.venue_blocked",
        "⚠️ service.venue_blocked: XETR is blocked",
    )


def test_a_case_without_words_of_its_own_takes_its_kinds() -> None:
    venue = Alert(
        "service.venue_blocked",
        "k",
        "XETR no_tradable_window",
        Severity.WARNING,
        AT,
        case="no_tradable_window",
        facts={"venue": "Xetra"},
    )
    assert in_spanish(venue, MADRID) == in_spanish(replace(venue, case=""), MADRID)


def test_an_open_alert_is_listed_by_its_title() -> None:
    assert headline("order.stop_missing") == "Una posición está sin protección completa"
    assert headline("service.venue_blocked") is None  # it names the venue, which the list lacks
    assert headline("service.unheard_of") is None


async def test_the_owner_reads_their_language_and_the_record_keeps_the_english(
    shipped_settings: ObliskConfig, tmp_path: Path
) -> None:
    lost = from_session(SessionAlert(kind=SessionAlertKind.SESSION_LOST, detail="401", at=AT))
    for language, told in (("es", _spanish(lost)), ("en", None)):
        reporting = shipped_settings.reporting.model_copy(update={"language": language})
        kept = RecordingNotifier()
        reporter = build_reporter(
            shipped_settings.model_copy(update={"reporting": reporting}), kept, tmp_path / language
        )
        reporter.push(lost, "session")
        assert await reporter.flush() == 1
        assert kept.sent == [("ObliskIQ alert: session.session_lost", lost.message())]
        assert kept.told == [told]
