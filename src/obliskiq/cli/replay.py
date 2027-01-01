"""``obliskiq research replay``: the analyst replayed after its models' cutoff (H15, D191, D199).

``load`` fills the replay's own store (``llm.replay.store_file``) from the SEC and Yahoo, each
row stamped with the day its source published it, then computes every sheet date's universe;
``probe`` asks each replayed model the memory probe's questions; ``run`` replays every
registered segment on every registered sheet, after the probe, resumably and inside
``llm.replay.max_usd``; ``report`` grades the calls and writes
``research/reports/analyst-replay.md``. ``rank`` is another registration's exam on the same store
(H19, D221): what the models' answers hold beyond the facts they are shown. ``rank --cost`` draws
its names and prints the most it can cost, asking nothing; ``rank`` asks and, once nothing is
left, writes ``research/reports/analyst-adds-recent.md``; ``rank --report`` writes it again.

``read`` is the exam on companies' filings (H20, D235), free or not run. ``read --load`` brings its
files and the store up to yesterday, fixes the events of each part whose window is over and reads
their texts; ``read --allowance`` reads the free plan's calls a day; ``read`` asks what is left of
the reading due until the day's calls, or ``--minutes``, are spent; ``read --report`` makes that
reading once its day has come and writes ``research/reports/analyst-reads-events.md``.

Every command reads its locked pre-registration and refuses what it does not allow. None reads the
forward store or opens a broker session; ``load`` and ``read --load`` need ``SEC_USER_AGENT`` and
the network, ``probe``, ``run``, ``rank`` and ``read`` the providers' keys.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import argparse
import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, TextIO

import httpx

from ..config.schema import ObliskConfig
from ..env import repository_root, secret_reader
from ..errors import ObliskError, ReplayRefusedError
from ..research.data import Sources, http_fetch, yfinance_history
from ..research.prereg_forward_fund import ForwardFundSpec
from ..research.prereg_reading import AnalystReadingSpec
from ..research.prereg_replay import AnalystReplaySpec
from ..research.registry import Git
from ..research.replay.grade import Grader, ReplayBook, grade_replay
from ..research.replay.plan import sheet_dates
from ..research.replay.prices import Sessions, every_cohort, stock_histories, stored
from ..research.replay.probe import Question, draw
from ..research.replay.rank_grade import RankGrader
from ..research.replay.rank_report import cost_lines
from ..research.replay.rank_report import report_text as rank_report_text
from ..research.replay.rank_run import Ranker, check_models, prepare, probe_questions
from ..research.replay.rank_sheet import check_words
from ..research.replay.read_exam import make_reading
from ..research.replay.read_report import as_record
from ..research.replay.read_run import Reader, due_group, model_of, others_done, unfinished
from ..research.replay.read_sheet import check_words as check_reading_words
from ..research.replay.read_sources import Files, ReadingSources, asked_events, fix_parts
from ..research.replay.report import ledger_lines, report_text
from ..research.replay.run import Plan, Replayer, RunReport, plan_of
from ..research.replay.sources import ReplaySources, Span, http_download, span_of, universe_at
from ..scoreboard.rules import (
    RANKING_PATH,
    READING_FUND_PATH,
    READING_PATH,
    REPLAY_PATH,
    load_locked_fund,
    load_locked_ranking,
    load_locked_reading,
    load_locked_replay,
)
from ..store import open_replay_store
from ..store import reading as reading_repo
from ..store import replay as replay_repo
from ..store.db import Store
from ..store.replay import names
from ..store.worker import StoreWorker
from ..util.http import RetryPolicy
from ..util.timeutil import utc_now

if TYPE_CHECKING:
    from .app import Loaded

EXIT_OK = 0
EXIT_REFUSED = 1
REPORT_NAME = "analyst-replay.md"
RANK_REPORT_NAME = "analyst-adds-recent.md"
READ_REPORT_NAME = "analyst-reads-events.md"


def _in_checkout(path: Path) -> Path:
    """A locked pre-registration in the checkout this runs from (relative in an installed
    wheel, read from the working directory)."""
    root = repository_root()
    return path if root is None else root / path


def _prereg_path() -> Path:
    return _in_checkout(REPLAY_PATH)


def _context(loaded: Loaded) -> tuple[ObliskConfig, AnalystReplaySpec, Plan, Path]:
    settings = loaded.config.settings
    prereg = load_locked_replay(loaded.args.prereg)
    return settings, prereg.spec, plan_of(prereg.spec, settings), loaded.env.require_data_dir()


def _span(settings: ObliskConfig, plan: Plan) -> Span:
    return span_of(settings, [dates for _, dates in plan.segments], today=utc_now().date())


def _sessions(settings: ObliskConfig, span: Span) -> Sessions:
    return Sessions(settings.llm.replay.session_venue, span.sheets[0], span.until)


def _cohorts_in_memory(
    store: Store, settings: ObliskConfig, spec: AnalystReplaySpec, span: Span
) -> tuple[list[Any], dict[date, dict[str, str]]]:
    """Every closed cohort with its names' returns, and each sheet's companies by ticker."""
    histories = stock_histories(store)
    found = every_cohort(
        store,
        histories,
        sheets=span.sheets,
        sessions=_sessions(settings, span),
        horizon_sessions=spec.outcome.horizon_sessions,
        lookback_months=settings.llm.replay.filer_lookback_months,
        max_age_days=spec.outcome.max_mark_age_days,
        limit=spec.outcome.not_evaluable_cohort_share,
        until=span.until,
    )
    tickers = names(store)
    companies: dict[date, dict[str, str]] = {}
    for cohort in found:
        universe = universe_at(
            store, cohort.sheet, lookback_months=settings.llm.replay.filer_lookback_months
        )
        companies[cohort.sheet] = {
            ticker: universe[cik]
            for cik, name in tickers.items()
            if (ticker := name.ticker) is not None and cik in universe
        }
    return found, companies


def _questions(
    store: Store, settings: ObliskConfig, spec: AnalystReplaySpec, span: Span
) -> list[Question]:
    found, companies = _cohorts_in_memory(store, settings, spec, span)
    return draw(spec, found, companies)


def _go[T](work: Callable[[], Coroutine[Any, Any, T]]) -> T:
    return asyncio.run(work())


def _keys(loaded: Loaded, settings: ObliskConfig) -> dict[str, str | None]:
    read = secret_reader(loaded.env)
    return {name: read(provider.key_env) for name, provider in settings.llm.providers.items()}


async def _with_sources[S: ReplaySources, T](
    kind: type[S], loaded: Loaded, action: Callable[[S], Awaitable[T]]
) -> T:
    """The public sources open over the replay's store, for one piece of work."""
    settings, data_dir = loaded.config.settings, loaded.env.require_data_dir()
    policy = RetryPolicy.from_settings(settings.http)
    agent = loaded.env.sec_user_agent
    user_agent = None if agent is None else agent.get_secret_value()
    worker = StoreWorker(lambda: open_replay_store(settings, data_dir))
    try:
        timeout = httpx.Timeout(settings.research.data.timeout_seconds)
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            return await action(
                kind(
                    settings,
                    client=client,
                    policy=policy,
                    worker=worker,
                    user_agent=user_agent,
                    yahoo=yfinance_history,
                    research=Sources(http_fetch(client, policy), yfinance_history, None),
                    download=http_download(client, user_agent=user_agent),
                    work_dir=data_dir,
                    sleep=asyncio.sleep,
                    now=utc_now,
                )
            )
    finally:
        await worker.aclose()


def _load(loaded: Loaded, out: TextIO) -> int:
    """Fill the store. It asks no model, so it runs with models a replay would refuse."""
    settings, data_dir = loaded.config.settings, loaded.env.require_data_dir()
    spec = load_locked_replay(loaded.args.prereg).spec
    dates = [sheet_dates(spec, segment) for segment in spec.segments]
    span = span_of(settings, dates, today=utc_now().date())

    async def work() -> list[str]:
        done = await _with_sources(ReplaySources, loaded, lambda sources: sources.load(span))
        return [f"{step.step}: {step.rows} rows; {step.detail}" for step in done]

    for line in _go(work):
        print(line, file=out)
    with open_replay_store(settings, data_dir) as store:
        found, _ = _cohorts_in_memory(store, settings, spec, span)
        saved = replay_repo.record_cohorts(store, [stored(c) for c in found], at=utc_now())
        whole = sum(1 for c in found if c.benchmark is None)
    print(
        f"cohorts: {len(found)} sheet dates closed, {saved} stored now, {whole} not evaluable "
        "whole",
        file=out,
    )
    return EXIT_OK


def _replayer_run(
    loaded: Loaded, action: Callable[[Replayer, list[Question]], Coroutine[Any, Any, RunReport]]
) -> RunReport:
    settings, spec, plan, data_dir = _context(loaded)
    span = _span(settings, plan)
    with open_replay_store(settings, data_dir) as store:
        questions = _questions(store, settings, spec, span)
    keys = _keys(loaded, settings)

    async def work() -> RunReport:
        worker = StoreWorker(lambda: open_replay_store(settings, data_dir))
        try:
            async with httpx.AsyncClient() as client:
                replayer = Replayer(
                    settings, plan, client=client, worker=worker, keys=keys, now=utc_now
                )
                return await action(replayer, questions)
        finally:
            await worker.aclose()

    return _go(work)


def _summary(report: RunReport, out: TextIO) -> None:
    for line in report.lines:
        print(line, file=out)
    print(
        f"done {report.done}, already held {report.skipped}, interrupted {report.interrupted}; "
        f"cost {report.cost_usd:.4f} USD",
        file=out,
    )


def _probe(loaded: Loaded, out: TextIO) -> int:
    try:
        report = _replayer_run(loaded, lambda r, q: r.probe(q))
    except ObliskError as exc:
        print(f"refused: {exc}", file=out)
        return EXIT_REFUSED
    _summary(report, out)
    return EXIT_OK


def _run(loaded: Loaded, out: TextIO) -> int:
    try:
        report = _replayer_run(loaded, lambda r, q: r.run(q))
    except ObliskError as exc:
        print(f"refused: {exc}", file=out)
        return EXIT_REFUSED
    _summary(report, out)
    return EXIT_OK


def graded_book(settings: ObliskConfig, plan: Plan, store: Store) -> ReplayBook:
    """The replay graded on its store, as of today's prices."""
    span = _span(settings, plan)
    grader = Grader(
        store,
        settings,
        plan.spec,
        histories=stock_histories(store),
        cohorts=replay_repo.cohorts(store),
        sessions=_sessions(settings, span),
    )
    return grade_replay(store, settings, plan, grader=grader, prices_end=span.until)


def _report(loaded: Loaded, out: TextIO) -> int:
    try:
        settings, spec, plan, data_dir = _context(loaded)
    except ObliskError as exc:
        print(f"refused: {exc}", file=out)
        return EXIT_REFUSED
    with open_replay_store(settings, data_dir) as store:
        book = graded_book(settings, plan, store)
    text = report_text(book, spec, as_of=utc_now().date())
    _write_report(loaded, REPORT_NAME, text, out)
    return EXIT_OK


def _write_report(loaded: Loaded, name: str, text: str, out: TextIO) -> None:
    path = Git(loaded.args.prereg).root / loaded.config.settings.research.reports_dir / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    print(text, file=out)
    print(f"written to {path}", file=out)


def _rank(loaded: Loaded, out: TextIO) -> int:
    try:
        return _exam(loaded, out)
    except ObliskError as exc:
        print(f"refused: {exc}", file=out)
        return EXIT_REFUSED


def _exam(loaded: Loaded, out: TextIO) -> int:
    """The exam (H19): its names drawn, then its cost, its run or its report."""
    settings = loaded.config.settings
    prereg = load_locked_ranking(loaded.args.prereg)
    spec = prereg.spec
    check_words(prereg.body)
    check_models(spec, settings)
    data_dir = loaded.env.require_data_dir()
    today = utc_now().date()
    sessions = Sessions(settings.llm.replay.session_venue, spec.dates.before.first, today)

    def tell(line: str) -> None:
        print(line, file=out, flush=True)

    def opened() -> Store:
        return open_replay_store(settings, data_dir)

    with opened() as store:
        prepare(store, settings, spec, tell=tell)
        histories = stock_histories(store)
        questions = probe_questions(store, spec, histories=histories, sessions=sessions)
    keys = _keys(loaded, settings)

    async def ask() -> str | None:
        """The cost, or the run unless only the report is asked for; what is left to ask."""
        worker = StoreWorker(opened)
        try:
            async with httpx.AsyncClient() as client:
                ranker = Ranker(
                    settings, spec, client=client, worker=worker, keys=keys, now=utc_now, tell=tell
                )
                if loaded.args.cost:
                    later = {
                        prices.from_day
                        for model in spec.models
                        if (prices := settings.llm.models[model.name].later_prices) is not None
                        and prices.from_day > today
                    }
                    quotes = [
                        quote
                        for day in sorted({today, *later})
                        for quote in await ranker.quotes(questions, on=day)
                    ]
                    spent = await worker.run(replay_repo.replay_spend)
                    for line in cost_lines(quotes, spent=spent, cap=settings.llm.replay.max_usd):
                        tell(line)
                    tell("nothing was asked")
                elif not loaded.args.report:
                    done = await ranker.run(questions)
                    tell(
                        f"asked {done.asked}, invalid {done.invalid}, refused by the provider "
                        f"{done.refused}; cost {done.cost_usd:.4f} USD"
                    )
                return await ranker.unfinished(questions)
        finally:
            await worker.aclose()

    left = _go(ask)
    if loaded.args.cost:
        return EXIT_OK
    if left is not None:
        raise ReplayRefusedError(
            f"the exam is not finished ({left}): no result is shown before the last question is "
            "asked; run `obliskiq research replay rank` again"
        )
    with opened() as store:
        grader = RankGrader(store, settings, spec, histories=histories, sessions=sessions)
        text = rank_report_text(grader.grade(questions), spec, as_of=today)
    _write_report(loaded, RANK_REPORT_NAME, text, out)
    return EXIT_OK


def _read(loaded: Loaded, out: TextIO) -> int:
    """The exam on companies' filings (H20): its files, its allowance, its run or its reading."""
    settings, args = loaded.config.settings, loaded.args

    def tell(line: str) -> None:
        print(line, file=out, flush=True)

    try:
        prereg = load_locked_reading(args.prereg)
        # Registered before the exam asks anything (D242): without it nothing is asked or read.
        forward = load_locked_fund(args.prereg.with_name(READING_FUND_PATH.name)).spec
        check_reading_words(prereg.body)
        model_of(prereg.spec, settings)
        data_dir = loaded.env.require_data_dir()
        if args.load:
            return _read_load(loaded, prereg.spec, data_dir, tell)
        if args.report:
            return _read_report(loaded, prereg.spec, forward, data_dir, out)
        others_done(repository_root())
        return _read_ask(loaded, prereg.spec, data_dir, tell)
    except ObliskError as exc:
        print(f"refused: {exc}", file=out)
        return EXIT_REFUSED


def _read_load(
    loaded: Loaded, spec: AnalystReadingSpec, data_dir: Path, tell: Callable[[str], None]
) -> int:
    settings = loaded.config.settings

    async def refresh(sources: ReadingSources) -> Files:
        files = sources.bind(spec)
        for step in await sources.refresh(today=utc_now().date()):
            tell(f"{step.step}: {step.rows}; {step.detail}")
        return files

    files = _go(lambda: _with_sources(ReadingSources, loaded, refresh))
    with open_replay_store(settings, data_dir) as store:
        fix_parts(store, files, spec, now=utc_now(), tell=tell)
        events = asked_events(store, spec)

    async def texts(sources: ReadingSources) -> int:
        sources.bind(spec)
        return await sources.texts(events, tell=tell)

    failed = _go(lambda: _with_sources(ReadingSources, loaded, texts))
    if failed:
        raise ReplayRefusedError(f"{failed} of {len(events)} filings were not read: load again")
    tell(f"the texts of the {len(events)} filings to ask about are held")
    return EXIT_OK


def _read_ask(
    loaded: Loaded, spec: AnalystReadingSpec, data_dir: Path, tell: Callable[[str], None]
) -> int:
    """The free plan's allowance, or the run until the day's calls or the time are spent."""
    settings, args = loaded.config.settings, loaded.args
    until = None if args.minutes is None else utc_now() + timedelta(minutes=args.minutes)

    async def ask() -> None:
        worker = StoreWorker(lambda: open_replay_store(settings, data_dir))
        try:
            async with httpx.AsyncClient() as client:
                reader = Reader(
                    settings,
                    spec,
                    client=client,
                    worker=worker,
                    keys=_keys(loaded, settings),
                    now=utc_now,
                    tell=tell,
                    until=until,
                )
                if args.allowance:
                    calls = await reader.allowance()
                    enough = calls >= spec.question.least_calls_a_day
                    tell(
                        f"the free plan gives {calls} calls a day or more: "
                        + (
                            "enough"
                            if enough
                            else "too few, the exam is not run and the owner is told"
                        )
                    )
                    return
                done = await reader.run()
                tell(
                    f"asked {done.asked}, invalid {done.invalid}, refused by the provider "
                    f"{done.refused}, at no cost"
                )
                if done.over is not None:
                    tell(done.over)
        finally:
            await worker.aclose()

    _go(ask)
    if args.allowance:
        return EXIT_OK
    with open_replay_store(settings, data_dir) as store:
        group = due_group(store, spec)
        if group is not None:
            left = unfinished(store, spec, settings.llm.models[spec.model.name].model_id, group)
            due = spec.group(group)
            tell(
                f"left to ask before the {due.reading} reading: {left}"
                if left is not None
                else f"every event of the {due.reading} reading has been asked: it is made from "
                f"{due.read_from.isoformat()} (obliskiq research replay read --report)"
            )
    return EXIT_OK


def _read_report(
    loaded: Loaded,
    spec: AnalystReadingSpec,
    forward: ForwardFundSpec,
    data_dir: Path,
    out: TextIO,
) -> int:
    """Make the reading due, once, and write every one made so far."""
    settings = loaded.config.settings
    files = Files(data_dir / settings.llm.replay.reading.files_dir)
    today = utc_now().date()

    def write(store: Store) -> None:
        made = reading_repo.reports(store, spec.id)
        if made:
            _write_report(loaded, READ_REPORT_NAME, "\n".join(r.report for r in made), out)

    with open_replay_store(settings, data_dir) as store:
        try:
            made = make_reading(store, settings, spec, forward, files=files, today=today)
        except ReplayRefusedError:
            write(store)  # what was read before stands, and is written again
            raise
        reading_repo.record_report(store, spec.id, as_record(made, spec, as_of=today))
        write(store)
    return EXIT_OK


def replay_ledger(loaded: Loaded) -> list[str]:
    """The replay's lines beside the forward ledger; a plain line when it has not run."""
    settings = loaded.config.settings
    data_dir = loaded.env.require_data_dir()
    if not (data_dir / settings.llm.replay.store_file).exists():
        return ledger_lines("no replay run (obliskiq research replay)")
    try:
        prereg = load_locked_replay(_prereg_path())
        plan = plan_of(prereg.spec, settings)
    except ObliskError as exc:
        return ledger_lines(f"not graded: {exc}")
    with open_replay_store(settings, data_dir) as store:
        if not replay_repo.units(store):
            return ledger_lines("no replayed sheet yet (obliskiq research replay run)")
        return ledger_lines(graded_book(settings, plan, store))


def add_replay_commands(actions: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    replay = actions.add_parser(
        "replay", help="the analyst replayed after its models' training cutoff (H15)"
    )
    steps = replay.add_subparsers(dest="replay_action", required=True, metavar="STEP")
    for name, help_text, handler in (
        ("load", "fill the replay's store from the SEC and Yahoo (network)", _load),
        ("probe", "ask each replayed model the memory probe (paid calls)", _probe),
        ("run", "replay every segment on every sheet, after the probe (paid calls)", _run),
        ("report", "grade the replayed calls and write the report", _report),
    ):
        parser = steps.add_parser(name, help=help_text)
        parser.add_argument(
            "--prereg", type=Path, default=_prereg_path(), help="the locked pre-registration"
        )
        parser.set_defaults(handler=handler)
    rank = steps.add_parser(
        "rank", help="ask the models what they add to simple facts (H19; calls a provider may bill)"
    )
    rank.add_argument(
        "--prereg",
        type=Path,
        default=_in_checkout(RANKING_PATH),
        help="the locked pre-registration",
    )
    only = rank.add_mutually_exclusive_group()
    only.add_argument("--cost", action="store_true", help="print the most it can cost; ask nothing")
    only.add_argument("--report", action="store_true", help="write the report again; ask nothing")
    rank.set_defaults(handler=_rank)
    read = steps.add_parser(
        "read", help="ask a free model to read companies' filings (H20); ask what is left today"
    )
    read.add_argument(
        "--prereg",
        type=Path,
        default=_in_checkout(READING_PATH),
        help="the locked pre-registration",
    )
    read.add_argument("--minutes", type=int, default=None, help="stop asking after this long")
    step = read.add_mutually_exclusive_group()
    step.add_argument(
        "--load",
        action="store_true",
        help="bring files and closes up to date, fix the events, read their texts; ask nothing",
    )
    step.add_argument(
        "--allowance", action="store_true", help="read the free plan's calls a day; ask nothing"
    )
    step.add_argument("--report", action="store_true", help="make the reading due; ask nothing")
    read.set_defaults(handler=_read)
