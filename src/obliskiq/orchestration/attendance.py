"""The service's attendance: when it was at its post, and how each stretch of it ended (MASTER_PLAN
§5.19, DECISIONS D257).

The promotion gate must tell a machine that was off, which costs a day, from a bot that fell, which
starts the clean days again. A stretch opens when the service starts and every heartbeat extends
it. It ends:

* ``stopped`` the moment the service is asked to stop, before the job in hand finishes, so a
  machine that does not wait for it still finds it written;
* ``died`` when the service itself breaks, ``stopped`` when what broke it is an outside service;
* ``asleep`` or ``hung`` when more than ``runtime.silent_after_minutes`` pass between two
  heartbeats: asleep if the machine was not running meanwhile, hung if it was;
* and when nothing closed it, by what the next start finds (:func:`how_it_ended`).

What nobody can show is the bot's fault: a stretch left open counts as ``off`` only if the machine
has started again since and the witness (``orchestration/witness.py``) still saw a live service at
its last look.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import asyncio
from dataclasses import replace
from datetime import timedelta

from .. import __version__
from ..logging_setup import get_logger
from ..store import Store
from ..store import stretches as repo
from ..store.stretches import Ending, Stretch
from ..store.worker import StoreWorker
from .clock import Clock
from .witness import GONE_LOOKS, LOOK_SECONDS, Seen, Witness, boot_id

log = get_logger("orchestration.attendance")

# VERIFY-LIVE(the machine's sleep and boot as the bot sees them): WSL2 takes both from Windows.
#: How much older than the last heartbeat the witness's last look may be and still be of it.
LOOK_SLACK = timedelta(seconds=LOOK_SECONDS * GONE_LOOKS)


def how_it_ended(
    left: Stretch, *, boot: str, seen: Seen | None, silent_after: timedelta
) -> tuple[Ending, str]:
    """How a stretch nobody closed ended, as the next start in ``boot`` finds it."""
    witnessed = seen is not None and seen.boot == left.boot and seen.at >= left.seen_at - LOOK_SLACK
    if witnessed and seen is not None:
        if seen.gone >= GONE_LOOKS:
            return Ending.DIED, "its process ended unasked and the machine stayed on"
        if seen.silent_seconds >= silent_after.total_seconds():
            silent = timedelta(seconds=round(seen.silent_seconds))
            return Ending.HUNG, f"no heartbeat for {silent} of a machine that was on"
    if left.boot == boot:
        return Ending.DIED, "its process ended unasked in a machine that has been on since"
    if not witnessed or seen is None:
        return Ending.DIED, "the machine started again and nothing shows the bot was alive until it"
    return Ending.OFF, f"the machine went off after {max(seen.at, left.seen_at).isoformat()}"


def close_left(store: Store, *, seen: Seen | None, silent_after: timedelta) -> Stretch | None:
    """The last stretch, closed if a dead process left it open. A start does it before all that
    may fail after it (the broker's login): a machine restarted because the bot was down would
    otherwise pass for one that went off under it."""
    left = repo.latest_stretch(store)
    if left is None or left.cause is not None:
        return left
    cause, detail = how_it_ended(left, boot=boot_id(), seen=seen, silent_after=silent_after)
    log.warning("a stretch was left open", extra={"cause": cause.value, "detail": detail})
    repo.end_stretch(store, left.stretch_id, cause=cause, detail=detail)
    return replace(left, cause=cause, detail=detail)


class Attendance:
    """Writes the running service's stretches. ``witness`` is ``None`` where nobody watches (a
    test, a single cycle): a stretch left open then reads as the bot's fault."""

    def __init__(
        self,
        worker: StoreWorker,
        *,
        clock: Clock,
        silent_after: timedelta,
        witness: Witness | None,
    ) -> None:
        self._worker = worker
        self._clock = clock
        self._silent = silent_after
        self._witness = witness
        self._stretch: Stretch | None = None
        self._beat_at = clock.now()
        self._beat_awake = clock.awake_seconds()

    async def _open(self) -> None:
        self._beat_at, self._beat_awake = self._clock.now(), self._clock.awake_seconds()
        self._stretch = await self._worker.run(
            repo.begin_stretch, at=self._beat_at, version=__version__, boot=boot_id()
        )

    async def _close(self, stretch: Stretch, cause: Ending, detail: str) -> Stretch | None:
        """Close ``stretch`` at its last heartbeat; itself when it ended by the bot's own fault."""
        log.warning("a stretch ended", extra={"cause": cause.value, "detail": detail})
        await self._worker.run(repo.end_stretch, stretch.stretch_id, cause=cause, detail=detail)
        return replace(stretch, cause=cause, detail=detail) if cause in repo.FELL else None

    async def begin(self) -> Stretch | None:
        """Open this process's stretch; the one before it, if it ended by the bot's own fault."""
        seen = None if self._witness is None else await asyncio.to_thread(self._witness.read)
        last = await self._worker.run(close_left, seen=seen, silent_after=self._silent)
        await self._open()
        if self._witness is not None:
            try:
                await asyncio.to_thread(self._witness.start)
            except OSError:  # without it a cut-off reads as the bot's fault, never the reverse
                log.exception("the witness could not be started")
        return last if last is not None and last.cause in repo.FELL else None

    async def beat(self) -> Stretch | None:
        """A heartbeat; the stretch it found ended by the bot's own fault, if it did."""
        stretch = self._stretch
        if stretch is None:  # asked to stop: the job in hand is finishing
            return None
        now, awake = self._clock.now(), self._clock.awake_seconds()
        if now - self._beat_at <= self._silent:
            await self._worker.run(repo.see_stretch, stretch.stretch_id, at=now)
            self._beat_at, self._beat_awake = now, awake
            return None
        ran = timedelta(seconds=round(awake - self._beat_awake))
        ended = (
            (Ending.HUNG, f"no heartbeat for {ran} of a machine that was on")
            if ran > self._silent
            else (Ending.ASLEEP, f"the machine slept until {now.isoformat()}")
        )
        self._stretch = None
        fell = await self._close(replace(stretch, seen_at=self._beat_at), *ended)
        await self._open()
        return fell

    async def end(self, cause: Ending, detail: str) -> None:
        """Close this process's stretch now, once."""
        stretch, self._stretch = self._stretch, None
        if stretch is not None:
            await self._worker.run(
                repo.end_stretch,
                stretch.stretch_id,
                cause=cause,
                detail=detail,
                at=self._clock.now(),
            )

    async def until_asked(self, stop: asyncio.Event) -> None:
        """Write the stop as soon as it is asked for."""
        await stop.wait()
        await self.end(Ending.STOPPED, "asked to stop")

    async def leave(self) -> None:
        if self._witness is not None:
            await asyncio.to_thread(self._witness.stop)
