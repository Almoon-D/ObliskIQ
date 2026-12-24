"""``obliskiq alarm status`` and ``obliskiq alarm resume``: the off-hours alarm (MASTER_PLAN §5.11).

``status`` shows whether it is on, what its last look read of each security and what it holds.
``resume`` is the owner's early end of its holds, audited: the bot may buy again, and the same fall
does not hold buys a second time. Neither opens a broker session, so both are safe beside a running
service. Turning the alarm on or off is the setting ``market_alarm.enabled``.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import argparse
from datetime import UTC, datetime
from typing import TYPE_CHECKING, TextIO

from ..decision.market_alarm import market_hold
from ..store import market_alarm as repo
from ..store import open_store

if TYPE_CHECKING:
    from .app import Loaded

EXIT_OK = 0
OWNER_ACTOR = "owner (command line)"


def _status(loaded: Loaded, out: TextIO) -> int:
    settings = loaded.config.settings
    now = datetime.now(UTC)
    with open_store(settings, loaded.env.require_data_dir()) as store:
        looked = repo.readings(store)
        hold = market_hold(store, settings, at=now)
    if hold is None:
        print("the off-hours alarm is OFF: it watches and holds nothing", file=out)
    else:
        print("the off-hours alarm is on", file=out)
        for line in hold.lines() or ["it holds nothing now"]:
            print(line, file=out)
    if not looked:
        print("it has not looked yet", file=out)
        return EXIT_OK
    # It looks only while the service runs: an old look says so by its date.
    print(f"last look at {max(r.read_at for r in looked).isoformat()}:", file=out)
    for reading in looked:
        print(f"  {reading.name} ({reading.kind}) {reading.status}: {reading.detail}", file=out)
    return EXIT_OK


def _resume(loaded: Loaded, out: TextIO) -> int:
    settings = loaded.config.settings
    now = datetime.now(UTC)
    with open_store(settings, loaded.env.require_data_dir()) as store:
        if not loaded.args.confirm:
            hold = market_hold(store, settings, at=now)
            for line in [] if hold is None else hold.lines():
                print(line, file=out)
            print(
                "nothing was recorded: run the same command with --confirm to record it", file=out
            )
            return EXIT_OK
        ended = repo.release(store, at=now, actor=OWNER_ACTOR, reason=loaded.args.reason)
    if not ended:
        print("the alarm holds nothing: nothing to end", file=out)
        return EXIT_OK
    print(f"the alarm no longer holds buys for {', '.join(f.name for f in ended)}", file=out)
    return EXIT_OK


def add_alarm_commands(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    alarm = commands.add_parser("alarm", help="the off-hours alarm (MASTER_PLAN §5.11)")
    actions = alarm.add_subparsers(dest="action", required=True, metavar="ACTION")
    status = actions.add_parser("status", help="its last look and what it holds")
    status.set_defaults(handler=_status)
    resume = actions.add_parser("resume", help="end its holds before they end by themselves")
    resume.add_argument("--reason", required=True, help="why (audited)")
    resume.add_argument("--confirm", action="store_true", help="record it")
    resume.set_defaults(handler=_resume)
