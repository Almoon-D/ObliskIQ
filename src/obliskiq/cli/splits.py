"""``obliskiq splits list`` and ``obliskiq splits settle``: the splits the bot learned of
(MASTER_PLAN §5.15, DECISIONS D232).

``list`` shows every recorded split and the securities nothing is decided on until it is known
whether they split. ``settle`` is the owner's word on one whose history IBKR restated by no split
the bot knows: how many new shares there are for how many old ones, or that they are the same
shares. A recorded split is never edited. Neither opens a broker session, so both are safe beside
a running service.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import argparse
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final, TextIO
from zoneinfo import ZoneInfo

from ..config.schema_share_changes import split_terms
from ..data.market.share_changes import settle
from ..data.market.targets import venue_of
from ..domain.share_change import UNEXPLAINED
from ..errors import StoreError
from ..store import open_store, repos
from ..store import share_changes as repo
from ..store.db import Store

if TYPE_CHECKING:
    from .app import Loaded

EXIT_OK = 0
OWNER_ACTOR = "owner (command line)"
#: What says that the shares are the ones they were.
SAME: Final = "same"


def _list(loaded: Loaded, out: TextIO) -> int:
    with open_store(loaded.config.settings, loaded.env.require_data_dir()) as store:
        changes = [change for found in repo.changes(store).values() for change in found]
        doubts = repo.open_doubts(store)
    for change in sorted(changes, key=lambda c: c.recorded_at):
        print(
            f"conid {change.conid}: {change.terms}, after the session of "
            f"{change.last_session.isoformat()}, recorded {change.recorded_at.isoformat()} by "
            f"{change.recorded_by}: {change.detail}",
            file=out,
        )
    for conid, doubt in doubts.items():
        waits = "waits for you" if doubt.kind == UNEXPLAINED else "ends by itself"
        print(f"conid {conid} is left alone ({waits}): {doubt.detail}", file=out)
    if not changes and not doubts:
        print("no split recorded and no share left alone", file=out)
    return EXIT_OK


def _zone(loaded: Loaded, store: Store, conid: int) -> ZoneInfo:
    settings = loaded.config.settings
    instrument = repos.get_instrument(store, conid, as_of=datetime.now(UTC).date())
    venue = None if instrument is None else venue_of(settings, instrument.listing_exchange)
    if venue is None:
        raise StoreError(f"nothing says where conid {conid} trades")
    return ZoneInfo(settings.venues[venue].timezone)


def _settle(loaded: Loaded, out: TextIO) -> int:
    args = loaded.args
    terms = None if args.terms == SAME else split_terms(args.terms)
    with open_store(loaded.config.settings, loaded.env.require_data_dir()) as store:
        if not args.confirm:
            doubt = repo.open_doubts(store).get(args.conid)
            print("nothing waits on it" if doubt is None else doubt.detail, file=out)
            print(
                "nothing was recorded: run the same command with --confirm to record it", file=out
            )
            return EXIT_OK
        change = settle(
            store,
            args.conid,
            terms,
            zone=_zone(loaded, store, args.conid),
            at=datetime.now(UTC),
            actor=OWNER_ACTOR,
        )
    if change is None:
        print(
            f"conid {args.conid}: the same shares as before; the bot decides on it again", file=out
        )
    else:
        print(
            f"conid {args.conid}: {change.terms}; its fills, levels and stops are on the new "
            "shares from now on",
            file=out,
        )
    return EXIT_OK


def _terms(text: str) -> str:
    if text != SAME:
        try:
            split_terms(text)
        except ValueError as error:
            raise argparse.ArgumentTypeError(str(error)) from None
    return text


def add_splits_commands(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    splits = commands.add_parser("splits", help="splits and reverse splits (MASTER_PLAN §5.15)")
    actions = splits.add_subparsers(dest="action", required=True, metavar="ACTION")
    listed = actions.add_parser("list", help="the splits recorded and the shares left alone")
    listed.set_defaults(handler=_list)
    said = actions.add_parser("settle", help="say what happened to the shares of a security")
    said.add_argument("conid", type=int, help="IBKR's id of the security")
    said.add_argument(
        "terms",
        type=_terms,
        help=f"new shares for old ones in lowest terms, such as 3:2, or '{SAME}'",
    )
    said.add_argument("--confirm", action="store_true", help="record it")
    said.set_defaults(handler=_settle)
