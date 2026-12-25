"""The owner's Telegram bot: the owner's chat only, every command, free text through the grammar,
``/confirm`` codes that expire, questions pushed once, and failures that never raise or leak the
token. The Bot API is mocked with respx.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from board_rig import decision, digest, intent, performance, plan
from pydantic import SecretStr

from obliskiq.config import LoadedConfig, ObliskConfig, load_config
from obliskiq.config.changes import TELEGRAM
from obliskiq.decision.rebalance_core import RebalancePlan
from obliskiq.domain.capital import OptionEffect, OwnerQuestion, QuestionKind, QuestionOption
from obliskiq.domain.orders import ReconcileFinding, ReconcileRun, ReconcileStatus
from obliskiq.env import Environment
from obliskiq.execution.killswitch import file_flag_on
from obliskiq.orchestration.health import write_heartbeat
from obliskiq.reporting.board import build_board, write_board
from obliskiq.reporting.record import MessageRecord
from obliskiq.server import spanish
from obliskiq.server.cockpit import Cockpit
from obliskiq.server.telegram import HELP, Reply, TelegramBot
from obliskiq.store import capital as capital_repo
from obliskiq.store import nav as nav_repo
from obliskiq.store import open_store
from obliskiq.store import orders as orders_repo
from obliskiq.store.nav import NavReading
from obliskiq.store.worker import StoreWorker

NOW = datetime(2026, 11, 16, 21, 30, tzinfo=UTC)
TOKEN = "123:secret-token"
CHAT = "4242"
API = f"https://api.telegram.org/bot{TOKEN}"
SENT = {"ok": True, "result": {"message_id": 1}}


class Clock:
    def __init__(self) -> None:
        self.at = NOW

    def __call__(self) -> datetime:
        return self.at


@pytest.fixture
def loaded(config_dir: Path) -> LoadedConfig:
    return load_config(config_dir)


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "data"
    path.mkdir()
    monkeypatch.setenv("OBLISK_DATA_DIR", str(path))
    return path


@pytest.fixture
def store(loaded: LoadedConfig, data_dir: Path) -> Iterator[Any]:
    with open_store(loaded.settings, data_dir) as opened:
        yield opened


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
async def bot(
    loaded: LoadedConfig, data_dir: Path, store: Any, clock: Clock
) -> AsyncIterator[TelegramBot]:
    worker = StoreWorker(lambda: open_store(loaded.settings, data_dir))
    cockpit = Cockpit(
        loaded,
        Environment(_env_file=None),  # type: ignore[call-arg]
        worker=worker,
        actor="owner (Telegram)",
        channel=TELEGRAM,
        now=clock,
    )
    async with httpx.AsyncClient() as client:
        yield TelegramBot(
            cockpit,
            loaded.settings,
            token=SecretStr(TOKEN),
            chat_id=SecretStr(CHAT),
            state_path=data_dir / "telegram-state.json",
            now=clock,
            client=client,
            code=lambda: "123456",
            record=MessageRecord(data_dir / loaded.settings.paths.owner_messages),
        )
    await worker.aclose()


async def said(bot: TelegramBot, text: str) -> str:
    """The reply as the record keeps it."""
    return (await bot.handle(text)).text


async def heard(bot: TelegramBot, text: str) -> str:
    """The reply as the owner reads it."""
    return (await bot.handle(text)).spanish


def _sent(router: respx.Route) -> list[str]:
    return [json.loads(call.request.content)["text"] for call in router.calls]


# ── commands ──


async def test_reads_answer_in_plain_words(
    bot: TelegramBot, loaded: LoadedConfig, data_dir: Path, store: Any
) -> None:
    status = await said(bot, "/status")
    assert "kill switch off · not paused" in status
    assert "heartbeat: none recorded" in status
    write_heartbeat(
        data_dir / "heartbeat.json", NOW - timedelta(hours=1), {"status": "ok", "session": "open"}
    )
    assert "STALE" in await said(bot, "/status@obliskiq_bot")
    assert "no board yet" in await said(bot, "/positions")
    board = build_board(
        digest(loaded.settings), loaded.settings, performance=performance(), shares={}, patterns=[]
    )
    write_board(data_dir / "board.json", board)
    positions = await said(bot, "/positions")
    assert "world_equity XDWD: held 5 = 612.50" in positions
    assert "no rebalance now" in positions
    made = intent(loaded.settings)
    orders_repo.insert_intent(store, made, coid=str(made.intent_id), at=NOW)
    assert "1 open intent(s)" in await said(bot, "/intents")
    assert "0 open thesis(es)" in await said(bot, "/theses")
    assert await said(bot, "/questions") == "no question waits for you"
    settings = await said(bot, "/settings")
    assert "core.variant: D50" in settings
    assert "thesis.caps.position = 0.25 (only lower)" in settings
    assert "between 0 and 0.05" in settings
    assert "The service runs on other settings" in settings
    assert await said(bot, "/nonsense") == HELP


async def test_a_stale_or_empty_board_is_labelled(
    bot: TelegramBot, loaded: LoadedConfig, data_dir: Path
) -> None:
    bare = plan()
    bare.capital = None
    bare.decisions = []
    bare.blocked = None
    old = NOW - timedelta(days=6)
    board = build_board(
        digest(loaded.settings, plan=bare, at=old, day=old.date()),
        loaded.settings,
        performance=performance(),
        shares={},
        patterns=[],
    )
    write_board(data_dir / "board.json", board)
    positions = await said(bot, "/positions")
    assert "STALE" in positions
    assert "no position and no target" in positions


async def test_a_command_is_echoed_and_done_only_on_its_code(
    bot: TelegramBot, clock: Clock, config_dir: Path
) -> None:
    echoed = await said(bot, "/set thesis.caps.position 0.20 tighter please")
    assert "thesis.caps.position: 0.25 -> 0.20" in echoed
    assert "/confirm 123456 within 10 minutes" in echoed
    assert await said(bot, "/confirm 999999") == (
        "refused: no command waits for that code (it may have expired); send it again"
    )
    done = await said(bot, "/confirm 123456")
    assert done.startswith("done: changed: thesis.caps.position: 0.25 -> 0.20")
    assert load_config(config_dir).settings.thesis.caps.position == Decimal("0.20")
    assert "refused" in await said(bot, "/confirm 123456")  # a code is used once


async def test_an_expired_code_does_nothing(bot: TelegramBot, clock: Clock, store: Any) -> None:
    await said(bot, "/deposit 500")
    clock.at = NOW + timedelta(minutes=11)
    assert "refused: no command waits" in await said(bot, "/confirm 123456")
    assert capital_repo.cash_flows(store, as_of=NOW.date()) == []


async def test_cash_commands_and_free_text(bot: TelegramBot, store: Any) -> None:
    assert "deposit of 500 USD" in await said(bot, "/deposit 500 usd")
    assert "deposit of 1237.57 EUR" in await said(bot, "I added 1237,57€ to your cash")
    assert (await said(bot, "/confirm 123456")).startswith("done: recorded: F1")
    withdraw = await said(bot, "/withdraw 400 EUR 2026-12-20 a trip")
    assert "withdrawal of 400 EUR by 2026-12-20 (a trip)" in withdraw
    plain = await said(bot, "/withdraw 300 2026-12-21")
    assert "withdrawal of 300 EUR by 2026-12-21 (withdrawal announced on Telegram)" in plain
    spanish = await said(bot, "en 15 días necesito retirar 1.000 €")
    assert "withdrawal of 1000 EUR by 2026-12-01" in spanish
    assert "thesis.caps.position: 0.25 -> 0.2" in await said(bot, "pon thesis.caps.position a 0.2")
    assert (await said(bot, "hello there")).startswith("I did not understand that.")


async def test_answers_and_their_refusals(bot: TelegramBot, store: Any) -> None:
    assert await said(bot, "/answer Q1 proceed") == "refused: there is no question Q1"
    await said(bot, "/withdraw 400 EUR 2026-12-20")
    await said(bot, "/confirm 123456")
    _question(store)
    assert "Q1: proceed: sell it" in await said(bot, "/answer Q1 proceed")
    assert "Q1: proceed: sell it" in await said(bot, "Q1 proceed")
    assert (await said(bot, "/confirm 123456")).startswith("done: answered: Q1")
    assert "Q1 by" not in await said(bot, "/questions")


async def test_the_owner_reads_every_answer_in_spanish(
    bot: TelegramBot, loaded: LoadedConfig, data_dir: Path, store: Any, clock: Clock
) -> None:
    fresh = await heard(bot, "/status")
    assert fresh.splitlines()[:2] == [
        "El bot todavía no ha arrancado.",
        "Modo simulado: no se envía nada a IBKR.",
    ]
    assert fresh.endswith("Órdenes abiertas: 0. Preguntas para ti: 0.")
    write_heartbeat(data_dir / "heartbeat.json", NOW, {"status": "ok", "session": "open"})
    nav_repo.record_nav(store, NavReading(NOW.date(), Decimal(1000), "EUR", "cp", NOW))
    orders_repo.record_reconciliation(
        store,
        ReconcileRun(
            at=NOW,
            status=ReconcileStatus.DRIFT,
            findings=(ReconcileFinding(kind="position", detail="differs", freezes=True),),
        ),
    )
    status = await heard(bot, "/status")
    assert "El bot está en marcha (última señal, el 16/11/2026 a las 22:30)." in status
    assert "La cuenta y las notas del bot no cuadran" in status
    assert "La cuenta entera de IBKR vale 1.000,00 €." in status
    assert await heard(bot, "/positions") == (
        "Todavía no hay datos: el bot los escribe cada día después de su resumen."
    )
    board = build_board(
        digest(loaded.settings, plan=_bought()), loaded.settings, performance=performance(),
        shares={}, patterns=[],
    )  # fmt: skip
    write_board(data_dir / "board.json", board)
    assert (await heard(bot, "/positions")).splitlines() == [
        "Según el bot, el 16/11/2026 a las 22:00:",
        "La cartera vale 1.000,00 €.",
        "• XDWD: 5 (612,50 €)",
        "• VAGF: 1 (sin precio)",
        "Quiere comprar: IGLN.",
        "La reserva se queda como está por ahora.",
    ]
    assert await heard(bot, "/intents") == "No hay órdenes abiertas."
    made = intent(loaded.settings)
    orders_repo.insert_intent(store, made, coid=str(made.intent_id), at=NOW)
    assert "• Compra de 2 XDWD: propuesta" in await heard(bot, "/intents")
    assert await heard(bot, "/theses") == "No hay ideas abiertas."
    assert await heard(bot, "/questions") == "No hay preguntas para ti."
    settings = await heard(bot, "/settings")
    assert "• core.variant: D50" in settings
    assert "• thesis.caps.position: 0.25 (solo bajar)" in settings
    assert "• execution.pretrade.cash_floor: " in settings
    assert "(solo subir)" in settings
    assert "(entre 0 y 0.05)" in settings
    assert "El bot todavía usa los de antes" in settings
    assert await heard(bot, "/nonsense") == spanish.HELP
    assert (await heard(bot, "hola")).startswith("No te he entendido.")
    clock.at = NOW + timedelta(days=6)
    assert "OJO: el bot no da señales desde el 16/11/2026" in await heard(bot, "/status")
    assert (await heard(bot, "/positions")).startswith("OJO, datos antiguos")


def _bought() -> RebalancePlan:
    bought = plan()
    bought.decisions = [
        decision("hold"),
        decision("hold", conid=1, symbol="VAGF", held=Decimal(1), value=None),
        decision("buy", conid=2, symbol="IGLN", held=Decimal(0), value=Decimal(0)),
        decision("skip", conid=None, symbol="<none>", held=Decimal(0), value=None),
    ]
    return bought


def test_open_orders_read_as_what_each_one_does(shipped_settings: ObliskConfig) -> None:
    def row(**changes: Any) -> dict[str, Any]:
        fields: dict[str, Any] = {
            "conid": 9, "symbol": "SAN", "side": "BUY", "role": "entry", "quantity": "5",
            "cash_quantity": None, "state": "working",
        }  # fmt: skip
        return {**fields, **changes}

    pairs = shipped_settings.execution.currency.pairs
    change = row(
        conid=pairs[0].conid, symbol=None, role="conversion", quantity=None, cash_quantity="100"
    )
    stop = row(side="SELL", role="protective")
    unnamed = row(symbol=None, state="approved")
    rows = [row(), stop, change, unnamed]
    assert spanish.intents({"count": 4, "intents": rows}, pairs).splitlines() == [
        "Órdenes abiertas: 4",
        "• Compra de 5 SAN: puesta en IBKR",
        "• Protección de SAN: puesta en IBKR",
        "• Cambio de 100,00 $ a EUR: puesta en IBKR",
        "• Compra de 5 el valor 9 de IBKR: aprobada",
    ]


def test_open_ideas_say_where_they_end() -> None:
    idea = {
        "ref": "T4", "symbol": "SAN", "target": "9.5", "invalidation": 6,
        "horizon": "2027-06-30",
    }  # fmt: skip
    assert spanish.theses({"open": [idea]}).splitlines() == [
        "Ideas abiertas: 1",
        "• T4 SAN: objetivo 9,5, se abandona en 6, hasta el 30/06/2027",
    ]


async def test_an_answer_without_spanish_words_goes_out_in_english(
    bot: TelegramBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: Any) -> str:
        raise KeyError("mode")

    monkeypatch.setattr(spanish, "status", broken)
    reply = await bot.handle("/status")
    assert reply.spanish == reply.text
    assert reply.text.startswith("mode shadow")


async def test_an_empty_reserve_is_said(
    bot: TelegramBot, loaded: LoadedConfig, data_dir: Path
) -> None:
    bare = plan()
    bare.capital, bare.decisions, bare.blocked = None, [], None
    board = build_board(
        digest(loaded.settings, plan=bare), loaded.settings, performance=performance(),
        shares={}, patterns=[],
    )  # fmt: skip
    write_board(data_dir / "board.json", board)
    assert (await heard(bot, "/positions")).splitlines()[1:] == [
        "Ahora mismo no tiene nada en la reserva."
    ]


async def test_the_owners_commands_are_echoed_in_spanish_as_they_will_be_recorded(
    bot: TelegramBot, store: Any, config_dir: Path
) -> None:
    assert await heard(bot, "he metido 1.237,57 € en tu cuenta") == (
        "Has metido 1.237,57 € el 16/11/2026: el bot lo invertirá.\n"
        "Todavía no se ha hecho nada. Para hacerlo, escribe /confirm 123456 antes de 10 minutos."
    )
    assert await heard(bot, "/confirm 123456") == (
        "Hecho. Has metido 1.237,57 € el 16/11/2026: el bot lo invertirá."
    )
    assert await heard(bot, "/confirm 123456") == spanish.NO_CODE
    withdraw = await heard(bot, "/withdraw 400 EUR 2026-12-20 a trip")
    assert withdraw.startswith("Vas a sacar 400,00 € el 20/12/2026: el bot lo aparta ya")
    await bot.handle("/confirm 123456")
    _question(store)
    assert (await heard(bot, "/questions")).startswith("Pregunta Q1\nPara la retirada de 400,00 €")
    assert (await heard(bot, "Q1 postpone")).startswith("Pregunta Q1: cobrar el 15/01/2027.\n")
    changed = await heard(bot, "/set thesis.caps.position 0.20")
    assert changed.startswith("Cambio de ajuste: thesis.caps.position: 0.25 -> 0.20.")


async def test_a_refusal_says_why_in_spanish_or_where_the_reason_is(
    bot: TelegramBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "no es una cantidad" in await heard(bot, "/deposit mucho")
    assert await heard(bot, "/deposit -5") == "La cantidad tiene que ser mayor que cero."
    assert "Escríbela así: 2027-01-31" in await heard(bot, "/withdraw 5 EUR mañana")
    assert "Míralo en /questions" in await heard(bot, "/answer algo proceed")
    assert await heard(bot, "/answer Q9 proceed") == "No hay ninguna pregunta Q9."
    assert await heard(bot, "/set thesis.caps.position 0.90") == spanish.SETTING_REFUSED
    assert await heard(bot, "/withdraw 5 EUR 2020-01-01") == spanish.REFUSED


async def test_an_answer_that_closed_meanwhile_is_still_named(
    bot: TelegramBot, store: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await bot.handle("/withdraw 400 EUR 2026-12-20")
    await bot.handle("/confirm 123456")
    _question(store)

    async def none_open() -> list[Any]:
        return []

    assert "Puedes elegir: proceed, postpone" in await heard(bot, "/answer Q1 maybe")
    monkeypatch.setattr(bot._cockpit, "open_questions", none_open)
    assert (await heard(bot, "/answer Q1 proceed")).startswith("Pregunta Q1: proceed.")
    assert await bot.push_questions() == 0


@respx.mock
async def test_in_english_the_owner_reads_the_record(
    loaded: LoadedConfig, data_dir: Path, bot: TelegramBot
) -> None:
    sent = respx.post(f"{API}/sendMessage").mock(return_value=httpx.Response(200, json=SENT))
    reporting = loaded.settings.reporting.model_copy(update={"language": "en"})
    bot._settings = loaded.settings.model_copy(update={"reporting": reporting})
    assert await bot.tell("answer to: /status", Reply("mode shadow", "Modo simulado"))
    assert _sent(sent) == ["mode shadow\n"]
    (line,) = (data_dir / "owner-messages.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(line)["told"] is None


async def test_pause_resume_and_kill_act_at_once(bot: TelegramBot, data_dir: Path) -> None:
    assert "a cloud session" in await said(bot, "/pause a cloud session")
    assert await said(bot, "/pause off") == "not paused"
    assert "/pause from Telegram" in await said(bot, "/pause")
    assert await heard(bot, "/pause") == spanish.PAUSED
    assert "Está en pausa." in await heard(bot, "/status")
    assert await heard(bot, "/pause off") == spanish.RESUMED
    assert (await said(bot, "/kill")).startswith("kill switch ON.")
    assert await heard(bot, "/kill") == spanish.KILLED
    assert "El freno de emergencia está puesto." in await heard(bot, "/status")
    assert file_flag_on(data_dir)


async def test_a_failure_inside_a_command_is_reported(
    bot: TelegramBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from obliskiq.errors import ObliskError

    async def broken() -> dict[str, Any]:
        raise ObliskError("the store is locked")

    monkeypatch.setattr(bot._cockpit, "status", broken)
    assert await said(bot, "/status") == "failed: the store is locked"


# ── the loop ──


def _question(store: Any) -> OwnerQuestion:
    reservation = capital_repo.reservations(store)[0]
    return capital_repo.record_question(
        store,
        OwnerQuestion(
            kind=QuestionKind.PROTECTED_CUT,
            reservation_id=reservation.reservation_id,
            context="R1 needs 400 EUR from a protected position",
            options=(
                QuestionOption(
                    key="proceed", effect=OptionEffect.PROCEED, label="sell it",
                    tax_cost=Decimal("12.5"), strategy_cost=Decimal(20),
                ),
                QuestionOption(
                    key="postpone", effect=OptionEffect.POSTPONE, label="later",
                    tax_cost=None, strategy_cost=None, due_date=NOW.date() + timedelta(days=60),
                ),
            ),
            default="proceed",
            deadline=NOW + timedelta(days=5),
            created_at=NOW,
        ),
        actor="planner",
    )  # fmt: skip


@respx.mock
async def test_only_the_owners_chat_is_served_and_the_offset_persists(
    bot: TelegramBot, data_dir: Path
) -> None:
    updates = respx.post(f"{API}/getUpdates").mock(
        return_value=httpx.Response(
            200,
            json={
                "ok": True,
                "result": [
                    {"update_id": 7, "message": {"chat": {"id": 999}, "text": "/kill"}},
                    {"update_id": 8, "message": {"chat": {"id": int(CHAT)}, "text": "/status"}},
                    {"update_id": 9, "message": {"chat": {"id": int(CHAT)}}},
                ],
            },
        )
    )
    sent = respx.post(f"{API}/sendMessage").mock(return_value=httpx.Response(200, json=SENT))
    assert await bot.poll_once() == 1
    assert json.loads(updates.calls[0].request.content)["offset"] == 0
    assert len(sent.calls) == 1
    assert "Modo simulado" in _sent(sent)[0]
    (line,) = (data_dir / "owner-messages.jsonl").read_text(encoding="utf-8").splitlines()
    kept = json.loads(line)
    assert kept["subject"] == "answer to: /status"
    assert kept["body"].startswith("mode shadow · kill switch off")
    assert kept["told"]["body"] in _sent(sent)[0]
    assert kept["delivered"] is True
    assert not file_flag_on(data_dir)
    state = json.loads((data_dir / "telegram-state.json").read_text())
    assert state["offset"] == 10
    await bot.poll_once()
    assert json.loads(updates.calls[1].request.content)["offset"] == 10


@respx.mock
async def test_a_failed_poll_is_none_and_never_raises(bot: TelegramBot) -> None:
    respx.post(f"{API}/getUpdates").mock(side_effect=httpx.ConnectError("down"))
    assert await bot.poll_once() is None
    respx.post(f"{API}/getUpdates").mock(return_value=httpx.Response(409))
    assert await bot.poll_once() is None
    respx.post(f"{API}/getUpdates").mock(return_value=httpx.Response(200, content=b"not json"))
    assert await bot.poll_once() is None


@respx.mock
async def test_open_questions_are_pushed_once(bot: TelegramBot, store: Any, data_dir: Path) -> None:
    sent = respx.post(f"{API}/sendMessage").mock(return_value=httpx.Response(200, json=SENT))
    assert await bot.push_questions() == 0
    await said(bot, "/withdraw 400 EUR 2026-12-20")
    await said(bot, "/confirm 123456")
    _question(store)
    assert await bot.push_questions() == 1
    assert _sent(sent)[0].splitlines() == [
        "Pregunta Q1",
        "Para la retirada de 400,00 € para el 20/12/2026, el bot tendría que vender algo antes de "
        "lo que le conviene.",
        "• proceed: vender lo que haga falta y cobrar en la fecha prevista (impuestos 12,50 €, "
        "coste estimado 20,00 €)",
        "• postpone: cobrar el 15/01/2027",
        "Contesta antes del 21/11/2026 a las 22:30, por ejemplo: /answer Q1 proceed",
        "Si no contestas, se aplica «vender lo que haga falta y cobrar en la fecha prevista».",
    ]
    (line,) = (data_dir / "owner-messages.jsonl").read_text(encoding="utf-8").splitlines()
    text = json.loads(line)["body"]
    assert "Question Q1: R1 needs 400 EUR" in text
    assert "proceed (default): sell it (tax 12.5, strategy 20)" in text
    assert "postpone: later (tax —, strategy —)" in text
    assert await bot.push_questions() == 0


@respx.mock
async def test_a_question_that_could_not_be_sent_is_pushed_again(
    bot: TelegramBot, store: Any
) -> None:
    respx.post(f"{API}/sendMessage").mock(return_value=httpx.Response(500))
    await said(bot, "/withdraw 400 EUR 2026-12-20")
    await said(bot, "/confirm 123456")
    _question(store)
    assert await bot.push_questions() == 0
    respx.post(f"{API}/sendMessage").mock(return_value=httpx.Response(200, json=SENT))
    assert await bot.push_questions() == 1


@respx.mock
async def test_a_long_reply_is_split_under_the_cap(
    bot: TelegramBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent = respx.post(f"{API}/sendMessage").mock(return_value=httpx.Response(200, json=SENT))
    chunk = bot._settings.reporting.telegram.chunk_characters
    long_line = "x" * (chunk + 10)
    assert await bot.send(f"short\n{long_line}\n" + "y\n" * 3)
    parts = _sent(sent)
    assert parts[0] == "short\n"
    assert all(len(part) <= chunk + 1 for part in parts)
    assert "".join(parts).count("x") == chunk + 10
    many = "\n".join(["z" * 100] * (chunk // 100 + 5))
    before = len(sent.calls)
    assert await bot.send(many)
    assert len(sent.calls) - before == 2


async def test_the_loop_runs_until_stopped_and_waits_after_a_failure(
    bot: TelegramBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    stop = asyncio.Event()
    calls: list[str] = []
    bot._telegram = bot._telegram.model_copy(update={"retry_seconds": 0.01})

    async def push() -> int:
        calls.append("push")
        if len(calls) == 1:
            raise RuntimeError("boom")
        return 0

    async def poll() -> int | None:
        calls.append("poll")
        if calls.count("poll") == 1:
            return None
        stop.set()
        return 0

    monkeypatch.setattr(bot, "push_questions", push)
    monkeypatch.setattr(bot, "poll_once", poll)
    await asyncio.wait_for(bot.run(stop), timeout=5)
    assert calls == ["push", "push", "poll", "push", "poll"]


async def test_a_corrupt_state_file_starts_afresh(
    loaded: LoadedConfig, data_dir: Path, clock: Clock
) -> None:
    (data_dir / "telegram-state.json").write_text("[1, 2]", encoding="utf-8")
    worker = StoreWorker(lambda: open_store(loaded.settings, data_dir))
    cockpit = Cockpit(
        loaded, Environment(_env_file=None), worker=worker, actor="o", channel=TELEGRAM,  # type: ignore[call-arg]
    )  # fmt: skip
    fresh = TelegramBot(
        cockpit,
        loaded.settings,
        token=SecretStr(TOKEN),
        chat_id=SecretStr(CHAT),
        state_path=data_dir / "telegram-state.json",
        now=clock,
    )
    assert fresh._offset == 0
    with respx.mock:
        respx.post(f"{API}/sendMessage").mock(return_value=httpx.Response(200, json=SENT))
        assert await fresh.send("hello")  # its own client, opened and closed per call
    await worker.aclose()


def test_a_confirmation_code_has_six_digits() -> None:
    from obliskiq.server.telegram import _code

    code = _code()
    assert len(code) == 6
    assert code.isdigit()


@respx.mock
async def test_an_empty_reply_sends_nothing_and_a_long_first_line_is_cut(bot: TelegramBot) -> None:
    sent = respx.post(f"{API}/sendMessage").mock(return_value=httpx.Response(200, json=SENT))
    assert await bot.send("")
    assert sent.calls == []
    chunk = bot._settings.reporting.telegram.chunk_characters
    assert await bot.send("x" * (chunk + 1))
    assert [len(part) for part in _sent(sent)] == [chunk, 2]


async def test_open_questions_are_listed_and_the_settings_in_force_said(
    bot: TelegramBot, store: Any, loaded: LoadedConfig, data_dir: Path
) -> None:
    from obliskiq.config.changes import settings_fingerprint

    await said(bot, "/withdraw 400 EUR 2026-12-20")
    await said(bot, "/confirm 123456")
    _question(store)
    listed = await said(bot, "/questions")
    assert listed.startswith("Q1 by")
    assert "options proceed, postpone" in listed
    write_heartbeat(
        data_dir / "heartbeat.json", NOW, {"settings": settings_fingerprint(loaded.settings)}
    )
    assert "The service runs on other settings" not in await said(bot, "/settings")
