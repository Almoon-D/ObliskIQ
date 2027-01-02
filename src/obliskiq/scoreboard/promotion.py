"""The operational promotion ladder L0 → L3 (MASTER_PLAN §5.19; ``config/defaults/scoreboard.yaml``
``promotion``).

* **L0 shadow**: the default.
* **L1 paper**: clean trading days of shadow, each with its daily reset re-logged unattended, and
  no stuck intent.
* **L2 live-small**: weeks of clean trading days of paper, order success and slippage inside
  their bounds, the breaker, kill and cash-flow drills passed, on a capped book whose stated
  size opens one normal idea within the thesis book's cost ceiling (DECISIONS D216).
* **L3 live**: months of live-small with their clean trading days, a monthly scoreboard report,
  the owner's command.

**The live account has a store of its own** (``store/live_store.py``, DECISIONS D246), which the
paper account's record reaches as the gate read it there (:func:`paper_record`). On it there is no
paper level:

* **live-small** needs that record passed and read lately, some clean trading days in a row of
  shadow on the live account itself, and the capital, read with the live account's own settings;
* **after a stand-down to shadow** the way back is to the level the account fell from, after a
  clean whole trading day (``promotion.return_days``) with the breaker reset.

The criteria are operational, not alpha: a pass says the machine ran cleanly, never that it
earns anything. Every criterion is passed, failed or **unmeasured**; an unmeasured one fails the
level, so **promotion never passes on missing data**. Which days are clean, and which faults start
their count again, is ``clean_days.py``'s (DECISIONS D257). The days of paper and of live-small
need not be in a row: a day the machine was off adds nothing and takes nothing. Those the live
account asks before money is at stake must be: what they show is that somebody will be there to
look after it. Every upgrade is still an owner command (``obliskiq mode set``); this module only
says whether the level's criteria are met.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from ..capital.entry import Criterion
from ..capital.viability import FirstIdea
from ..config.schema_scoreboard import PromotionConfig
from ..decision.breakers import BREAKER_ACTOR
from ..domain.orders import ExecutionMode, ModeChange, ReconcileStatus, fallen_from
from ..execution.modes import RECORDED_LATE
from ..store.live_store import LiveStart, PaperEvidence
from ..store.scoreboard import DRILL_KINDS, Drill
from .clean_days import Record, clean_days, other_cycles
from .tca import TcaReport

MONTHS_PER_YEAR = 12
TRADING_DAYS_PER_WEEK = 5
TRADING_DAYS_PER_MONTH = 21
#: The command of the monthly scoreboard run (``orchestration/jobs.py``).
MONTHLY_REPORT_COMMAND = "scoreboard:monthly"


@dataclass(frozen=True, slots=True)
class Verdict:
    """Whether ``target``'s criteria are met; an unmeasured criterion fails it."""

    target: ExecutionMode
    criteria: tuple[Criterion, ...]

    @property
    def passed(self) -> bool:
        return bool(self.criteria) and all(c.passed is True for c in self.criteria)

    def summary(self) -> str:
        if self.passed:
            return f"{self.target.value}: every criterion is met"
        failing = [c.name for c in self.criteria if c.passed is not True]
        return f"{self.target.value}: not met ({', '.join(failing)})"


@dataclass(frozen=True, slots=True)
class Evidence(Record):
    """What the store says about the current mode's period, read at ``now``. ``live_start`` and
    ``paper`` are the live account's store's: when it was started and what the paper account's
    said of its record (both ``None`` on any other)."""

    stuck_intents: int
    placed: int
    filled: int
    tca: TcaReport | None
    drills: tuple[Drill, ...]
    capped_book: bool
    first_idea: FirstIdea
    hard_breaker_tripped: bool
    live_start: LiveStart | None = None
    paper: PaperEvidence | None = None


def next_level(evidence: Evidence) -> ExecutionMode | None:
    """The level the account would go up to; ``None`` at the top of the ladder. On the live
    account's store, from shadow, the one a stand-down left or the first."""
    if evidence.live_start is not None and evidence.mode is ExecutionMode.SHADOW:
        return fallen_from(evidence.changes) or ExecutionMode.LIVE_SMALL
    return {
        ExecutionMode.SHADOW: ExecutionMode.PAPER,
        ExecutionMode.PAPER: ExecutionMode.LIVE_SMALL,
        ExecutionMode.LIVE_SMALL: ExecutionMode.LIVE,
    }.get(evidence.mode)


def mode_since(changes: Sequence[ModeChange], mode: ExecutionMode) -> datetime | None:
    """When the account last entered ``mode`` and has stayed in it since; ``None`` when the audit
    does not show it entering (the initial mode has no change to date it from)."""
    if not changes or changes[-1].to_mode is not mode:
        return None
    return changes[-1].at


def record_since(changes: Sequence[ModeChange], mode: ExecutionMode) -> datetime | None:
    """When the account's record of ``mode`` begins. Outside paper it is the last entry into the
    mode. Paper keeps its record through a stand-down and back (the owner's, or the service's
    after failed cycles, which are judged day by day): only one of the hard breaker, or one the
    store could not record at the time, ends it."""
    since = mode_since(changes, mode)
    if mode is not ExecutionMode.PAPER or since is None:
        return since
    back = len(changes) - 1
    while back > 1:
        stood_down = changes[back - 1]
        if (
            changes[back - 2].to_mode is not mode
            or stood_down.to_mode is not ExecutionMode.SHADOW
            or stood_down.actor == BREAKER_ACTOR
            or stood_down.reason.startswith(RECORDED_LATE)
        ):
            break
        back -= 2
    return changes[back].at


def _months_between(first: datetime, last: datetime) -> int:
    months = (last.year - first.year) * MONTHS_PER_YEAR + last.month - first.month
    return months - (1 if last.day < first.day else 0)


def _standing(evidence: Evidence) -> list[Criterion]:
    """What must hold now, whatever the days before it."""
    read = [c for c in evidence.checks if c.status is not ReconcileStatus.INCOMPLETE]
    last = read[-1] if read else None
    running = evidence.stretches[-1] if evidence.stretches else None
    lost = (
        running is not None
        and running.cause is None
        and evidence.now - running.seen_at > evidence.silent_after
    )
    return [
        Criterion(
            "the account squares",
            None if last is None else last.status is ReconcileStatus.GREEN,
            "no check of the account in the period"
            if last is None
            else f"the last check, at {last.at.isoformat()}, was {last.status.value}",
        ),
        Criterion(
            "no stuck intent",
            evidence.stuck_intents == 0,
            f"{evidence.stuck_intents} intents still working after their expiry",
        ),
        Criterion(
            "how the bot last ended is known",
            None if running is None or lost else True,
            "no run of the service is recorded"
            if running is None
            else f"no heartbeat since {running.seen_at.isoformat()}: its next start says why"
            if lost
            else "it is running"
            if running.cause is None
            else f"{running.cause.value}: {running.detail}",
        ),
    ]


def _clean(
    evidence: Evidence,
    since: datetime | None,
    promotion: PromotionConfig,
    *,
    needed: int,
    what: str,
    in_a_row: bool = False,
) -> list[Criterion]:
    """``needed`` clean trading days since ``since``, and what must hold now. ``in_a_row``: the
    latest ones, all of them clean; otherwise whatever lies between them."""
    days_of = "trading day" if needed == 1 else f"trading days{' in a row' if in_a_row else ''}"
    name = f"{needed} clean {days_of} of {what}"
    if since is None:
        undated = f"the audit does not date the entry into {evidence.mode.value}"
        return [Criterion(name, None, undated), *_standing(evidence)]
    days = clean_days(
        evidence,
        since=since,
        away_max=timedelta(minutes=promotion.away_max_minutes),
        relogin=evidence.mode is ExecutionMode.SHADOW,
    )
    reached = days.in_a_row if in_a_row else len(days.counted)
    detail = f"{reached} of {needed}{' in a row' if in_a_row else ''}, {len(days.counted)} "
    detail += f"clean since {since.date().isoformat()}{other_cycles(evidence, days.counted)}"
    if why := days.why():
        detail += f"; {why}"
    return [Criterion(name, reached >= needed, detail), *_standing(evidence)]


def _capital(evidence: Evidence) -> list[Criterion]:
    return [
        Criterion(
            "a capped book",
            evidence.capped_book,
            "capital.mode is cap: live-small trades a book of a stated size"
            if evidence.capped_book
            else "capital.mode is not cap: live-small would manage the whole account",
        ),
        Criterion(
            "the capital opens one normal idea",
            evidence.first_idea.opens,
            evidence.first_idea.detail,
        ),
    ]


def _breaker(evidence: Evidence) -> list[Criterion]:
    if not evidence.hard_breaker_tripped:
        return []
    return [Criterion("the hard breaker is not latched", False, "it is latched")]


def _not_in(mode: ExecutionMode, evidence: Evidence) -> tuple[Criterion, ...]:
    return (
        Criterion(
            f"the account is in {mode.value}",
            False,
            f"it is in {evidence.mode.value}: the ladder is climbed one level at a time",
        ),
    )


def paper_record(evidence: Evidence, promotion: PromotionConfig) -> tuple[Criterion, ...]:
    """What the paper account's record must show before real money, whatever the capital."""
    if evidence.mode is not ExecutionMode.PAPER:
        return _not_in(ExecutionMode.PAPER, evidence)
    since = record_since(evidence.changes, ExecutionMode.PAPER)
    needed = promotion.paper_weeks * TRADING_DAYS_PER_WEEK
    criteria = [
        *_breaker(evidence),
        *_clean(evidence, since, promotion, needed=needed, what=ExecutionMode.PAPER.value),
    ]
    enough = evidence.placed >= promotion.min_orders
    rate = Decimal(evidence.filled) / evidence.placed if enough else None
    criteria.append(
        Criterion(
            f"order success at least {promotion.order_success_min}",
            None if rate is None else rate >= promotion.order_success_min,
            f"{evidence.filled} of {evidence.placed} orders placed filled"
            + ("" if enough else f" (at least {promotion.min_orders} needed)"),
        )
    )
    tca = evidence.tca
    criteria.append(
        Criterion(
            "slippage within the cost model's band",
            None
            if tca is None or tca.excess is None or tca.fills < promotion.min_fills
            else Decimal(str(tca.excess)) <= promotion.slippage_excess_max,
            "no fill measured"
            if tca is None or tca.excess is None
            else f"realised less modelled {tca.excess:+.4%} a leg over {tca.fills} fills "
            f"(at most {promotion.slippage_excess_max}, at least {promotion.min_fills} fills)",
        )
    )
    for kind in DRILL_KINDS:
        mine = [
            d
            for d in evidence.drills
            if d.kind == kind and d.mode is ExecutionMode.PAPER and (since is None or d.at >= since)
        ]
        latest_drill = mine[-1] if mine else None
        criteria.append(
            Criterion(
                f"the {kind.replace('_', '-')} drill",
                None if latest_drill is None else latest_drill.passed,
                "never run in paper"
                if latest_drill is None
                else f"{'passed' if latest_drill.passed else 'failed'} on "
                f"{latest_drill.at.date().isoformat()}: {latest_drill.detail}",
            )
        )
    return tuple(criteria)


def _carried(evidence: Evidence, promotion: PromotionConfig) -> list[Criterion]:
    """The paper account's record as the live account's store holds it."""
    allowed = promotion.paper_evidence_days
    name = f"the paper account's record, read in the last {allowed} days"
    paper = evidence.paper
    if paper is None:
        return [Criterion(name, None, "no reading of it is recorded (obliskiq live evidence)")]
    age = (evidence.now - paper.read_at).days
    return [
        Criterion(
            name,
            age <= allowed,
            f"read on {paper.read_at.date().isoformat()}, {age} days ago"
            + ("" if age <= allowed else " (obliskiq live evidence reads it again)"),
        ),
        *(Criterion(f"paper: {item.name}", item.passed, item.detail) for item in paper.criteria),
    ]


def _first_real_money(
    evidence: Evidence, since: datetime | None, promotion: PromotionConfig
) -> Verdict:
    return Verdict(
        ExecutionMode.LIVE_SMALL,
        (
            *_breaker(evidence),
            *_carried(evidence, promotion),
            *_clean(
                evidence,
                since,
                promotion,
                needed=promotion.live_shadow_days,
                what="shadow on the live account",
                in_a_row=True,
            ),
            *_capital(evidence),
        ),
    )


def _way_back(
    target: ExecutionMode, evidence: Evidence, since: datetime | None, promotion: PromotionConfig
) -> Verdict:
    """Back to a level the live account already held, after a stand-down to shadow."""
    return Verdict(
        target,
        (
            *_breaker(evidence),
            *_clean(
                evidence,
                since,
                promotion,
                needed=promotion.return_days,
                what="shadow since the stand-down",
                in_a_row=True,
            ),
            *(_capital(evidence) if target is ExecutionMode.LIVE_SMALL else ()),
        ),
    )


def _full_live(evidence: Evidence, promotion: PromotionConfig) -> Verdict:
    criteria = _breaker(evidence)
    since = mode_since(evidence.changes, ExecutionMode.LIVE_SMALL)
    months = None if since is None else _months_between(since, evidence.now)
    criteria.append(
        Criterion(
            f"{promotion.live_small_months} months of live-small",
            None if months is None else months >= promotion.live_small_months,
            "the audit does not date the entry into live-small"
            if months is None
            else f"{months} months since {since.date().isoformat() if since else ''}",
        )
    )
    reports = [
        r
        for r in evidence.runs
        if r.command == MONTHLY_REPORT_COMMAND
        and r.status == "ok"
        and since is not None
        and r.session_date >= since.date()
    ]
    criteria.append(
        Criterion(
            "a monthly scoreboard report",
            bool(reports),
            f"{len(reports)} monthly reports in live-small",
        )
    )
    needed = promotion.live_small_months * TRADING_DAYS_PER_MONTH
    what = ExecutionMode.LIVE_SMALL.value
    criteria += _clean(evidence, since, promotion, needed=needed, what=what)
    return Verdict(ExecutionMode.LIVE, tuple(criteria))


def _on_the_live_store(
    target: ExecutionMode, evidence: Evidence, started: LiveStart, promotion: PromotionConfig
) -> Verdict:
    if not target.real_money:
        why = "this is the live account's store: the paper account keeps its own"
        return Verdict(target, (Criterion("a level of the live account", False, why),))
    if evidence.mode is not ExecutionMode.SHADOW:
        if target is ExecutionMode.LIVE and evidence.mode is ExecutionMode.LIVE_SMALL:
            return _full_live(evidence, promotion)
        return Verdict(target, _not_in(ExecutionMode.SHADOW, evidence))
    since = mode_since(evidence.changes, ExecutionMode.SHADOW)
    if since is None and not evidence.changes:
        since = started.started_at
    fell = fallen_from(evidence.changes)
    if fell is not None and target.rank <= fell.rank:
        return _way_back(target, evidence, since, promotion)
    if target is ExecutionMode.LIVE_SMALL:
        return _first_real_money(evidence, since, promotion)
    return Verdict(target, _not_in(ExecutionMode.LIVE_SMALL, evidence))


def evaluate(target: ExecutionMode, evidence: Evidence, promotion: PromotionConfig) -> Verdict:
    """The verdict on an upgrade to ``target`` from the evidence of the current mode."""
    if target is ExecutionMode.SHADOW:
        return Verdict(target, (Criterion("a level above shadow", False, "shadow is L0"),))
    if evidence.live_start is not None:
        return _on_the_live_store(target, evidence, evidence.live_start, promotion)
    if target is ExecutionMode.PAPER:
        if evidence.mode is not ExecutionMode.SHADOW:
            return Verdict(target, _not_in(ExecutionMode.SHADOW, evidence))
        since = mode_since(evidence.changes, ExecutionMode.SHADOW)
        needed, what = promotion.shadow_days, ExecutionMode.SHADOW.value
        days = _clean(evidence, since, promotion, needed=needed, what=what)
        return Verdict(target, (*_breaker(evidence), *days))
    if target is ExecutionMode.LIVE_SMALL:
        if evidence.mode is not ExecutionMode.PAPER:
            return Verdict(target, _not_in(ExecutionMode.PAPER, evidence))
        return Verdict(target, (*paper_record(evidence, promotion), *_capital(evidence)))
    if evidence.mode is not ExecutionMode.LIVE_SMALL:
        return Verdict(target, _not_in(ExecutionMode.LIVE_SMALL, evidence))
    return _full_live(evidence, promotion)
