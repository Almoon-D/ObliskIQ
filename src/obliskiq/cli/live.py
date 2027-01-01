"""``obliskiq live start`` and ``obliskiq live evidence``: the live account's own store
(MASTER_PLAN §5.12, §5.19; DECISIONS D246).

Both run with the paper account's settings, on its store, which they only read. ``start`` builds
the live account's store in another directory: the markets' data, the ideas and the forward
records, none of the paper account's orders, positions, cash or taxes, and what the promotion gate
says of the paper account's record. ``evidence`` reads that record again into a store already
started, for the days that passed since.

Neither opens a broker session, changes a mode or moves money: the live account's store starts in
shadow, and every level above it is the owner's command on it (``obliskiq mode set``). Both are
safe beside a running service.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import argparse
import shutil
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

from .. import __version__
from ..config.schema import ObliskConfig
from ..domain.thesis import SLOT_STATES
from ..errors import StoreError
from ..execution.modes import Modes
from ..scoreboard.service import Scoreboard
from ..store import open_store
from ..store import theses as thesis_repo
from ..store.db import Store
from ..store.live_store import (
    CARRIED,
    LEFT,
    LiveStart,
    PaperEvidence,
    copy_database,
    record_evidence,
    rows_in,
    start,
)
from ..store.worker import StoreWorker
from .scoreboard import marked, run_scoreboard

if TYPE_CHECKING:
    from .app import Loaded

EXIT_OK = 0
EXIT_INVALID = 1
OWNER_ACTOR = "owner (command line)"


def _refusal(loaded: Loaded, target: Path) -> str | None:
    """Why neither command may run from this environment towards ``target``."""
    if loaded.env.ibkr_profile == "live":
        return (
            "run it with the paper account's settings: it reads the paper account's store and "
            "writes the live account's"
        )
    if target.resolve() == loaded.env.require_data_dir().resolve():
        return f"{target} is the paper account's own directory: the live account needs another"
    return None


def _read(loaded: Loaded) -> PaperEvidence:
    async def work(board: Scoreboard, modes: Modes, _: StoreWorker) -> PaperEvidence:
        return await board.paper_evidence(await modes.current())

    return run_scoreboard(loaded, work)


def _evidence_lines(evidence: PaperEvidence) -> list[str]:
    lines = [
        "what the paper account's record shows today "
        + ("(enough for real money):" if evidence.passed else "(NOT enough for real money yet):"),
        *marked(evidence.criteria, unmeasured="UNMEASURED"),
    ]
    lines += [
        f"  the ideas of {model}: held on paper on {len(days)} days"
        for model, days in sorted(evidence.idea_days.items())
    ]
    return lines


def _plan(store: Store, now: datetime) -> list[str]:
    def listed(groups: Mapping[str, tuple[str, ...]]) -> list[str]:
        return [f"  {what}: {rows_in(store, tables)} rows" for what, tables in groups.items()]

    open_ideas = thesis_repo.theses(store, as_of=now.date(), states=SLOT_STATES)
    return [
        "goes to the live account's store:",
        *listed(CARRIED),
        "stays in the paper account's store, which is not changed:",
        *listed(LEFT),
        f"ideas open in the paper account, ended in the live account's store: {len(open_ideas)}"
        + (f" ({', '.join(t.ref for t in open_ideas)})" if open_ideas else ""),
    ]


def _beside(settings: ObliskConfig, paper: Path, target: Path) -> list[str]:
    """Copy the files beside the store that are no account's: the research prices (which fund
    follows its index best) and the owner's list of market incidents."""
    copied: list[str] = []
    for name, copy in (
        (settings.paths.research_database, copy_database),
        (settings.paths.manual_incidents, shutil.copy2),
    ):
        if (paper / name).exists() and not (target / name).exists():
            copy(paper / name, target / name)
            copied.append(f"copied {name}")
    return copied


def _start(loaded: Loaded, out: TextIO) -> int:
    target: Path = loaded.args.to.expanduser()
    refusal = _refusal(loaded, target)
    if refusal is not None:
        print(f"refused: {refusal}", file=out)
        return EXIT_INVALID
    settings = loaded.config.settings
    data_dir = loaded.env.require_data_dir()
    evidence = _read(loaded)
    now = datetime.now(UTC)
    with open_store(settings, data_dir) as paper:
        print("\n".join([*_plan(paper, now), *_evidence_lines(evidence)]), file=out)
        if not loaded.args.confirm:
            print(
                f"nothing was created: run the same command with --confirm to start {target}",
                file=out,
            )
            return EXIT_OK
        target.mkdir(parents=True, exist_ok=True)
        try:
            beside = _beside(settings, data_dir, target)
            done = start(
                paper,
                target / settings.paths.database,
                started=LiveStart(now, OWNER_ACTOR, __version__),
                evidence=evidence,
                busy_timeout_ms=settings.store.busy_timeout_ms,
                synchronous=settings.store.synchronous,
            )
        except StoreError as exc:
            print(f"refused: {exc}", file=out)
            return EXIT_INVALID
    print(
        "\n".join(
            [
                f"the live account's store is in {target}: {sum(done.rows.values())} rows, "
                f"{len(done.ended)} ideas ended",
                *beside,
                "nothing trades: it starts in shadow, which sends no order. Its settings file "
                f"needs OBLISK_DATA_DIR={target.resolve()} and OBLISK_IBKR_PROFILE=live, with the "
                "live account's own keys (docs/RUNBOOK.md, Prepare real money)",
            ]
        ),
        file=out,
    )
    return EXIT_OK


def _evidence(loaded: Loaded, out: TextIO) -> int:
    target: Path = loaded.args.to.expanduser()
    settings = loaded.config.settings
    refusal = _refusal(loaded, target)
    if refusal is None and not (target / settings.paths.database).exists():
        refusal = f"{target} holds no store (obliskiq live start creates it)"
    if refusal is not None:
        print(f"refused: {refusal}", file=out)
        return EXIT_INVALID
    evidence = _read(loaded)
    try:
        with (
            open_store(settings, loaded.env.require_data_dir()) as paper,
            open_store(settings, target) as live,
        ):
            looks = record_evidence(live, paper, evidence)
    except StoreError as exc:
        print(f"refused: {exc}", file=out)
        return EXIT_INVALID
    print("\n".join(_evidence_lines(evidence)), file=out)
    print(f"recorded in {target}, with {looks} new looks at the ideas' record", file=out)
    return EXIT_OK


def add_live_commands(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    live = commands.add_parser(
        "live", help="the live account's own store: start it and bring it the paper record"
    )
    actions = live.add_subparsers(dest="action", required=True, metavar="ACTION")
    begin = actions.add_parser(
        "start", help="build it from the paper account's, without its orders, cash or taxes"
    )
    begin.add_argument("--to", type=Path, required=True, help="the live account's new directory")
    begin.add_argument("--confirm", action="store_true", help="create it")
    begin.set_defaults(handler=_start)
    again = actions.add_parser(
        "evidence", help="read the paper account's record again into a store already started"
    )
    again.add_argument("--to", type=Path, required=True, help="the live account's directory")
    again.set_defaults(handler=_evidence)
