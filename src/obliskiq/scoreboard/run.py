"""The scoreboard over the store: the calls it grades, the marks it grades them with, the daily
pattern lifecycle, the monthly looks and allocation, and the evidence the promotion gate reads.

Everything here runs inside the store worker (``StoreWorker.run``), synchronously, and writes
only the scoreboard's own append-only records (``store/scoreboard.py``); the live decision path
reads the shares it records (``capital/allocation.py``). Every read is bounded by the day it is
made for.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

from ..capital.allocation import (
    ALLOCATION_ACTOR,
    THESIS_BOOK,
    ShareDecision,
    first_live_shares,
    sleeve_budget,
    step_share,
)
from ..capital.twr import Reading, account_flows
from ..capital.viability import Viability, first_idea
from ..config.schema import ObliskConfig
from ..decision.breakers import book_flows, book_of, flow_timing, restated
from ..decision.vehicle_inputs import market_inputs
from ..domain.enums import AssetClass
from ..domain.orders import (
    ExecutionMode,
    Fill,
    IntentRole,
    IntentState,
    OrderSide,
    PretradeClearance,
)
from ..domain.thesis import ThesisState, View
from ..engines.fx.rates import BaseRates
from ..engines.thesis.friction import USD
from ..execution.capped_book import book_fills, is_shadow_family
from ..quant.costs import CostBook
from ..quant.costs import OrderTerms as CostTerms
from ..research.prereg import ForwardBookSpec, ScoreboardSpec
from ..store import analyst as analyst_repo
from ..store import breakers as breaker_repo
from ..store import capital as capital_repo
from ..store import fx as fx_repo
from ..store import h13 as h13_repo
from ..store import nav as nav_repo
from ..store import orders as order_repo
from ..store import repos
from ..store import runs as run_repo
from ..store import scoreboard as repo
from ..store import session_events as session_repo
from ..store import theses as thesis_repo
from ..store import thesis_options as link_repo
from ..store.breakers import Book
from ..store.db import Store
from ..store.scoreboard import PANEL_LAYER, AllocationEvent, Call, Direction, LayerEvent
from .calibration import CalibrationState, calibration_state
from .grading import GradedCall, PanelRecord, Record, dedupe, grade_call, panel_record, record
from .layers import (
    SCOREBOARD_ACTOR,
    Activation,
    RegistryLayer,
    Retest,
    ThesisBookCapital,
    allocation_layers,
    as_record,
    layer_rule,
    layer_state,
    month_looks,
    promotion_decision,
    step_evidence,
    stock_book_rule,
    thesis_book_share,
)
from .performance import Series, SleevePnl, nav_index, reference_index, sleeve_pnl
from .promotion import Evidence, RunOutcome
from .rules import GradingRules
from .tca import Execution, analyse

ZERO = Decimal(0)
#: Theses are graded per source (``thesis:owner``, ``thesis:analyst``) and the analyst's per
#: segment (``analyst:<segment>``): an LLM nomination is an analyst thesis.
THESIS_PREFIX = "thesis:"
ANALYST_PREFIX = "analyst:"
#: The states of an intent still at the broker.
_WORKING = frozenset(
    {IntentState.STAGED, IntentState.SUBMITTED, IntentState.WORKING, IntentState.PARTIALLY_FILLED}
)
#: Intent states that are an order placed and finished.
_FINISHED = frozenset(
    {IntentState.FILLED, IntentState.CANCELLED, IntentState.REJECTED, IntentState.EXPIRED}
)
_THESIS_STATES = frozenset({ThesisState.APPROVED, ThesisState.ACTIVE, ThesisState.CLOSED})


def end_of(day: date) -> datetime:
    return datetime.combine(day, time.max, tzinfo=UTC).replace(microsecond=0)


# ── marks ──


class StoreMarks:
    """Closes in the base currency from the collected bars and the ledger's rates: the last close
    on or before a day, and the rate on or before that close, each at most ``max_age_days`` old."""

    def __init__(self, store: Store, *, base: str, max_age_days: int, as_of: date) -> None:
        self._store = store
        self._base = base
        self._age = timedelta(days=max_age_days)
        self._as_of = as_of
        self._currency: dict[int, str | None] = {}

    def currency(self, conid: int) -> str | None:
        if conid not in self._currency:
            found = repos.get_instrument(self._store, conid, as_of=self._as_of)
            option = None if found is not None else link_repo.held_terms(self._store, conid)
            described = found or option
            self._currency[conid] = None if described is None else described.currency
        return self._currency[conid]

    def rate(self, currency: str, on: date) -> Decimal | None:
        if currency == self._base:
            return Decimal(1)
        found = fx_repo.rate_on_or_before(self._store, currency, on)
        if found is None or on - found.on > self._age:
            return None
        return found.rate_to_base

    def price(self, conid: int, on: date) -> Decimal | None:
        if on > self._as_of:
            return None
        bars = repos.bar_series(self._store, conid, as_of=on, limit=1)
        currency = self.currency(conid)
        if not bars or currency is None or on - bars[-1].session_date > self._age:
            return None
        fx = self.rate(currency, bars[-1].session_date)
        return None if fx is None else Decimal(str(bars[-1].close)) * fx

    def mark(self, conid: int, on: date) -> float | None:
        found = self.price(conid, on)
        return None if found is None else float(found)


def store_marks(store: Store, settings: ObliskConfig, *, as_of: date) -> StoreMarks:
    """The marks a report reads: at most ``scoreboard.max_mark_age_days`` old."""
    return StoreMarks(
        store,
        base=settings.account.base_currency,
        max_age_days=settings.scoreboard.max_mark_age_days,
        as_of=as_of,
    )


# ── calls ──


def thesis_calls(store: Store, *, as_of: date) -> list[Call]:
    """Each approved thesis as a call on the day it was approved, per source and, for the
    analyst's, per segment."""
    segments = analyst_repo.thesis_segments(store)
    found: list[Call] = []
    for thesis in thesis_repo.theses(store, as_of=as_of, states=_THESIS_STATES):
        conid = thesis.instrument.conid
        if conid is None or thesis.approved_at is None:
            continue
        direction: Direction = "down" if thesis.view is View.BEARISH else "up"
        detail = f"thesis {thesis.thesis_id}"
        found.append(
            Call(
                f"{THESIS_PREFIX}{thesis.source.value}",
                conid,
                direction,
                thesis.approved_at,
                detail,
            )
        )
        segment = segments.get(thesis.thesis_id)
        if segment is not None:
            found.append(
                Call(f"{ANALYST_PREFIX}{segment}", conid, direction, thesis.approved_at, detail)
            )
    return found


def all_calls(store: Store, *, as_of: date) -> dict[str, list[Call]]:
    """Every layer's calls made by the end of ``as_of``, one per layer, instrument, direction and
    ISO week."""
    calls = [*repo.calls(store, as_of=end_of(as_of)), *thesis_calls(store, as_of=as_of)]
    by_layer: dict[str, list[Call]] = {}
    for call in dedupe(calls):
        by_layer.setdefault(call.layer, []).append(call)
    return by_layer


def current_universe(calls: Sequence[Call]) -> list[Call]:
    """The panel's calls of its latest universe: each forecast names its universe's hash first in
    its detail, and a change of universe or prompt starts a new record."""
    if not calls:
        return []
    latest = calls[-1].detail.split(";", 1)[0]
    return [call for call in calls if call.detail.split(";", 1)[0] == latest]


@dataclass(frozen=True, slots=True)
class GradeBook:
    """Every layer's record and calibration on a day, and the panel's."""

    as_of: date
    records: dict[str, Record]
    calibration: dict[str, CalibrationState]
    panel: PanelRecord | None
    graded: dict[str, list[GradedCall]] = field(default_factory=dict)


def grade_book(
    store: Store, settings: ObliskConfig, spec: ScoreboardSpec, *, as_of: date
) -> GradeBook:
    """Grade every layer's calls on ``as_of``."""
    target = settings.research.decision.target_power
    rules = GradingRules.of(spec, target_power=float(target))
    panel_rules = GradingRules.panel(spec, target_power=float(target))
    marks = StoreMarks(
        store,
        base=settings.account.base_currency,
        max_age_days=spec.grading.max_mark_age_days,
        as_of=as_of,
    )
    reference = settings.portfolio_circuit_breaker.equity_reference_conid
    records: dict[str, Record] = {}
    calibration: dict[str, CalibrationState] = {}
    graded_by: dict[str, list[GradedCall]] = {}
    panel: PanelRecord | None = None
    for layer, every in sorted(all_calls(store, as_of=as_of).items()):
        calls = current_universe(every) if layer == PANEL_LAYER else every
        layer_rules = panel_rules if layer == PANEL_LAYER else rules
        graded = [
            grade_call(c, mark=marks.mark, reference=reference, rules=layer_rules, as_of=as_of)
            for c in calls
        ]
        graded_by[layer] = graded
        if layer == PANEL_LAYER:
            panel = panel_record(layer, graded, panel_rules, min_names=spec.panel.min_names)
        else:
            records[layer] = record(layer, graded, rules)
        if any(c.probability is not None for c in calls):
            calibration[layer] = calibration_state(layer, graded, layer_rules, spec.calibration)
    return GradeBook(as_of, records, calibration, panel, graded_by)


# ── the daily lifecycle and the monthly run ──


@dataclass
class Changes:
    """What a run recorded: events, looks and shares, for the report and the alerts."""

    events: list[LayerEvent] = field(default_factory=list)
    looks: list[repo.Look] = field(default_factory=list)
    shares: list[AllocationEvent] = field(default_factory=list)
    h13: list[h13_repo.H13Look] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def run_lifecycle(
    store: Store,
    spec: ScoreboardSpec,
    layers: Sequence[RegistryLayer],
    book: GradeBook,
    *,
    activation: Activation,
    at: datetime,
) -> Changes:
    """Promote the shadow entries whose rule is met; every promotion is logged."""
    changes = Changes()
    alpha = float(spec.grading.alpha)
    for layer in layers:
        state = layer_state(layer.status, repo.layer_events(store, layer.id))
        if state.status != "shadow":
            continue
        forward = book.records.get(layer.id)
        if forward is None:
            changes.notes.append(f"{layer.id}: no call graded yet")
            continue
        decision = promotion_decision(
            layer, forward, activation=activation(layer), spec=spec.patterns, alpha=alpha
        )
        if not decision.promote:
            changes.notes.append(f"{layer.id} stays in shadow: {decision.reason}")
            continue
        event = LayerEvent(at, layer.id, "active", SCOREBOARD_ACTOR, decision.reason)
        repo.record_layer_event(store, event)
        changes.events.append(event)
    return changes


def run_month(
    store: Store,
    settings: ObliskConfig,
    spec: ScoreboardSpec,
    layers: Sequence[RegistryLayer],
    *,
    month: str,
    h13: ForwardBookSpec,
    activation: Activation,
    retest: Retest,
    at: datetime,
) -> Changes:
    """The month-end run: each active layer's looks and their actions, then every layer's
    live-account share. A look or a share is written once per month."""
    changes = Changes()
    for layer in layers:
        state = layer_state(layer.status, repo.layer_events(store, layer.id))
        found = month_looks(
            layer.id,
            state=state,
            months=repo.layer_months(store, layer.id),
            backtest=layer.backtest,
            spec=spec,
            month=month,
            at=at,
        )
        if found is None:
            continue
        for result in found.looks:
            look = as_record(layer.id, month, result, at)
            if repo.record_look(store, look):
                changes.looks.append(look)
        for event in found.events:
            repo.record_layer_event(store, event)
            changes.events.append(event)
    current = repo.current_shares(store)
    history = repo.allocation_events(store)
    by_key = allocation_layers(layers)
    cash_floor = settings.capital.budgets.cash_floor
    for key, layer in by_key.items():
        state = layer_state(layer.status, repo.layer_events(store, layer.id))
        months = repo.layer_months(store, layer.id)
        shares = [(e.at, e.share) for e in history if e.layer == key]
        rule = (
            stock_book_rule(spec, cash_floor=cash_floor)
            if layer.budget == "stock_book"
            else layer_rule(spec, sleeve_budget=sleeve_budget(settings, layer.sleeve))
        )
        evidence = step_evidence(
            layer=layer,
            state=state,
            months=months,
            looks=repo.looks(store, layer.id),
            shares=shares,
            activation=activation(layer),
            retest=retest(layer, months),
        )
        _record_share(store, changes, key, step_share(current.get(key, ZERO), rule, evidence), at)
    decision = thesis_book_share(
        ThesisBookCapital(
            exploration=settings.thesis.capital_share,
            share_step=h13.step.share_step,
            share_ceiling=h13.step.share_ceiling,
            looks=h13_repo.h13_looks(store),
        )
    )
    _record_share(store, changes, THESIS_BOOK, decision, at)
    return changes


def _record_share(
    store: Store, changes: Changes, key: str, decision: ShareDecision, at: datetime
) -> None:
    current = repo.current_shares(store)
    if key in current and current[key] == decision.share:
        return
    if key not in current and decision.share == ZERO:
        return
    event = AllocationEvent(at, key, decision.share, ALLOCATION_ACTOR, decision.reason)
    repo.record_allocation(store, event)
    changes.shares.append(event)


# ── the promotion gate's evidence ──


class ModelledCost:
    """What the cost model expects of a fill's spread and slippage, with all it is told of the
    instrument when the order is decided: a fund's size, what the instrument trades a day and an
    option's contract multiplier. Told nothing, the model takes its dearest tier, and no fill
    would look dear beside it."""

    def __init__(self, store: Store, settings: ObliskConfig) -> None:
        self._store = store
        self._settings = settings
        self._costs = CostBook.from_config(settings)
        self._sessions = settings.thesis.liquidity.sessions

    def fraction(self, fill: Fill, venue: str, clearance: PretradeClearance) -> Decimal | None:
        """Spread and slippage as a fraction of the fill's value; ``None`` where the model has
        no figure."""
        if clearance.currency is None:
            return None
        on = fill.executed_at.date()
        option = clearance.asset_class is AssetClass.OPTION
        held = link_repo.held_terms(self._store, fill.conid) if option else None
        if option and held is None:
            return None  # an option nobody describes: its contract multiplier is not known
        underlying = (
            None
            if held is None
            else repos.get_instrument(self._store, held.underlying_conid, as_of=on)
        )
        declared = self._settings.universe.pinned(fill.conid)
        market = market_inputs(self._store, [fill.conid], as_of=on, sessions=self._sessions)
        daily = None if fill.conid not in market else market[fill.conid].average_daily_value
        leg = self._costs.leg_cost(
            CostTerms(
                venue=venue,
                asset_class=clearance.asset_class,
                currency=clearance.currency,
                quantity=fill.quantity,
                price=fill.price,
            ),
            side="buy" if fill.side is OrderSide.BUY else "sell",
            on=on,
            market_cap_usd=None if declared is None else declared.attributes.fund_size_usd,
            daily_value_usd=self._in_usd(daily, clearance.currency, on),
            average_daily_value=daily,
            underlying_symbol=None if underlying is None else underlying.symbol,
            multiplier=None if held is None else held.multiplier,
        )
        if leg.spread_cost is None or leg.slippage_cost is None or not leg.notional:
            return None
        return (leg.spread_cost + leg.slippage_cost) / leg.notional

    def _in_usd(self, amount: Decimal | None, currency: str, on: date) -> Decimal | None:
        marks = store_marks(self._store, self._settings, as_of=on)
        own, dollar = marks.rate(currency, on), marks.rate(USD, on)
        return None if amount is None or own is None or dollar is None else amount * own / dollar


def executions(
    store: Store, settings: ObliskConfig, *, mode: ExecutionMode, since: datetime | None
) -> list[Execution]:
    """The bot's broker fills in ``mode`` (since ``since``) with what TCA measures them against:
    the arrival quote of their placement's clearance and the cost model's spread and slippage for
    the leg. A protective stop shadow placed at the broker (DECISIONS D204) is the broker's
    execution like any other, whichever mode the account trades in."""
    modelled = ModelledCost(store, settings)
    found: list[Execution] = []
    for item in order_repo.intent_fills(store):
        fill = item.as_traded
        intent_id = item.intent_id
        if fill.simulated or intent_id is None:
            continue
        if item.mode is not mode and not is_shadow_family(item.mode):
            continue
        if since is not None and fill.executed_at < since:
            continue
        stored = order_repo.get_intent(store, intent_id)
        if stored is None:  # pragma: no cover - a fill joined to its intent has one
            continue
        intent = stored.intent
        clearance = order_repo.placement_clearance(store, intent_id)
        quote = None if clearance is None else clearance.quote
        held = link_repo.held_terms(store, fill.conid)
        found.append(
            Execution(
                executed_at=fill.executed_at,
                mode=intent.mode,
                venue=intent.terms.venue,
                order_type=intent.terms.price.kind,
                quote_status="none recorded"
                if quote is None or quote.status is None
                else quote.status.value,
                side=fill.side,
                quantity=fill.quantity,
                price=fill.price,
                multiplier=Decimal(1) if held is None else held.multiplier,
                commission=fill.commission,
                arrival=None if quote is None else quote.reference(),
                modelled=None
                if clearance is None
                else modelled.fraction(fill, intent.terms.venue, clearance),
            )
        )
    return found


def promotion_evidence(
    store: Store,
    settings: ObliskConfig,
    *,
    mode: ExecutionMode,
    now: datetime,
    sessions: Callable[[date, date], Sequence[date]],
) -> Evidence:
    """What the store says of the current mode's period, for the promotion gate."""
    changes = tuple(order_repo.mode_changes(store))
    entered = changes[-1].at if changes and changes[-1].to_mode is mode else None
    first = (entered or now).date()
    runs = tuple(
        RunOutcome(r.session_date, r.command, r.status)
        for r in run_repo.runs_since(store, since=first)
    )
    reconciled = tuple(order_repo.reconciliation_statuses(store, since=entered or now, as_of=now))
    cutoff = now - timedelta(minutes=settings.runtime.stuck_after_minutes)
    stuck = sum(
        1
        for stored in order_repo.intents_in_states(store, _WORKING)
        if stored.intent.expires_at < cutoff
    )
    placed = filled = 0
    for stored in order_repo.intents_in_states(store, _FINISHED):
        intent = stored.intent
        if intent.mode is not mode or (entered is not None and intent.created_at < entered):
            continue
        if intent.role not in (IntentRole.ENTRY, IntentRole.EXIT):
            continue
        if order_repo.spent_effect(store, intent.intent_id) is None:
            continue
        placed += 1
        filled += intent.state is IntentState.FILLED
    violations = order_repo.fills_without_clearance(store, mode, since=entered or now, as_of=now)
    measured = executions(store, settings, mode=mode, since=entered)
    return Evidence(
        now=now,
        mode=mode,
        changes=changes,
        sessions=tuple(sessions(first, now.date())),
        runs=runs,
        reconciliations=reconciled,
        stuck_intents=stuck,
        session_events=tuple(session_repo.session_events(store, since=entered or now, as_of=now)),
        placed=placed,
        filled=filled,
        fills_without_clearance=violations,
        tca=analyse(measured),
        drills=tuple(repo.drills(store)),
        capped_book=settings.capital.mode == "cap",
        first_idea=first_idea(
            settings,
            first_live_shares(settings, repo.current_shares(store)),
            Viability(
                settings,
                rate_to_base=BaseRates(store, settings, as_of=now.date()).to_base,
                on=now.date(),
            ),
        ),
        hard_breaker_tripped=breaker_repo.tripped(store, "broker") is not None,
    )


# ── performance ──


@dataclass(frozen=True, slots=True)
class BookView:
    """One of the bot's books, the simulated one or the broker's: its growth over the period, the
    references' over its own days and each sleeve's profit at its end (``sleeves`` is why not,
    when it cannot be computed)."""

    book: Book
    growth: Series
    references: tuple[Series, ...]
    sleeves: list[SleevePnl] | str


@dataclass(frozen=True, slots=True)
class PerformanceView:
    """The account's growth and the references' over a period, and each book of the bot's that
    has traded: what one made is never added to what the other did (DECISIONS D223, D230)."""

    since: date
    as_of: date
    account: Series
    references: tuple[Series, ...]
    books: tuple[BookView, ...]

    def book(self, mode: ExecutionMode) -> BookView | None:
        """The book ``mode`` runs; ``None`` while it has not traded."""
        return next((view for view in self.books if view.book == book_of(mode)), None)


def performance(
    store: Store, settings: ObliskConfig, *, since: date, as_of: date
) -> PerformanceView:
    """The account's time-weighted growth from ``since`` to ``as_of``, the configured references
    over the same NAV days, and each book's growth and its sleeves' profit on ``as_of``."""
    readings = [
        Reading(r.as_of, r.nav_base) for r in nav_repo.nav_series(store, since=since, as_of=as_of)
    ]
    marks = store_marks(store, settings, as_of=as_of)
    flows = account_flows(
        capital_repo.cash_flows(store, as_of=as_of),
        base=settings.account.base_currency,
        rate=marks.rate,
    )
    account = (
        Series("account", (), flows)
        if isinstance(flows, str)
        else nav_index(readings, flows, timing=settings.capital.twr.flow_timing)
    )

    def references(days: Sequence[date]) -> tuple[Series, ...]:
        return tuple(
            reference_index(
                reference.name,
                {member.conid: member.weight for member in reference.members},
                days,
                marks.price,
            )
            for reference in settings.scoreboard.references
        )

    fills = order_repo.intent_fills(store)
    books = []
    for mode in (ExecutionMode.PAPER, ExecutionMode.SHADOW):  # one mode of each book
        # A conversion changes the currency of the book's cash: no sleeve holds what it bought.
        traded = [f for f in book_fills(fills, mode) if f.role is not IntentRole.CONVERSION]
        if not any(f.fill.executed_at.date() <= as_of for f in traded):
            continue
        sleeves = sleeve_pnl(
            traded,
            currency=marks.currency,
            multiplier=lambda conid: _multiplier(store, conid),
            rate=marks.rate,
            price=marks.price,
            on=as_of,
        )
        growth = book_growth(store, settings, book_of(mode), since=since, as_of=as_of)
        measured = references([point.on for point in growth.points])
        books.append(BookView(book_of(mode), growth, measured, sleeves))
    return PerformanceView(
        since, as_of, account, references([r.on for r in readings]), tuple(books)
    )


def book_growth(
    store: Store, settings: ObliskConfig, book: Book, *, since: date, as_of: date
) -> Series:
    """The managed book's growth index over its daily closes from ``since`` to ``as_of``, the
    owner's flows neutralised as the breakers neutralise them."""
    name = f"{book} book"
    closes = restated(
        store, settings, breaker_repo.readings(store, book, as_of=as_of, closes_only=True)
    )
    if isinstance(closes, str):
        return Series(name, (), closes)
    flows = book_flows(store, settings, as_of=as_of)
    if isinstance(flows, str):
        return Series(name, (), flows)
    readings = [Reading(close.as_of, close.managed) for close in closes if close.as_of >= since]
    return nav_index(readings, flows, name=name, timing=flow_timing(settings))


def _multiplier(store: Store, conid: int) -> Decimal:
    """An option's contract multiplier from the thesis options it was chosen for; one for
    anything else."""
    found = link_repo.held_terms(store, conid)
    return Decimal(1) if found is None else found.multiplier
