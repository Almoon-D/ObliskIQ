"""The exam on companies' filings (H20), before any question: its locked registration, the events,
their facts, prices and texts, each part of them fixed once, and the public files they come from.
The rules are held to the exploration's, whose hashes the registration fixes.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import bisect
import dataclasses
import hashlib
import importlib.util
import json
import math
import pickle
import re
import shutil
import sys
import zipfile
from collections import Counter
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError
from reading_rig import (
    EURO,
    FIRST_LAST,
    FUND,
    LAST_SESSION,
    MODEL,
    NOW,
    SECOND_LAST,
    SESSIONS,
    World,
    another,
    build,
    small_forward,
    small_front,
    small_spec,
    world,
)

from obliskiq.config import ObliskConfig
from obliskiq.errors import DataSourceError, PreregistrationError, ReplayRefusedError, UpstreamError
from obliskiq.research.data import Sources
from obliskiq.research.prereg import FORWARD_KINDS, AnalystReadingPrereg, load_any
from obliskiq.research.prereg_forward_fund import ForwardFundSpec
from obliskiq.research.prereg_reading import FACTS, KINDS, RULE_FILES, AnalystReadingSpec
from obliskiq.research.registry import file_sha256
from obliskiq.research.replay import read_events, read_panel
from obliskiq.research.replay.read_events import (
    Company,
    Event,
    Filed,
    Found,
    Insiders,
    Purchase,
    events_of,
    read_companies,
    read_insiders,
    read_stated,
)
from obliskiq.research.replay.read_panel import Priced, Prices
from obliskiq.research.replay.read_run import model_of
from obliskiq.research.replay.read_sheet import check_words, chosen, event_messages
from obliskiq.research.replay.read_sources import (
    Files,
    ReadingSources,
    asked_events,
    closes_until,
    fix_parts,
    memory_questions,
    not_ready,
    open_prices,
    outcomes,
    quarter_end,
    read_world,
    ticker_on,
)
from obliskiq.research.replay.read_text import (
    Document,
    filing_text,
    parse_index,
    purchase_lines,
    results_before,
)
from obliskiq.research.replay.sources import Loaded
from obliskiq.scoreboard.rules import (
    RANKING_PATH,
    READING_FUND_PATH,
    READING_PATH,
    load_locked_fund,
    load_locked_reading,
)
from obliskiq.store import Store, open_replay_store
from obliskiq.store import reading as reading_repo
from obliskiq.store import stocks as stocks_repo
from obliskiq.store.reading import ReadingEvent
from obliskiq.store.worker import StoreWorker
from obliskiq.util.http import RetryPolicy

EXPLORED = Path("research") / "explore" / "special_situations"


@pytest.fixture(scope="module")
def locked(repo_root: Path) -> AnalystReadingSpec:
    return load_locked_reading(repo_root / READING_PATH).spec


@pytest.fixture(scope="module")
def spec(repo_root: Path) -> AnalystReadingSpec:
    return small_spec(repo_root)


@pytest.fixture(scope="module")
def built(
    tmp_path_factory: pytest.TempPathFactory, shipped_settings: ObliskConfig, spec: Any
) -> Path:
    """The world on disk, its parts fixed. Read only."""
    folder = tmp_path_factory.mktemp("reading")
    build(folder, shipped_settings, spec)
    return folder


@pytest.fixture
def files(built: Path) -> Files:
    return Files(built / "reading")


@pytest.fixture
def held(built: Path, tmp_path: Path, shipped_settings: ObliskConfig) -> Iterator[Store]:
    """The world's store with its parts fixed, a copy of its own."""
    for path in built.glob("*.sqlite3*"):
        shutil.copy(path, tmp_path / path.name)
    with open_replay_store(shipped_settings, tmp_path) as store:
        yield store


@pytest.fixture
def seeded(tmp_path: Path, shipped_settings: ObliskConfig) -> Iterator[Store]:
    """The world's names and closes, nothing fixed."""
    with open_replay_store(shipped_settings, tmp_path) as store:
        world().seed(store)
        yield store


# ── the registration ──


def test_the_locked_registration_is_what_the_code_asks(
    repo_root: Path, locked: AnalystReadingSpec, shipped_settings: ObliskConfig
) -> None:
    prereg = load_locked_reading(repo_root / READING_PATH)
    check_words(prereg.body)
    model = model_of(locked, shipped_settings)
    assert (model.model_id, model.effort) == ("gemma-4-31b-it", "high")
    assert (locked.model.name, locked.id, locked.hypothesis) == (
        MODEL,
        "analyst-reads-events",
        "H20",
    )
    assert (locked.group("all").last_filed, locked.group("all").read_from) == (
        date(2026, 10, 30),
        date(2027, 2, 8),
    )
    assert locked.group("small").value_under_usd == 2_000_000_000
    assert (locked.first_check_seed, locked.question.least_calls_a_day) == (17, 100)
    assert shipped_settings.llm.replay.max_usd == 0  # free, or not run


def test_the_rules_are_the_ones_the_registration_hashes(
    repo_root: Path, locked: AnalystReadingSpec
) -> None:
    """The exploration the tests below compare with is the text that was registered."""
    for name in RULE_FILES:
        text = (repo_root / EXPLORED / name).read_bytes()
        assert hashlib.sha256(text).hexdigest() == locked.events.sha256[name], name


def _set(path: str, value: Any) -> Callable[[dict[str, Any]], None]:
    def change(data: dict[str, Any]) -> None:
        *parents, last = path.split(".")
        for key in parents:
            data = data[int(key) if key.isdigit() else key]
        data[last] = value

    return change


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (_set("events.kinds", list(KINDS[1:])), "the kinds are"),
        (_set("events.sha256", {"events.py": "0" * 64}), "the hashes are those of"),
        (_set("events.first", date(2025, 1, 31)), "after the model's training cutoff"),
        (_set("model.weights_public_from", date(2025, 9, 1)), "public inside the window"),
        (_set("groups.0.read_from", FIRST_LAST), "after its last filing"),
        (_set("groups.0.value_under_usd", "2e9"), "a value they stay under, and only they"),
        (_set("groups.1.value_under_usd", None), "a value they stay under, and only they"),
        (_set("groups.1.last_filed", FIRST_LAST), "takes later filings"),
        (_set("groups.0.reading", "second"), "the first reading is of all the companies"),
        (_set("question.first_check.min_valid", 5), "more valid answers than it has events"),
        (_set("question.first_check.order", "at random"), "should match pattern"),
        (_set("question.facts", list(FACTS[1:])), "in that order"),
        (_set("question.event_words", {"spin": "a spin-off"}), "every kind of event has its words"),
        (_set("outcome.beside_sessions", [20, 65]), "not one of those beside it"),
        (_set("statistic.theta", {"all": "0.097"}), "theta is given for both groups"),
        (_set("power.go_on_at_theta", {"small": "0.8"}), "the power is given for both groups"),
        (_set("statistic.cleared_of", ["kind"]), "cleared of the month, the kind, the industry"),
        (_set("probe.questions_a_call", 5), "12 questions a quarter are not whole calls"),
        (_set("probe.control_quarters", ["2025Q1"]), "the control quarters end before"),
        (_set("probe.sessions", 20), "about the outcome's own horizon"),
        (_set("readings", ["go_on", "stop"]), "the readings are"),
        (_set("never", ["capital"] * 9), "the exam reaches none of"),
        (_set("max_usd", "1"), "less than or equal to 0"),
    ],
)
def test_the_registration_refuses_an_incoherent_text(
    repo_root: Path, change: Callable[[dict[str, Any]], None], message: str
) -> None:
    data = small_front(repo_root)
    change(data)
    with pytest.raises(ValidationError, match=message):
        AnalystReadingSpec.model_validate(data)


def test_another_kind_or_an_unlocked_text_is_refused(repo_root: Path, tmp_path: Path) -> None:
    with pytest.raises(PreregistrationError, match="the exam on companies' filings"):
        load_locked_reading(repo_root / RANKING_PATH)
    assert isinstance(load_any(repo_root / READING_PATH), FORWARD_KINDS)
    assert AnalystReadingPrereg in FORWARD_KINDS
    copied = tmp_path / READING_PATH.name
    text = (repo_root / READING_PATH).read_bytes()
    copied.write_bytes(text)
    with pytest.raises(PreregistrationError, match="no readable lock"):
        load_locked_reading(copied)
    lock = (repo_root / READING_PATH).with_suffix(".lock").read_text(encoding="utf-8")
    copied.with_suffix(".lock").write_text(lock, encoding="utf-8")
    assert load_locked_reading(copied).spec.hypothesis == "H20"
    copied.write_bytes(text + b"\n")
    with pytest.raises(PreregistrationError, match="not the text its lock records"):
        load_locked_reading(copied)


# ── the second comparison with the fund (D242) ──


def test_the_second_comparison_is_registered_against_this_exam(
    repo_root: Path, locked: AnalystReadingSpec
) -> None:
    prereg = load_locked_fund(repo_root / READING_FUND_PATH)
    spec = prereg.spec
    assert isinstance(prereg, FORWARD_KINDS)
    assert (spec.hypothesis, spec.yardstick_of.preregistration) == (
        locked.hypothesis,
        READING_PATH.name,
    )
    assert spec.yardstick_of.sha256 == file_sha256(repo_root / READING_PATH)
    assert spec.rule.cleared_of == locked.statistic.cleared_of[1:]  # all but the month
    assert spec.outcome.min_picks_graded == locked.outcome.min_graded
    assert (spec.trials_added, spec.calls_added) == (0, 0)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (_set("rule.cleared_of", ["kind"]), "cleared of the kind, the industry and every fact"),
        (_set("rule.compared_with", "every_one"), "that_day_included"),
        (_set("rule.known_on.spin", "filing_date"), "entry"),
        (_set("rule.least_events", 0), "greater than 0"),
        (_set("answers.beats", "always"), "mean_above_zero"),
        (_set("groups", ["all"]), "made of both groups"),
        (_set("beside", ["picks"]), "the figures given beside it are"),
        (_set("never", ["capital"] * 9), "what it never touches are"),
        (_set("real_money_needs", ["this_one"]), "Field required"),
        (_set("power.beats_at_theta", {"all": "0.28"}), "the power is given for both groups"),
        (_set("power.beats_at_the_bar", {"all": "0.98"}), "the power is given for both groups"),
        (_set("trials_added", 1), "should be 0"),
    ],
)
def test_the_second_comparison_refuses_an_incoherent_text(
    repo_root: Path, change: Callable[[dict[str, Any]], None], message: str
) -> None:
    data = small_forward(repo_root, "0" * 64)
    change(data)
    with pytest.raises(ValidationError, match=message):
        ForwardFundSpec.model_validate(data)


# ── the events and the prices are the exploration's ──


class _Serial:
    """The exploration's pool of processes, in this one."""

    def __init__(self, *_: object) -> None: ...
    def __enter__(self) -> _Serial:
        return self

    def __exit__(self, *_: object) -> None: ...
    def map(self, work: Callable[..., Any], *of: list[Any]) -> list[Any]:
        return [work(*one) for one in zip(*of, strict=True)]


def explored(repo_root: Path, name: str) -> Any:
    found = importlib.util.spec_from_file_location(
        f"special_{name}", repo_root / EXPLORED / f"{name}.py"
    )
    assert found is not None
    assert found.loader is not None
    module = importlib.util.module_from_spec(found)
    sys.modules[found.name] = module
    found.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def theirs(built: Path, repo_root: Path) -> Iterator[tuple[dict[str, Any], Path]]:
    """What the exploration's own events script writes from the same files."""
    folder = built / "reading"
    hits = [
        row
        for path in sorted((folder / "search").iterdir())
        for row in json.loads(path.read_text())
    ]
    (folder / "search.pkl").write_bytes(pickle.dumps(hits))
    script = explored(repo_root, "events")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(script, "ProcessPoolExecutor", _Serial)
        patch.setattr(sys, "argv", ["events.py", str(folder)])
        script.main()
    yield pickle.loads((folder / "events.pkl").read_bytes()), folder
    (folder / "search.pkl").unlink()
    (folder / "events.pkl").unlink()


def test_the_events_are_the_exploration_s(theirs: Any, files: Files) -> None:
    expected, _ = theirs
    found = read_world(files)
    assert [(e.kind, e.cik, e.filed, e.accession) for e in found.events] == [
        (row["kind"], row["cik"], row["day"], row["accession"]) for row in expected["events"]
    ]
    assert {event.kind for event in found.events} == set(KINDS)
    left_out = {4000, 4001, 4002, 4003, 4004}
    assert not left_out & {event.cik for event in found.events}
    kept = {event.cik for event in found.events}
    stated = read_stated(files.companyfacts, kept)
    assert stated == {cik: expected["companies"][cik]["stated"] for cik in kept}
    assert found.companies.keys() >= kept


def test_the_prices_facts_and_outcomes_are_the_exploration_s(
    theirs: Any, files: Files, seeded: Store, tmp_path: Path, repo_root: Path,
    shipped_settings: ObliskConfig,
) -> None:  # fmt: skip
    expected, folder = theirs
    (path,) = tmp_path.glob(f"{Path(shipped_settings.llm.replay.store_file).stem}*3")
    script = explored(repo_root, "panel")
    made = read_world(files)
    companies = {event.cik: made.companies[event.cik] for event in made.events}
    stated = read_stated(files.companyfacts, companies)
    mine = open_prices(seeded, files, companies, made.insiders, until=LAST_SESSION)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("warnings.filters", [("ignore", None, Warning, None, 0)])
        prices = script.Prices(folder, path, expected["companies"], expected["symbols"])
        rows = [script.priced(event, prices) for event in expected["events"]]
    names = {"last_month": "month"}
    sources = Counter()
    for event, row in zip(made.events, rows, strict=True):
        found = mine.priced(event, stated[event.cik], horizons=(20, 65, 130), wait=10)
        assert (found.source, found.price, found.entry) == (
            row["source"],
            row.get("price"),
            row.get("entry"),
        ), event
        assert found.facts == {
            fact: row[names.get(fact, fact)] for fact in FACTS if names.get(fact, fact) in row
        }
        assert {h for h in (20, 65, 130) if f"own_{h}" in row} == found.paths.keys()
        for horizon, way in found.paths.items():
            assert (way.end, way.growth, way.own, way.stopped) == (
                row[f"end_{horizon}"],
                row[f"growth_{horizon}"],
                pytest.approx(row[f"own_{horizon}"], abs=1e-9),
                row[f"stopped_{horizon}"],
            )
        sources[found.source] += 1
        assert script.tradeable(row) == (
            found.price is not None
            and found.price >= 1
            and found.facts.get("traded", 70_000) >= 70_000
        )
    assert min(sources[source] for source in ("listed", "gone", None)) > 0
    prices.db.close()


# ── a point in time ──


def _fixed(store: Store, spec: AnalystReadingSpec) -> list[ReadingEvent]:
    return [
        dataclasses.replace(event, event_id=0)
        for event in reading_repo.events(store, spec.id, "check", "first", "second")
    ]


def test_what_is_published_after_the_filing_changes_no_question(
    tmp_path: Path, held: Store, spec: AnalystReadingSpec, shipped_settings: ObliskConfig
) -> None:
    """Every price, volume, reported value, filing and purchase dated after a day is changed: the
    questions of that day and before it stay the same, letter by letter."""
    cut = date(2025, 6, 13)
    later = another()
    for made in later.companies.values():
        for bar in made.bars:
            if bar.session > cut:
                bar.close, bar.volume = bar.close * 3, bar.volume * 9
                bar.change = 0.04 if bar.change is not None else None
        for n in range(2):
            later.file(made, "8-K", cut + timedelta(days=n + 1), "2.02")
    later.reported = date(2025, 6, 16)
    later.failed = [
        (day, *rest[:-1], "999") if day > cut else (day, *rest) for day, *rest in later.failed
    ]  # type: ignore[misc]
    for day in later.off:
        if day > cut:
            later.off[day] = [(symbol, volume * 9) for symbol, volume in later.off[day]]
    for bought in later.bought:
        if bought.day > cut:
            bought.trades, bought.symbol = [("P", "9999", "99")], "OTHER"
    folder = tmp_path / "later"
    folder.mkdir()
    files = later.write(folder / "reading")
    with open_replay_store(shipped_settings, folder) as store:
        later.seed(store)
        fix_parts(store, files, spec, now=NOW, tell=lambda _: None)
        after = _fixed(store, spec)
    before = _fixed(held, spec)

    def questions(events: list[ReadingEvent]) -> list[Any]:
        return [
            (event, event_messages(event, "text", words=spec.question.event_words))
            for event in events
            if event.filed <= cut and event.kind not in ("spin", "exit")
        ]

    assert questions(before) == questions(after)
    assert len(questions(before)) > 80
    assert before != after


def test_a_reported_value_counts_from_the_day_it_was_filed(files: Files, seeded: Store) -> None:
    made = read_world(files)
    prices = open_prices(seeded, files, made.companies, made.insiders, until=LAST_SESSION)
    event = Event("buyback", 1001, date(2025, 5, 5), "x")
    rows = [("2025-05-06", "2025-04-20", 5e9), ("2024-11-01", "2024-10-20", 1e6)]
    told = {"EntityCommonStockSharesOutstanding": rows, "StockholdersEquity": rows}
    found = prices.priced(event, told, horizons=(65,), wait=10)
    assert found.price is not None
    assert found.facts["value"] == 1e6 * found.price
    assert found.facts["book"] == 1e6 / found.facts["value"]
    next_day = dataclasses.replace(event, filed=date(2025, 5, 6))
    known = prices.priced(next_day, told, horizons=(65,), wait=10)
    assert known.facts["value"] == pytest.approx(5e9 * (known.price or 0))


# ── prices ──


def opened(store: Store, files: Files, **changes: Any) -> Prices:
    made = read_world(files)
    return open_prices(
        store, files, made.companies, made.insiders, until=changes.get("until", LAST_SESSION)
    )


def test_a_ticker_another_company_took_gives_no_price_of_its_past(
    seeded: Store, files: Files
) -> None:
    day = date(2025, 5, 5)
    with seeded.transaction():
        seeded.execute(
            "INSERT INTO stock_names (ticker, cik, name, exchange, venue, known_at) "
            "VALUES ('LAB', 9001, 'The new one', 'Nasdaq', 'XNAS', '2025-05-05T22:00:00Z')"
        )
    prices = opened(seeded, files)
    old, new = prices.listed(1001), prices.listed(9001)
    assert old is not None
    assert new is not None
    n = prices.at[day]
    assert not math.isnan(old.close[n - 1])
    assert math.isnan(old.close[n])
    assert math.isnan(new.close[n - 1])
    assert not math.isnan(new.close[n])


def test_a_share_with_hardly_a_close_is_not_read_and_a_store_without_closes_is_refused(
    seeded: Store, files: Files, tmp_path: Path, shipped_settings: ObliskConfig
) -> None:
    prices = opened(seeded, files, until=SESSIONS[3])
    assert prices.n == 4
    assert prices.listed(1001) is None
    empty = tmp_path / "empty"
    empty.mkdir()
    with open_replay_store(shipped_settings, empty) as store:
        with pytest.raises(DataSourceError, match="holds no close of AAPL"):
            opened(store, files)
        assert closes_until(store) is None
        with pytest.raises(ReplayRefusedError, match="no closes are held"):
            outcomes(store, files, small_spec(Path(__file__).parents[2]), [])


def test_the_lines_of_the_public_files_that_cannot_be_read_are_left(
    seeded: Store, tmp_path: Path
) -> None:
    """A trailer, a price that is no number, a day without a session, another day's volume."""
    fails, volume = tmp_path / "f.zip", tmp_path / "20250303.txt"
    lines = [
        "head",
        "20250304|C|G9|1|GAMMA NINE|1.5",
        "20250304|C|G9|1|GAMMA NINE",
        "20250305|C|G9|1|GAMMA NINE|.",
        "20250305|C|G9|1|GAMMA NINE|0",
        "20200305|C|G9|1|GAMMA NINE COM|7",  # before the first session
        "20250306|D|G9|1|GAMMA NINE COM|15.6",  # ten times, another number: a reverse split
        "20250307|E|G9|1|GAMMA NINE COM|22.0",  # not a whole number of times
    ]
    with zipfile.ZipFile(fails, "w") as archive:
        archive.writestr("f.txt", "\n".join(lines))
    volume.write_text("head\n20250303|G9|1|0|1000|Q\n20250304|G9|1|0|5|Q\n20250303|G9\n")
    (tmp_path / "20250302.txt").write_text("20250302|G9|1|0|5|Q\n")  # a Sunday
    company = Company("Gamma Nine", (), "3571", "", ("G-9",), False)
    unknown = Company("Gamma Ten", (), "3571", "", (), False)
    prices = Prices(
        seeded,
        fails=[fails],
        volume=[volume, tmp_path / "20250302.txt"],
        companies={9: company, 10: unknown},
        symbols={},
        until=LAST_SESSION,
    )
    share = prices.gone(9, date(2025, 3, 3))
    assert share is not None
    n = prices.at[date(2025, 3, 3)]
    assert (share.symbol, share.close[n], share.close[n + 2]) == ("G9", 1.5, 15.6)
    assert share.growth[n + 2] == pytest.approx(math.log(1.04))
    assert share.growth[n + 3] == pytest.approx(math.log(22 / 15.6))
    assert share.volume[n] == pytest.approx(1000 * read_panel.OFF_EXCHANGE)
    assert math.isnan(share.volume[n + 1])
    assert prices.gone(9, date(2025, 3, 3)) is share
    assert prices.gone(10, date(2025, 3, 3)) is None
    assert prices.priced(Event("sale", 10, date(2025, 3, 3), "x"), {}, horizons=(5,), wait=2) == (
        Priced(None)
    )
    late = Event("sale", 9, date(2025, 3, 20), "x")
    assert prices.priced(late, {}, horizons=(5,), wait=2) == Priced("gone", "G9")


# ── reading the SEC's files ──


def _submissions(path: Path, record: object) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("CIK0000000005.json", json.dumps(record))
    return path


def test_a_company_that_is_not_there_is_left_and_a_broken_one_is_refused(tmp_path: Path) -> None:
    path = _submissions(tmp_path / "s.zip", {"name": "Five"})
    assert read_companies(path, [4]) == ({}, [])
    with pytest.raises(DataSourceError, match="not a company's submissions"):
        read_companies(path, [5])


def test_a_company_is_called_by_the_name_it_had_that_day() -> None:
    former = (("Second Inc", date(2025, 3, 3)), ("First Inc", date(2020, 1, 1)), ("Ever", None))
    company = Company("Third Inc", former, "", "", (), False)
    assert company.name_on(date(2019, 5, 1)) == "First Inc"
    assert company.name_on(date(2025, 3, 3)) == "Second Inc"
    assert company.name_on(date(2025, 3, 4)) == "Third Inc"


@pytest.mark.parametrize(
    ("announced", "items", "sic", "kind"),
    [
        ("buyback", {"8.01"}, "2834", "buyback"),
        ("buyback", {"8.01", "2.02"}, "2834", "buyback_results"),
        ("buyback", {"5.02"}, "2834", None),
        ("exit", {"1.03", "5.01"}, "2834", "exit"),
        ("exit", {"1.03"}, "2834", None),
        ("exit", {"3.03"}, "2834", None),
        ("sale_closed", {"2.01"}, "2834", "sale"),
        ("sale_closed", {"1.01"}, "2834", None),
        ("sale_closed", {"2.01"}, "6798", None),
        ("sale_agreed", {"1.01"}, "2834", "sale"),
        ("sale_agreed", {"1.01", "2.02"}, "2834", None),
        ("sale_agreed", {"2.01"}, "2834", None),
    ],
)
def test_what_an_8k_is_by_its_items(
    announced: Any, items: set[str], sic: str, kind: str | None, repo_root: Path
) -> None:
    assert read_events.of_an_8k(announced, frozenset(items), sic) == kind
    assert explored(repo_root, "events").of_an_8k(announced, items, sic) == kind


def test_an_event_waits_after_another_of_its_kind(repo_root: Path) -> None:
    company = Company("One", (), "2834", "", ("ONE",), False)
    filings = [Filed(1, "10-K", date(2024, 1, 2), frozenset(), "k")]
    days = [date(2022, 12, 1), date(2025, 1, 2), date(2025, 6, 30), date(2025, 7, 1)]
    hits = [
        Found("buyback", f"a{n}", (1,), day, frozenset({"8.01"}), "8-K")
        for n, day in enumerate(days)
    ]
    contract = dataclasses.replace(hits[1], accession="c", document_type="EX-10.1")
    stranger = dataclasses.replace(hits[1], ciks=(2,))
    found = events_of({1: company}, filings, [*hits, contract, stranger], {})
    assert [event.accession for event in found] == ["a1", "a3"]
    # A cluster counts its wait from the last one, not from the one kept.
    buys = {
        1: {
            (date(2025, 1, 2) + timedelta(days=90 * n + k), str(k), f"{n}{k}")
            for n in range(4)
            for k in range(3)
        }
    }
    assert [event.accession for event in events_of({1: company}, filings, [], buys)] == ["02"]


def test_the_insiders_files(files: Files) -> None:
    found = read_insiders(files.every("insiders"))
    mine = next(b for b in world().bought if b.cik == 1000)
    assert ("LAA", mine.day) in found.symbols[1000]
    assert all(symbol != "NONE" for symbol, _ in found.symbols[1000])
    held = found.purchases[mine.accession]
    assert held == [
        Purchase(mine.day, "Director", 1000.0, 12.5),
        Purchase(mine.day, "Director", None, 12.5),
    ]
    assert mine.accession in {accession for _, _, accession in found.buys[1000]}
    cheap = next(b for b in world().bought if b.cik == 2000)
    assert cheap.accession not in found.purchases  # a dollar's worth is no purchase


# ── the text ──


def test_the_documents_of_a_filing(repo_root: Path) -> None:
    page = world().index_page(world().companies[1000].filings[2][3])
    assert parse_index(page) == [Document("main.htm", "8-K"), Document("ex99.htm", "EX-99.1")]
    with pytest.raises(DataSourceError, match="lists no documents"):
        parse_index("<html>Not found</html>")
    empty = '<table summary="Document Format Files"><tr><td>1</td></tr></table>'
    with pytest.raises(DataSourceError, match="no document that can be read"):
        parse_index(empty)
    viewer = page.replace("/Archives/edgar/data/1/main.htm", "/ix?doc=/Archives/edgar/a/main.htm")
    assert parse_index(viewer)[0].name == "main.htm"


def event(kind: str = "buyback", **fields: Any) -> ReadingEvent:
    base = ReadingEvent(
        kind=kind,
        cik=5,
        filed=date(2025, 5, 5),
        accession="0001-25-000005",
        company="Five & Co",
        ticker="FIV",
        industry="Boxes",
        sic="2650",
        source="listed",
        price=10.0,
        facts={"value": 1e9, "traded": 1e6},
    )
    return dataclasses.replace(base, **fields)


class Shelf:
    """A filing's documents: name, type and text."""

    def __init__(self, *documents: tuple[str, str, str]) -> None:
        self.read: list[str] = []
        self._documents = documents

    async def __call__(self, cik: int, accession: str, name: str) -> str:
        assert cik == 5
        self.read.append(name)
        if name == f"{accession}-index.html":
            rows = "".join(
                f"<tr><td>{n}</td><td></td><td><a href='x' href=\"/a/{name}\">x</a></td>"
                f"<td>{kind}</td><td>1</td></tr>"
                for n, (name, kind, _) in enumerate(self._documents, start=1)
            )
            return f'<table summary="Document Format Files">{rows}</table>'
        return next(text for held, _, text in self._documents if held == name)


SHELF = (
    ("main.htm", "8-K", "<p>The report</p>"),
    ("ex10.htm", "EX-10.1", "<p>A contract</p>"),
    ("ex991.htm", "EX-99.1", "<p>First</p>"),
    ("ex992.htm", "EX-99.2", "<p>The second one</p>"),
)


@pytest.mark.parametrize(
    ("kind", "shelf", "text"),
    [
        ("buyback", SHELF, "The report\n\nFirst\n\nThe second one"),
        ("exit", SHELF[:2], "The report"),
        ("merger", SHELF, "The report"),
        ("tender_target", SHELF, "The report"),
        ("spin", SHELF, "The second one"),
        ("tender_own", SHELF[:2], "The report"),
    ],
)
async def test_each_kind_shows_its_documents(kind: str, shelf: Any, text: str) -> None:
    assert await filing_text(event(kind), Shelf(*shelf), characters=1000) == text


async def test_the_text_is_cut_and_no_more_is_read_than_needed() -> None:
    shelf = Shelf(*SHELF)
    assert await filing_text(event(), shelf, characters=13) == "The report\n\nF"
    assert "ex992.htm" not in shelf.read
    with pytest.raises(DataSourceError, match="holds no text"):
        await filing_text(event(), Shelf(("a.htm", "8-K", "<p> </p>")), characters=13)


async def test_a_cluster_shows_its_purchases_then_the_last_results() -> None:
    bought = "Filed 2025-05-05: Director bought 10 shares at USD 1.00, value USD 10"
    alone = event("cluster", purchases=bought)
    assert await filing_text(alone, Shelf(), characters=1000) == bought
    results = event("cluster", purchases=bought, results="0001-25-000001")
    text = await filing_text(results, Shelf(*SHELF), characters=1000)
    assert text == f"{bought}\n\nFirst\n\nThe second one"  # not the report
    assert await filing_text(results, Shelf(*SHELF[:2]), characters=1000) == bought


def test_a_purchase_s_line_names_nobody() -> None:
    day = date(2025, 5, 5)
    insiders = Insiders()
    for n, (when, trades) in enumerate(
        (
            (day, [Purchase(day, "Director", 1000.0, 12.5)]),
            (day - timedelta(days=30), [Purchase(day, "Officer (CEO)", None, 2.0)]),
            (day - timedelta(days=31), [Purchase(day, "Officer (CFO)", 1.0, 2.0)]),
            (day + timedelta(days=1), [Purchase(day, "Officer (CTO)", 1.0, 2.0)]),
            (day - timedelta(days=2), [Purchase(day, "Director", 3.0, None)]),
        )
    ):
        insiders.buys[5].add((when, "a person", f"a{n}"))
        insiders.purchases[f"a{n}"] = trades
    assert purchase_lines(insiders, 5, day).splitlines() == [
        "Filed 2025-04-05: Officer (CEO) bought not given shares at USD 2.00, value not given",
        "Filed 2025-05-03: Director bought 3 shares at not given, value not given",
        "Filed 2025-05-05: Director bought 1,000 shares at USD 12.50, value USD 12,500",
    ]


def test_the_results_a_cluster_shows_are_the_newest_of_its_hundred_days() -> None:
    day = date(2025, 5, 5)

    def filed(back: int, accession: str, form: str = "8-K", items: str = "2.02") -> Filed:
        return Filed(5, form, day - timedelta(days=back), frozenset({items}), accession)

    many = [filed(101, "old"), filed(100, "a"), filed(3, "b"), filed(-1, "later")]
    many += [filed(1, "none", items="8.01"), filed(1, "form", form="10-Q")]
    assert results_before(many, day) == "b"
    assert results_before(many[:1], day) is None


# ── the parts, fixed once ──


def test_each_part_is_fixed_once_and_when_its_files_are_whole(
    seeded: Store, files: Files, spec: AnalystReadingSpec, tmp_path: Path
) -> None:
    said: list[str] = []
    partial = Files(tmp_path / "reading")
    shutil.copytree(files.folder, partial.folder, dirs_exist_ok=True)
    third, fourth = partial.path("insiders/2025q3_form345.zip"), "insiders/2025q4_form345.zip"
    third.unlink()
    assert fix_parts(seeded, partial, spec, now=NOW, tell=said.append) == []
    assert said == [
        "the events of the first reading are not fixed yet: the SEC has not published its "
        "insiders' file of 2025q3 yet (about a week after the quarter ends)"
    ]
    assert asked_events(seeded, spec) == []
    shutil.copy(files.path(third.relative_to(partial.folder).as_posix()), third)
    partial.path(fourth).unlink()
    assert fix_parts(seeded, partial, spec, now=NOW, tell=said.append) == ["check", "first"]
    first = reading_repo.events(seeded, spec.id, "first")
    assert {len(asked_events(seeded, spec))} == {4 + len(chosen(first, spec))}
    shutil.copy(files.path(fourth), partial.path(fourth))
    assert fix_parts(seeded, partial, spec, now=NOW, tell=said.append) == ["second"]
    assert reading_repo.events(seeded, spec.id, "first") == first
    assert fix_parts(seeded, partial, spec, now=NOW, tell=said.append) == []
    assert reading_repo.fixed_parts(seeded, spec.id) == {"check", "first", "second"}
    second = reading_repo.events(seeded, spec.id, "second")
    assert all(FIRST_LAST < event.filed <= SECOND_LAST for event in second)
    asked = asked_events(seeded, spec)
    assert len(asked) == len({event.event_id for event in asked})
    small = [event for event in second if event.facts.get("value", math.inf) < 2e9]
    assert {event.event_id for event in second} - {event.event_id for event in asked} == {
        event.event_id for event in second if event not in small
    }


def test_a_part_waits_for_closes_that_reach_it(files: Files) -> None:
    last = date(2025, 8, 29)
    assert "the closes held end before" in str(not_ready(files, last, until=None))
    assert "the closes held end before" in str(not_ready(files, last, until=date(2025, 8, 28)))
    assert not_ready(files, last, until=last) is None


def test_what_is_kept_of_an_event(held: Store, spec: AnalystReadingSpec, files: Files) -> None:
    events = reading_repo.events(held, spec.id, "first")
    cluster = next(e for e in events if (e.kind, e.cik) == ("cluster", 1004))
    assert cluster.purchases is not None
    assert len(cluster.purchases.splitlines()) == 6  # three buyers, two purchases each
    assert all(event.purchases is None for event in events if event.kind != "cluster")
    assert {event.results is None for event in events if event.kind == "cluster"} == {True, False}
    gone = next(event for event in events if event.cik == 2002)
    assert (gone.source, gone.ticker, gone.company) == ("gone", "(NYSE:G2)", "Oldname2 Ltd")
    unpriced = [event for event in events if event.price is None]
    assert {(event.kind, event.source) for event in unpriced} == {
        ("buyback", None),
        ("spin", "listed"),  # it already traded
    }
    listed = next(event for event in events if event.cik == 1001)
    assert (listed.ticker, listed.industry) == ("LAB", "Industry 3571 & Co")
    insiders = read_insiders(files.every("insiders"))
    assert ticker_on(insiders, 1000, date(2024, 1, 1), "otherwise") == "otherwise"


def test_the_memory_questions_are_of_companies_with_an_event_in_the_quarter(
    held: Store, spec: AnalystReadingSpec, files: Files
) -> None:
    drawn = reading_repo.questions(held, spec.id)
    assert Counter(q.quarter for q in drawn) == {"2024Q1": 12, "2025Q1": 12, "2025Q2": 12}
    events = {(e.ticker, e.filed): e for e in reading_repo.events(held, spec.id, "check", "first")}
    assert all((q.ticker, q.sheet_date) in events for q in drawn)
    assert len({(q.quarter, q.ticker) for q in drawn}) == len(drawn)
    made = next(m for m in world().companies.values() if m.tickers == [drawn[0].ticker])
    days = [bar.session for bar in made.bars]
    entry = bisect.bisect_right(days, drawn[0].sheet_date)
    assert drawn[0].rose == (made.bars[entry + 65].close > made.bars[entry].close)
    rows = [(e, Priced("listed", paths={})) for e in events.values()]
    with pytest.raises(
        ReplayRefusedError, match="too few companies for the memory questions of 20"
    ):
        memory_questions(rows, spec)


# ── the files read and the store brought up to date ──


class Rig:
    """The exam's sources over the made-up world's servers."""

    def __init__(self, settings: ObliskConfig, worker: StoreWorker, folder: Path) -> None:
        self.world: World = another()
        self.asked: list[str] = []
        self.answers: dict[str, httpx.Response] = {}
        self.now = NOW
        self.slept: list[float] = []
        self.settings, self.worker, self.folder = settings, worker, folder
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self._serve))
        self.yahoo: Callable[..., Any] = self.world.yahoo
        self.sources = self._sources()

    def _serve(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(str(request.url))
        for part, response in self.answers.items():
            if part in str(request.url):
                return response
        return self.world.serve(request)

    async def _sleep(self, seconds: float) -> None:
        self.slept.append(seconds)

    async def _download(self, url: str, path: Path) -> None:
        response = await self.client.get(url)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(response.content)

    def _sources(self) -> ReadingSources:
        return ReadingSources(
            self.settings,
            client=self.client,
            policy=dataclasses.replace(RetryPolicy.from_settings(self.settings.http), retries=0),
            worker=self.worker,
            user_agent="research test@example.com",
            yahoo=lambda *of: self.yahoo(*of),
            research=Sources(self._fetch, lambda *of: self.yahoo(*of), None),
            download=self._download,
            work_dir=self.folder,
            sleep=self._sleep,
            now=lambda: self.now,
        )

    async def _fetch(self, url: str, **_: Any) -> Any:
        raise AssertionError(url)

    def read(self, what: str) -> list[str]:
        return [url for url in self.asked if what in url]


@pytest.fixture
async def rig(
    tmp_path: Path, shipped_settings: ObliskConfig, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Rig]:
    llm = shipped_settings.llm
    settings = shipped_settings.model_copy(update={"llm": llm})

    async def rates(self: ReadingSources, span: Any) -> Any:
        del self, span
        return Loaded("rates", 0, "held")

    monkeypatch.setattr(ReadingSources, "_fx", rates)
    worker = StoreWorker(lambda: open_replay_store(settings, tmp_path))
    made = Rig(settings, worker, tmp_path)
    yield made
    await made.client.aclose()
    await worker.aclose()


async def test_every_file_and_close_is_read_once_and_the_parts_come_out_the_same(
    rig: Rig, spec: AnalystReadingSpec, held: Store, shipped_settings: ObliskConfig
) -> None:
    files = rig.sources.bind(spec)
    done = {step.step: step.rows for step in await rig.sources.refresh(today=NOW.date())}
    assert (done["bulk files"], done["form indexes"]) == (2, 14)
    periodic = [m for m in world().companies.values() if m.listed and m.filings]
    assert done["names"] == len(periodic) - 1  # one files no periodic report
    ours = {p.relative_to(files.folder).as_posix() for p in files.folder.rglob("*") if p.is_file()}
    assert ours == world().files.keys()
    whole = world().files[f"closes/{FUND}.csv"].decode().split()
    assert files.closes(FUND).read_text().split() == [day for day in whole if day >= "2022-12-01"]
    searched = json.loads(files.path("search/2025_2.json").read_text())
    assert sorted(searched) == sorted(json.loads(world().files["search/2025_2.json"]))

    first = len(rig.asked)
    again = {step.step: step.rows for step in await rig.sources.refresh(today=NOW.date())}
    assert len(rig.asked) - first == 2  # the two pages that list files
    assert again["closes"] == again["volume"] == again["phrases"] == again["names"] == 0

    with open_replay_store(shipped_settings, rig.folder) as store:
        assert closes_until(store) == NOW.date() - timedelta(days=1)
        fix_parts(store, files, spec, now=NOW, tell=lambda _: None)
        mine, expected = _fixed(store, spec), _fixed(held, spec)
        assert [(e.accession, e.source, e.ticker) for e in mine] == [
            (e.accession, e.source, e.ticker) for e in expected
        ]
        for one, other in zip(mine, expected, strict=True):
            assert one.price == pytest.approx(other.price)
            assert one.facts == pytest.approx(other.facts)


async def test_a_quarter_not_over_is_read_again_and_new_sessions_are_added(
    rig: Rig, spec: AnalystReadingSpec, shipped_settings: ObliskConfig
) -> None:
    rig.sources.bind(spec)
    rig.now = datetime(2026, 5, 9, 12, tzinfo=UTC)
    await rig.sources.refresh(today=rig.now.date())
    rig.asked.clear()
    symbols: list[tuple[str, date]] = []

    def yahoo(symbol: str, start: date, end: date) -> Any:
        symbols.append((symbol, start))
        return rig.world.yahoo(symbol, start, end)

    rig.yahoo, rig.now = yahoo, NOW
    done = {step.step: step.rows for step in await rig.sources.refresh(today=NOW.date())}
    assert [url[-20:] for url in rig.read("full-index")] == ["x/2026/QTR2/master.gz"[-20:]]
    assert {re.sub(".*startdt=([0-9-]+).*", r"\1", url) for url in rig.read("efts")} == {
        "2026-04-01"
    }
    assert not rig.read("submissions.zip")  # the last window over is the one it covered
    assert done["volume"] == 15
    asked = {symbol for symbol, _ in symbols}
    assert {start for symbol, start in symbols if symbol not in (FUND, EURO)} == {
        date(2026, 4, 28)  # ten days before the last one held
    }
    assert done["closes"] == 15 * (len(asked) - 2)
    with open_replay_store(shipped_settings, rig.folder) as store:
        assert set(stocks_repo.last_sessions(store).values()) == {LAST_SESSION}


async def test_a_share_that_stopped_trading_is_asked_no_more(
    rig: Rig, spec: AnalystReadingSpec
) -> None:
    rig.sources.bind(spec)
    stopped = next(m for m in rig.world.companies.values() if m.cik == 1001)
    stopped.bars = [bar for bar in stopped.bars if bar.session < date(2026, 3, 2)]
    never = next(m for m in rig.world.companies.values() if m.cik == 1002)
    never.bars = []
    rig.now = datetime(2026, 5, 9, 12, tzinfo=UTC)
    await rig.sources.refresh(today=rig.now.date())
    asked: list[str] = []

    def yahoo(symbol: str, start: date, end: date) -> Any:
        asked.append(symbol)
        return rig.world.yahoo(symbol, start, end)

    rig.yahoo, rig.now = yahoo, NOW
    await rig.sources.refresh(today=NOW.date())
    assert "LAA" in asked
    assert not {"LAB", "LAC"} & set(asked)


async def test_a_close_that_cannot_be_read_waits_and_many_stop_the_load(
    rig: Rig, spec: AnalystReadingSpec
) -> None:
    rig.sources.bind(spec)
    broken = {"LAB"}

    def yahoo(symbol: str, start: date, end: date) -> Any:
        if symbol in broken:
            raise OSError("no answer")
        return rig.world.yahoo(symbol, start, end)

    rig.yahoo = yahoo
    done = {step.step: step for step in await rig.sources.refresh(today=NOW.date())}
    assert done["closes"].detail.endswith("shares asked for, 1 not read")
    broken.clear()
    done = {step.step: step for step in await rig.sources.refresh(today=NOW.date())}
    assert done["closes"].detail == "1 shares asked for, 0 not read"
    assert done["closes"].rows == len(SESSIONS)


@pytest.mark.parametrize(
    ("answer", "message"),
    [("nothing", "throttled: .* names answered nothing"), ("error", "shares could not be read")],
)
async def test_yahoo_answering_nothing_is_no_closes(
    rig: Rig, spec: AnalystReadingSpec, answer: str, message: str
) -> None:
    rig.sources.bind(spec)

    def yahoo(symbol: str, start: date, end: date) -> Any:
        if symbol in (FUND, EURO):
            return rig.world.yahoo(symbol, start, end)
        if answer == "error":
            raise OSError("no answer")
        return rig.world.yahoo("unknown", start, end)

    rig.yahoo = yahoo
    with pytest.raises(DataSourceError, match=message):
        await rig.sources.refresh(today=NOW.date())
    with open_replay_store(rig.settings, rig.folder) as store:
        assert closes_until(store) is None


@pytest.mark.parametrize(
    ("url", "response", "message"),
    [
        ("fails-deliver-data", httpx.Response(200, text="<html></html>"), "lists no file"),
        ("CNMSshvol20250303", httpx.Response(500), "answered HTTP 500"),
        ("efts.sec.gov", httpx.Response(200, json={"hits": []}), "answered another shape"),
        ("QTR2/master.gz", httpx.Response(404), "answered HTTP 404"),
    ],
)
async def test_a_source_that_fails_stops_the_load(
    rig: Rig, spec: AnalystReadingSpec, url: str, response: httpx.Response, message: str
) -> None:
    rig.sources.bind(spec)
    rig.answers[url] = response
    with pytest.raises((DataSourceError, UpstreamError), match=message):
        await rig.sources.refresh(today=NOW.date())
    rig.answers.clear()
    await rig.sources.refresh(today=NOW.date())  # and the next load goes on


async def test_a_day_without_a_session_has_no_volume_and_stops_nothing(
    rig: Rig, spec: AnalystReadingSpec
) -> None:
    rig.sources.bind(spec)
    rig.answers["CNMSshvol20250304"] = httpx.Response(403)
    await rig.sources.refresh(today=NOW.date())
    held = {path.stem for path in (rig.folder / "reading" / "volume").iterdir()}
    assert "20250303" in held
    assert "20250304" not in held


async def test_a_fund_without_closes_stops_the_load(rig: Rig, spec: AnalystReadingSpec) -> None:
    rig.sources.bind(spec)
    rig.yahoo = lambda _, start, end: rig.world.yahoo("unknown", start, end)
    with pytest.raises(DataSourceError, match=r"Yahoo answered no close of EUNL\.DE"):
        await rig.sources.refresh(today=NOW.date())


async def test_the_texts_are_read_once_and_one_that_fails_stops_no_other(
    rig: Rig, spec: AnalystReadingSpec, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.sources.bind(spec)
    monkeypatch.setattr("obliskiq.research.replay.read_sources.TOLD_EVERY", 5)
    files = world().write(rig.folder / "reading")
    with open_replay_store(rig.settings, rig.folder) as store:
        world().seed(store)
        fix_parts(store, files, spec, now=NOW, tell=lambda _: None)
        events = asked_events(store, spec)
    said: list[str] = []
    lost = next(event for event in events if event.kind == "buyback")
    rig.answers[f"{lost.accession}-index.html"] = httpx.Response(404)
    assert await rig.sources.texts(events, tell=said.append) == 1
    assert any(line.startswith(f"{lost.accession}: UpstreamError") for line in said)
    assert f"5 of {len(events)} filings read" in said
    rig.answers.clear()
    rig.asked.clear()
    assert await rig.sources.texts(events, tell=said.append) == 0
    assert len(rig.asked) == 3  # its index, the report and the release
    with open_replay_store(rig.settings, rig.folder) as store:
        text = reading_repo.text_of(store, lost.event_id)
        assert text == f"The 8-K of {lost.accession} & what it says.\n\nRelease of {lost.accession}"
        assert reading_repo.with_text(store) == {event.event_id for event in events}


def test_the_quarters_ends() -> None:
    assert [quarter_end(2025, n) for n in (1, 2, 3, 4)] == [
        date(2025, 3, 31),
        date(2025, 6, 30),
        date(2025, 9, 30),
        date(2025, 12, 31),
    ]


def test_a_file_is_written_whole_or_not_at_all(tmp_path: Path) -> None:
    files = Files(tmp_path / "reading")
    files.keep("search/2025_1.json", b"[]")
    (files.folder / "search" / "2025_2.json.part").write_bytes(b"[")
    assert [path.name for path in files.every("search")] == ["2025_1.json"]
