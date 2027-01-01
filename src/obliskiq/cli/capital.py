"""``obliskiq cash``, ``questions``, ``holdings external``, ``tax report``, ``tax rebuild``, ``tax
opening`` and ``capital viability`` (``cli/viability.py``).

The owner's cash flows (MASTER_PLAN §5.15): ``cash deposit`` records money added, ``cash reserve``
a dated withdrawal (investable capital drops at once and the reservation planner raises the
cash), ``cash withdrawn`` the money taken, ``cash cancel`` a reservation or a flow the broker has
not shown, ``cash classify`` a broker cash change nothing explains (of a dividend or interest, also
the day, the amount before tax and the tax withheld), ``cash list`` all of them.
Every command that records something first echoes what it would do and records nothing without
``--confirm``. ``questions list|answer`` are the owner questions the planner asks; ``holdings
external add|list|remove`` the holdings kept at brokers with no readable API (lite's
external_positions); ``tax report`` the year's realised results and deferred losses as CSV; ``tax
rebuild`` works a paper account's tax record out again; ``tax opening add|cancel|list`` what a real
account held before the bot's first trade. None opens a brokerage session, so all are
safe beside a running service but ``tax rebuild --confirm``, which needs it stopped.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import argparse
import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

from ..capital.external import external_book
from ..capital.flows import CashLedger, LedgerRefusal, parse_record_id
from ..capital.questions import OwnerQuestions, QuestionRefusal
from ..domain.capital import (
    Adjustment,
    AdjustmentKind,
    CashEvent,
    CashEventState,
    CashFlow,
    ExternalHolding,
    QuestionState,
    ReservationState,
)
from ..domain.tax import IncomeTerms, OpeningLot, TaxLot
from ..errors import ObliskError
from ..execution.instruments import UniverseDirectory, describe_pinned
from ..jurisdiction import TAX_POLICIES
from ..orchestration.lock import ServiceLock
from ..store import capital as capital_repo
from ..store import lots as lots_repo
from ..store import open_store
from ..store import tax_entries as entry_repo
from ..store import theses as thesis_repo
from ..store.db import Store
from ..store.worker import StoreWorker
from ..tax.book import Rebuild, TaxBook, universe_tax_facts
from ..tax.report import IncomeRow, annual_csv, year_bounds
from ..util.timeutil import utc_now
from .viability import add_viability_command

if TYPE_CHECKING:
    from .app import Loaded

EXIT_OK = 0
EXIT_INVALID = 1
ZERO = Decimal(0)
OWNER_ACTOR = "owner (command line)"
#: What the owner may classify a cash event as.
CLASSIFICATIONS = (*(kind.value for kind in AdjustmentKind), "deposit", "withdrawal")


def _amount(text: str) -> Decimal:
    try:
        value = Decimal(text.replace("_", ""))
    except InvalidOperation:
        raise LedgerRefusal(
            f"{text!r} is not an amount: write digits with a point for decimals, such as 1237.57"
        ) from None
    return value


def _run[T](loaded: Loaded, work: Callable[[StoreWorker], Awaitable[T]]) -> T:
    settings = loaded.config.settings
    data_dir = loaded.env.require_data_dir()

    async def go() -> T:
        worker = StoreWorker(lambda: open_store(settings, data_dir))
        try:
            return await work(worker)
        finally:
            await worker.aclose()

    return asyncio.run(go())


def _ledger(loaded: Loaded, worker: StoreWorker) -> CashLedger:
    return CashLedger(worker, base_currency=loaded.config.settings.account.base_currency)


def _unconfirmed(out: TextIO) -> int:
    print("nothing was recorded: run the same command with --confirm to record it", file=out)
    return EXIT_INVALID


def _describe_flow(flow: CashFlow) -> str:
    label = f"F{flow.flow_id}" if flow.flow_id is not None else "a new flow"
    state = (
        "cancelled"
        if not flow.live
        else "shown by the broker's cash"
        if flow.matched_at is not None
        else "not shown by the broker's cash"
    )
    kind = flow.category.value if isinstance(flow, Adjustment) else flow.kind.value
    book = "" if flow.in_book else ", outside the book"
    return f"{label} {kind} {flow.amount} {flow.currency} on {flow.on.isoformat()} ({state}{book})"


# ── cash ──


def _cash_deposit(loaded: Loaded, out: TextIO) -> int:
    args = loaded.args
    capital = loaded.config.settings.capital

    async def work(worker: StoreWorker) -> int:
        ledger = _ledger(loaded, worker)
        deposit = ledger.deposit(
            _amount(args.amount),
            currency=args.currency,
            on=args.date,
            actor=OWNER_ACTOR,
            note=args.note,
        )
        days = capital.deployment.tranche_days
        when = (
            "at once, in the managed book"
            if capital.mode == "cap"
            else "once the broker's cash shows it"
        )
        spread = "at once" if days == 1 else f"in equal daily tranches over {days} days"
        print(
            f"deposit of {deposit.amount} {deposit.currency} on {deposit.on.isoformat()}: managed "
            f"capital rises by it {when}, and it is deployed toward the targets {spread}",
            file=out,
        )
        if not args.confirm:
            return _unconfirmed(out)
        made = await ledger.record_deposit(deposit)
        print(f"recorded F{made.flow_id}", file=out)
        return EXIT_OK

    return _guarded(loaded, work, out)


def _cash_reserve(loaded: Loaded, out: TextIO) -> int:
    args = loaded.args
    buffer = loaded.config.settings.capital.reservations.buffer_days

    async def work(worker: StoreWorker) -> int:
        ledger = _ledger(loaded, worker)
        reservation = ledger.reservation(
            _amount(args.amount),
            currency=args.currency,
            by=args.by,
            reason=args.reason,
            actor=OWNER_ACTOR,
        )
        print(
            f"withdrawal of {reservation.amount} {reservation.currency} by "
            f"{reservation.due_date.isoformat()} ({reservation.reason}): investable capital drops "
            "by it at once and the targets are recomputed; the planner raises the cash so it "
            f"settles at least {buffer} day(s) before, cheapest sources first, and asks before "
            "cutting a protected position",
            file=out,
        )
        if not args.confirm:
            return _unconfirmed(out)
        made = await ledger.record_reservation(reservation)
        print(f"recorded R{made.reservation_id}", file=out)
        return EXIT_OK

    return _guarded(loaded, work, out)


def _cash_withdrawn(loaded: Loaded, out: TextIO) -> int:
    args = loaded.args

    async def work(worker: StoreWorker) -> int:
        kind, number = parse_record_id(args.id)
        if kind != "reservation":
            raise LedgerRefusal("`cash withdrawn` ends a reservation: give its R<number>")
        ledger = _ledger(loaded, worker)
        reservation = await ledger.open_reservation(number)
        withdrawal = ledger.withdrawal_for(reservation, actor=OWNER_ACTOR)
        print(
            f"R{number}: {withdrawal.amount} {withdrawal.currency} taken out on "
            f"{withdrawal.on.isoformat()}; the reservation closes and managed capital falls by it",
            file=out,
        )
        if not args.confirm:
            return _unconfirmed(out)
        made = await ledger.record_withdrawal(withdrawal)
        print(f"recorded F{made.flow_id}; R{number} is withdrawn", file=out)
        return EXIT_OK

    return _guarded(loaded, work, out)


def _cash_cancel(loaded: Loaded, out: TextIO) -> int:
    args = loaded.args

    async def work(worker: StoreWorker) -> int:
        kind, number = parse_record_id(args.id)
        ledger = _ledger(loaded, worker)
        if kind == "reservation":
            reservation = await ledger.open_reservation(number)
            print(
                f"cancel R{number}: {reservation.amount} {reservation.currency} by "
                f"{reservation.due_date.isoformat()} is no longer needed",
                file=out,
            )
        elif kind == "flow":
            flow = await worker.run(capital_repo.get_flow, number)
            if flow is None:
                raise LedgerRefusal(f"there is no flow F{number}")
            print(f"cancel {_describe_flow(flow)}", file=out)
        else:
            raise LedgerRefusal("a cash event is classified, not cancelled (`cash classify`)")
        if not args.confirm:
            return _unconfirmed(out)
        print(await ledger.cancel(kind, number, actor=OWNER_ACTOR), file=out)
        return EXIT_OK

    return _guarded(loaded, work, out)


def _whose_cash(event: CashEvent) -> str:
    """Why a capped book's cash event is not classified without saying whose it is."""
    return (
        f"say whose money E{event.event_id} ({event.amount} {event.currency}) is: the account "
        "holds more than the managed book, and what counts in the book is money the bot spends. "
        "--outside-book: interest on the account's own cash, or a dividend or fee of something "
        "the bot does not hold. --in-book: a dividend or fee of something the bot holds, or "
        "money you give it to manage. If in doubt, --outside-book: it never adds to what the "
        "bot may spend, and `obliskiq cash reclassify` corrects it later"
    )


def _says_terms(args: argparse.Namespace) -> bool:
    said = (args.paid_on, args.gross, args.withheld, args.country)
    return any(one is not None for one in said)


def _terms(
    ledger: CashLedger,
    flow: CashFlow,
    args: argparse.Namespace,
    *,
    seen: date,
    known: IncomeTerms | None = None,
) -> IncomeTerms | None:
    """What the command says of the income ``flow`` shows, for the tax record."""
    return ledger.terms(
        flow,
        on=args.paid_on,
        gross=None if args.gross is None else _amount(args.gross),
        withheld=None if args.withheld is None else _amount(args.withheld),
        country=args.country,
        seen=seen,
        known=known,
    )


def _print_terms(flow: CashFlow, terms: IncomeTerms | None, out: TextIO) -> None:
    if terms is None:
        return
    kept = (
        f", of which {terms.source_country} kept {terms.withheld}" if terms.withheld > ZERO else ""
    )
    print(
        f"for the tax record: {terms.gross} {flow.currency} before tax{kept}, paid on "
        f"{terms.received_on.isoformat()}",
        file=out,
    )


def _cash_classify(loaded: Loaded, out: TextIO) -> int:
    args = loaded.args

    async def work(worker: StoreWorker) -> int:
        kind, number = parse_record_id(args.id)
        if kind != "event":
            raise LedgerRefusal("`cash classify` explains a cash event: give its E<number>")
        ledger = _ledger(loaded, worker)
        event = await ledger.pending_event(number)
        capped = loaded.config.settings.capital.mode == "cap"
        if capped and not (args.in_book or args.outside_book):
            raise LedgerRefusal(_whose_cash(event))
        classification = (
            args.kind if args.kind in ("deposit", "withdrawal") else AdjustmentKind(args.kind)
        )
        flow = ledger.classification(
            event, classification, actor=OWNER_ACTOR, in_book=not args.outside_book, note=args.note
        )
        terms = _terms(ledger, flow, args, seen=event.detected_at.date())
        effect = (
            f"; the managed book's cash changes by {flow.signed:+} {flow.currency}"
            if capped and flow.in_book
            else ""
        )
        print(
            f"E{number}: {event.amount} {event.currency} is a {args.kind}; recorded as "
            f"{_describe_flow(flow)}{effect}, it explains the change and lifts the freeze on new "
            "buys at the next reconciliation",
            file=out,
        )
        _print_terms(flow, terms, out)
        if not args.confirm:
            return _unconfirmed(out)
        made = await ledger.classify(event, flow, actor=OWNER_ACTOR, terms=terms)
        print(f"recorded F{made.flow_id}; E{number} is classified", file=out)
        return EXIT_OK

    return _guarded(loaded, work, out)


def _cash_reclassify(loaded: Loaded, out: TextIO) -> int:
    args = loaded.args

    async def work(worker: StoreWorker) -> int:
        kind, number = parse_record_id(args.id)
        if kind != "flow":
            raise LedgerRefusal("`cash reclassify` corrects a recorded flow: give its F<number>")
        ledger = _ledger(loaded, worker)
        flow = await ledger.matched_flow(number)
        classification = (
            args.kind if args.kind in ("deposit", "withdrawal") else AdjustmentKind(args.kind)
        )
        replacement = ledger.reclassification(
            flow,
            classification,
            actor=OWNER_ACTOR,
            in_book=False if args.outside_book else True if args.in_book else None,
            note=args.note,
            restated=_says_terms(args),
        )
        terms = _terms(
            ledger,
            replacement,
            args,
            seen=await ledger.seen_on(flow),
            known=await ledger.known_terms(flow),
        )
        print(
            f"reclassify {_describe_flow(flow)} as a {args.kind}: it is cancelled and replaced "
            f"by {_describe_flow(replacement)}",
            file=out,
        )
        _print_terms(replacement, terms, out)
        if not args.confirm:
            return _unconfirmed(out)
        made = await ledger.reclassify(flow, replacement, terms)
        print(f"F{number} cancelled; recorded F{made.flow_id}", file=out)
        return EXIT_OK

    return _guarded(loaded, work, out)


def _cash_list(loaded: Loaded, out: TextIO) -> int:
    async def work(worker: StoreWorker) -> int:
        snapshot = await _ledger(loaded, worker).snapshot()
        open_ones = [r for r in snapshot.reservations if r.state is ReservationState.OPEN]
        print(f"reservations ({len(open_ones)} open):", file=out)
        for r in snapshot.reservations:
            print(
                f"  R{r.reservation_id} {r.state.value:<9} {r.amount} {r.currency} by "
                f"{r.due_date.isoformat()} ({r.reason})",
                file=out,
            )
        print(f"flows ({len(snapshot.flows)}):", file=out)
        for flow in snapshot.flows:
            print(f"  {_describe_flow(flow)}", file=out)
        pending = [e for e in snapshot.events if e.state is CashEventState.PENDING]
        print(f"unexplained cash ({len(pending)} pending):", file=out)
        for event in snapshot.events:
            print(
                f"  E{event.event_id} {event.state.value:<10} {event.amount} {event.currency} "
                f"since {event.detected_at.isoformat()}",
                file=out,
            )
        return EXIT_OK

    return _guarded(loaded, work, out)


def _guarded(loaded: Loaded, work: Callable[[StoreWorker], Awaitable[int]], out: TextIO) -> int:
    try:
        return _run(loaded, work)
    except (LedgerRefusal, QuestionRefusal) as exc:
        print(f"refused: {exc}", file=out)
        return EXIT_INVALID


# ── questions ──


def _questions_list(loaded: Loaded, out: TextIO) -> int:
    async def work(worker: StoreWorker) -> int:
        questions = await OwnerQuestions(worker).listed(open_only=not loaded.args.all)
        print(f"{len(questions)} question(s){'' if loaded.args.all else ' open'}", file=out)
        for q in questions:
            state = (
                f"open until {q.deadline.isoformat()}"
                if q.state is QuestionState.OPEN
                else f"{q.state.value}: {q.answer}"
            )
            print(f"  Q{q.question_id} ({q.kind.value}, {state}): {q.context}", file=out)
            for option in q.options:
                tax = "unknown" if option.tax_cost is None else f"{option.tax_cost:.2f}"
                strategy = (
                    "unknown" if option.strategy_cost is None else f"{option.strategy_cost:.2f}"
                )
                default = " (the default)" if option.key == q.default else ""
                print(
                    f"    {option.key}{default}: {option.label}; tax {tax}, strategy {strategy}",
                    file=out,
                )
        return EXIT_OK

    return _guarded(loaded, work, out)


def _questions_answer(loaded: Loaded, out: TextIO) -> int:
    args = loaded.args
    text = str(args.id).strip().upper().removeprefix("Q")
    if not text.isdigit():
        print(f"refused: {args.id!r} is not a question id (Q<number>)", file=out)
        return EXIT_INVALID

    async def work(worker: StoreWorker) -> int:
        questions = OwnerQuestions(worker)
        question = await worker.run(capital_repo.get_question, int(text))
        if question is None:
            raise QuestionRefusal(f"there is no question Q{text}")
        option = question.option(args.option)
        if option is None:
            keys = ", ".join(o.key for o in question.options)
            raise QuestionRefusal(f"Q{text} has no option {args.option!r} (options: {keys})")
        print(f"Q{text}: {option.key}: {option.label}", file=out)
        if not args.confirm:
            print("nothing was answered: run the same command with --confirm", file=out)
            return EXIT_INVALID
        answered = await questions.answer(int(text), args.option, actor=OWNER_ACTOR)
        print(f"answered: {answered.effect}", file=out)
        return EXIT_OK

    return _guarded(loaded, work, out)


# ── external holdings ──


def _external_add(loaded: Loaded, out: TextIO) -> int:
    args = loaded.args
    settings = loaded.config.settings
    today = datetime.now(UTC).date()
    try:
        quantity = _amount(args.quantity)
        value = _amount(args.value)
        if not quantity.is_finite() or not value.is_finite():
            raise LedgerRefusal("the quantity and the value are finite amounts")
        holding = ExternalHolding(
            broker=args.broker.strip(),
            symbol=args.symbol.strip(),
            isin=args.isin,
            quantity=quantity,
            currency=args.currency,
            market_value_base=value,
            last_updated=args.as_of or today,
            notes=args.notes,
            sector=args.sector,
            country=args.country,
        )
    except (LedgerRefusal, ValueError) as exc:
        print(f"refused: {exc}", file=out)
        return EXIT_INVALID
    with open_store(settings, loaded.env.require_data_dir()) as store:
        saved = capital_repo.upsert_external(store, holding, at=datetime.now(UTC))
    print(
        f"external holding {saved.holding_id}: {saved.broker} {saved.symbol} {saved.quantity} "
        f"worth {saved.market_value_base} {settings.account.base_currency}, confirmed "
        f"{saved.last_updated.isoformat()}",
        file=out,
    )
    return EXIT_OK


def _external_list(loaded: Loaded, out: TextIO) -> int:
    settings = loaded.config.settings
    with open_store(settings, loaded.env.require_data_dir()) as store:
        holdings = capital_repo.external_holdings(store)
    book = external_book(holdings, settings.positions, as_of=datetime.now(UTC).date())
    print(
        f"{len(book.holdings)} external holding(s), {book.total_base:.2f} "
        f"{settings.account.base_currency} in all",
        file=out,
    )
    stale = set(book.stale)
    for h in book.holdings:
        mark = " STALE" if book.label(h) in stale else ""
        print(
            f"  {h.holding_id} {h.broker} {h.symbol} {h.isin or ''} {h.quantity} {h.currency} "
            f"worth {h.market_value_base}, confirmed {h.last_updated.isoformat()}{mark}",
            file=out,
        )
    reason = book.reason()
    if reason is not None:
        print(f"UNRELIABLE: {reason}", file=out)
    return EXIT_OK


def _external_remove(loaded: Loaded, out: TextIO) -> int:
    with open_store(loaded.config.settings, loaded.env.require_data_dir()) as store:
        removed = capital_repo.remove_external(store, loaded.args.holding_id)
    if not removed:
        print(f"refused: there is no external holding {loaded.args.holding_id}", file=out)
        return EXIT_INVALID
    print(f"external holding {loaded.args.holding_id} removed", file=out)
    return EXIT_OK


# ── tax ──


async def _tax_book(loaded: Loaded, worker: StoreWorker) -> TaxBook:
    settings = loaded.config.settings
    directory = UniverseDirectory.from_settings(settings)
    await describe_pinned(directory, worker)
    return TaxBook(
        settings,
        TAX_POLICIES.resolve(loaded.profile, settings),
        worker=worker,
        directory=directory,
        broker_profile=loaded.env.ibkr_profile,
    )


def _income_rows(store: Store, year: int) -> list[IncomeRow]:
    """The income of ``year`` the cash showed, each with what the saved record made of it."""
    taken = {one.entry_id: one for one in entry_repo.taken_entries(store) if one.entry == "flow"}
    return [
        IncomeRow(
            label=f"F{item.flow_id} {item.flow.category.value} ({item.flow.currency})",
            received_on=item.received_on,
            income=None if (one := taken.get(item.flow_id)) is None else one.income,
            detail="the next heartbeat counts it" if one is None else one.detail,
        )
        for item in entry_repo.income_flows(store)
        if item.received_on.year == year
    ]


def _tax_report(loaded: Loaded, out: TextIO) -> int:
    settings = loaded.config.settings
    year: int = loaded.args.year
    first, last = year_bounds(year)

    async def work(worker: StoreWorker) -> str:
        book = await _tax_book(loaded, worker)
        engine = await book.engine()
        realisations = await worker.run(lots_repo.realisations_between, since=first, until=last)
        settled = {s.tax_year: s for s in engine.ledger.settled()}
        summary = settled.get(year) or engine.ledger.provisional(year)
        identities = {
            str(conid): facts.isin for conid, facts in universe_tax_facts(settings.universe).items()
        }
        identities.update(
            {
                str(s.conid): s.isin
                for s in await worker.run(thesis_repo.pinned_shares)
                if s.isin is not None
            }
        )
        return annual_csv(
            year,
            realisations=realisations,
            lots=engine.lots(),
            windows=engine.loss_windows(),
            summary=summary,
            settled=year in settled,
            identities=identities,
            income=await worker.run(_income_rows, year),
        )

    try:
        text = _run(loaded, work)
    except ObliskError as exc:
        print(f"the report cannot be made: {exc}", file=out)
        return EXIT_INVALID
    target: Path | None = loaded.args.out
    if target is None:
        print(text, end="", file=out)
    else:
        target.write_text(text, encoding="utf-8")
        print(f"the {year} report is in {target} (not tax advice)", file=out)
    return EXIT_OK


def _lot_line(lot: TaxLot) -> str:
    deferred = f", carrying a loss of {lot.deferred_loss:.2f}" if lot.deferred_loss else ""
    return (
        f"{lot.security}: {lot.quantity:f} bought {lot.acquired_on.isoformat()} for "
        f"{lot.cost:.2f}{deferred}"
    )


def _rebuild_lines(made: Rebuild) -> list[str]:
    """What the record says now and what it would say, where the two differ."""
    lines = ["the tax record worked out again from everything recorded, now -> after:"]
    for outcome in sorted({*made.outcomes_before, *made.outcomes_after}):
        now, after = made.outcomes_before.get(outcome, 0), made.outcomes_after.get(outcome, 0)
        lines.append(f"  fills {outcome}: {now} -> {after}")
    years = [
        {y.tax_year: (y.gains, y.income) for y in s.ledger.years} for s in (made.before, made.after)
    ]
    for year in sorted({*years[0], *years[1]}):
        was, would = (found.get(year, (ZERO, ZERO)) for found in years)
        lines += [
            f"  {what} of {year}: {now:.2f} -> {after:.2f}"
            for what, now, after in zip(("gains", "income"), was, would, strict=True)
            if what == "gains" or now or after
        ]
    held = [Counter(map(_lot_line, state.lots)) for state in (made.before, made.after)]
    lines += [f"  lot dropped: {line}" for line in (held[0] - held[1]).elements()]
    lines += [f"  lot made: {line}" for line in (held[1] - held[0]).elements()]
    if made.waiting is not None:
        lines.append(f"  the next heartbeat goes on from here: {made.waiting}")
    return lines


def _tax_rebuild(loaded: Loaded, out: TextIO) -> int:
    """A paper account's tax record worked out again. Recording it needs the service stopped: a
    heartbeat taking a fill meanwhile would save its lots over the new ones."""
    confirm: bool = loaded.args.confirm

    async def work(worker: StoreWorker) -> int:
        book = await _tax_book(loaded, worker)
        made = await book.rebuild(actor=OWNER_ACTOR, reason=loaded.args.reason, save=confirm)
        print("\n".join(_rebuild_lines(made)), file=out)
        if not confirm:
            return _unconfirmed(out)
        print("recorded; the results of before stay in the store and count no more", file=out)
        return EXIT_OK

    lock = loaded.env.require_data_dir() / loaded.config.settings.paths.service_lock
    try:
        if not confirm:
            return _run(loaded, work)
        with ServiceLock(lock, command="tax rebuild"):
            return _run(loaded, work)
    except ObliskError as exc:
        print(f"refused: {exc}", file=out)
        return EXIT_INVALID


# ── what the account held before the bot ──


def _opening_line(lot: OpeningLot) -> str:
    return (
        f"L{lot.opening_id or ' (new)'} {lot.security}: {lot.quantity:f} bought "
        f"{lot.acquired_on.isoformat()} for {lot.cost:.2f} ({lot.note})"
    )


def _openings_changed(
    loaded: Loaded,
    out: TextIO,
    change: Callable[[list[OpeningLot]], tuple[list[OpeningLot], str]],
    write: Callable[[Store], str],
) -> int:
    """Show what ``change`` to the opening lots makes of the record; with ``--confirm``,
    ``write`` it. The next heartbeat works the record out with it."""

    async def work(worker: StoreWorker) -> int:
        book = await _tax_book(loaded, worker)
        entered = await worker.run(entry_repo.openings)
        after, described = change([one for one in entered if one.cancelled_at is None])
        print(described, file=out)
        print("\n".join(_rebuild_lines(await book.with_openings(after))), file=out)
        if not loaded.args.confirm:
            return _unconfirmed(out)
        print(await worker.run(write), file=out)
        return EXIT_OK

    try:
        return _run(loaded, work)
    except (ObliskError, ValueError) as exc:
        print(f"refused: {exc}", file=out)
        return EXIT_INVALID


def _opening_add(loaded: Loaded, out: TextIO) -> int:
    args = loaded.args
    base = loaded.config.settings.account.base_currency
    if args.currency == base:
        print(f"refused: {base} is the account's own currency: it has no lots", file=out)
        return EXIT_INVALID
    try:
        opening = OpeningLot(
            security=str(args.conid) if args.currency is None else f"CCY:{args.currency}",
            acquired_on=args.bought,
            quantity=_amount(args.quantity),
            cost=_amount(args.cost),
            entered_at=utc_now(),
            entered_by=OWNER_ACTOR,
            note=args.note,
        )
    except (LedgerRefusal, ValueError) as exc:
        print(f"refused: {exc}", file=out)
        return EXIT_INVALID

    def write(store: Store) -> str:
        made = entry_repo.add_opening(store, opening)
        return f"recorded as L{made.opening_id}; the next heartbeat counts it"

    return _openings_changed(
        loaded, out, lambda held: ([*held, opening], _opening_line(opening)), write
    )


def _opening_cancel(loaded: Loaded, out: TextIO) -> int:
    number: int = loaded.args.number

    def without(held: list[OpeningLot]) -> tuple[list[OpeningLot], str]:
        found = next((one for one in held if one.opening_id == number), None)
        if found is None:
            raise LedgerRefusal(f"there is no opening lot L{number}, or it is cancelled")
        return [one for one in held if one is not found], f"cancel {_opening_line(found)}"

    def write(store: Store) -> str:
        entry_repo.cancel_opening(store, number, at=utc_now())
        return f"L{number} cancelled; the next heartbeat leaves it out"

    return _openings_changed(loaded, out, without, write)


def _opening_list(loaded: Loaded, out: TextIO) -> int:
    async def work(worker: StoreWorker) -> int:
        entered = await worker.run(entry_repo.openings)
        print(f"opening lots ({sum(one.cancelled_at is None for one in entered)}):", file=out)
        for one in entered:
            state = "" if one.cancelled_at is None else ", cancelled"
            print(f"  {_opening_line(one)}{state}", file=out)
        return EXIT_OK

    return _run(loaded, work)


# ── the parser ──


def add_capital_commands(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    add_viability_command(commands)
    cash = commands.add_parser("cash", help="deposits, withdrawals and unexplained cash")
    actions = cash.add_subparsers(dest="action", required=True, metavar="ACTION")

    def confirm(parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "--confirm", action="store_true", help="record it: without it nothing is recorded"
        )

    def income(parser: argparse.ArgumentParser) -> None:
        """What a dividend or interest may say beyond its amount, for the tax record."""
        parser.add_argument(
            "--paid-on",
            type=date.fromisoformat,
            help="a dividend or interest: the day it was paid (default: when the cash showed it)",
        )
        parser.add_argument("--gross", help="a dividend or interest: the amount before tax")
        parser.add_argument("--withheld", help="a dividend or interest: the tax kept at source")
        parser.add_argument("--country", help="the country that kept it, two letters such as US")

    deposit = actions.add_parser("deposit", help="money you added to the account")
    deposit.add_argument("amount", help="the amount, such as 1237.57")
    deposit.add_argument("--currency", help="its currency (default: the base currency)")
    deposit.add_argument("--date", type=date.fromisoformat, help="the day it was made (YYYY-MM-DD)")
    deposit.add_argument("--note", help="anything worth recording")
    confirm(deposit)
    deposit.set_defaults(handler=_cash_deposit)

    reserve = actions.add_parser("reserve", help="money you will take out by a date")
    reserve.add_argument("amount", help="the amount, such as 1000")
    reserve.add_argument(
        "--by", type=date.fromisoformat, required=True, help="the day you need it (YYYY-MM-DD)"
    )
    reserve.add_argument("--currency", help="its currency (default: the base currency)")
    reserve.add_argument("--reason", help="what it is for")
    confirm(reserve)
    reserve.set_defaults(handler=_cash_reserve)

    withdrawn = actions.add_parser("withdrawn", help="you took a reserved amount out")
    withdrawn.add_argument("id", help="the reservation, R<number> (`cash list` shows it)")
    confirm(withdrawn)
    withdrawn.set_defaults(handler=_cash_withdrawn)

    cancel = actions.add_parser("cancel", help="cancel a reservation or an unshown flow")
    cancel.add_argument("id", help="R<number> or F<number> (`cash list` shows them)")
    confirm(cancel)
    cancel.set_defaults(handler=_cash_cancel)

    classify = actions.add_parser("classify", help="explain an unexplained cash change")
    classify.add_argument("id", help="the cash event, E<number>")
    classify.add_argument("kind", choices=CLASSIFICATIONS, help="what it is")
    whose = classify.add_mutually_exclusive_group()
    whose.add_argument(
        "--outside-book",
        action="store_true",
        help="it does not belong to the managed book (interest on the account's own cash, an "
        "unmanaged holding's dividend)",
    )
    whose.add_argument(
        "--in-book",
        action="store_true",
        help="it belongs to the managed book (a dividend of something the bot holds); a capped "
        "book needs one of the two",
    )
    income(classify)
    classify.add_argument("--note", help="anything worth recording")
    confirm(classify)
    classify.set_defaults(handler=_cash_classify)

    reclassify = actions.add_parser(
        "reclassify", help="correct what a flow the broker shows is (interest that was a deposit)"
    )
    reclassify.add_argument("id", help="the flow, F<number> (`cash list` shows it)")
    reclassify.add_argument("kind", choices=CLASSIFICATIONS, help="what it really is")
    book = reclassify.add_mutually_exclusive_group()
    book.add_argument(
        "--outside-book", action="store_true", help="it does not belong to the managed book"
    )
    book.add_argument("--in-book", action="store_true", help="it belongs to the managed book")
    income(reclassify)
    reclassify.add_argument("--note", help="anything worth recording")
    confirm(reclassify)
    reclassify.set_defaults(handler=_cash_reclassify)

    actions.add_parser("list", help="reservations, flows and cash events").set_defaults(
        handler=_cash_list
    )

    questions = commands.add_parser("questions", help="the questions the bot needs you to answer")
    question_actions = questions.add_subparsers(dest="action", required=True, metavar="ACTION")
    listing = question_actions.add_parser("list", help="open questions (--all: every question)")
    listing.add_argument("--all", action="store_true", help="answered and expired ones too")
    listing.set_defaults(handler=_questions_list)
    answer = question_actions.add_parser("answer", help="answer a question")
    answer.add_argument("id", help="the question, Q<number> or its number")
    answer.add_argument("option", help="the option's key (`questions list` shows them)")
    answer.add_argument("--confirm", action="store_true", help="answer: without it nothing is")
    answer.set_defaults(handler=_questions_answer)

    tax = commands.add_parser("tax", help="the tax lots on the live path")
    tax_actions = tax.add_subparsers(dest="action", required=True, metavar="ACTION")
    report = tax_actions.add_parser(
        "report", help="a year's realised results and deferred losses as CSV (not tax advice)"
    )
    report.add_argument("--year", type=int, required=True, help="the tax year")
    report.add_argument("--out", type=Path, help="write the CSV here instead of printing it")
    report.set_defaults(handler=_tax_report)
    rebuild = tax_actions.add_parser(
        "rebuild", help="work a paper account's tax record out again from its recorded fills"
    )
    rebuild.add_argument("--reason", required=True, help="why, for the record")
    confirm(rebuild)
    rebuild.set_defaults(handler=_tax_rebuild)
    opening = tax_actions.add_parser(
        "opening", help="what the real account held before the bot's first trade"
    )
    opening_actions = opening.add_subparsers(dest="opening_action", required=True, metavar="ACTION")
    add = opening_actions.add_parser("add", help="enter one purchase of what the account held")
    what = add.add_mutually_exclusive_group(required=True)
    what.add_argument("--conid", type=int, help="the security, by IBKR's contract number")
    what.add_argument("--currency", help="or a foreign currency, such as USD")
    add.add_argument("--quantity", required=True, help="units, as the account shows them today")
    add.add_argument(
        "--cost", required=True, help="what they cost in all, in the base currency, fees included"
    )
    add.add_argument(
        "--bought", type=date.fromisoformat, required=True, help="the day they were bought"
    )
    add.add_argument("--note", required=True, help="where the figures come from, for the record")
    confirm(add)
    add.set_defaults(handler=_opening_add)
    drop = opening_actions.add_parser(
        "cancel",
        help="take back an entry made by mistake (enter the right one first when a sale the record "
        "counts rests on it)",
    )
    drop.add_argument("number", type=int, help="its number (`tax opening list`)")
    confirm(drop)
    drop.set_defaults(handler=_opening_cancel)
    opening_actions.add_parser("list", help="every entry, the cancelled ones marked").set_defaults(
        handler=_opening_list
    )


def add_external_commands(
    holding_actions: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    """``holdings external add|list|remove``."""
    external = holding_actions.add_parser(
        "external", help="holdings at brokers with no readable API, entered by hand"
    )
    actions = external.add_subparsers(dest="external_action", required=True, metavar="ACTION")
    add = actions.add_parser(
        "add", help="record or update a holding (keyed on broker, symbol, ISIN)"
    )
    add.add_argument("--broker", required=True, help="where it is held, such as DEGIRO")
    add.add_argument("--symbol", required=True, help="its ticker as the broker shows it")
    add.add_argument("--isin", help="its ISIN, part of the key")
    add.add_argument("--quantity", required=True, help="units held")
    add.add_argument("--currency", required=True, help="the listing's currency")
    add.add_argument("--value", required=True, help="its value now in the base currency")
    add.add_argument(
        "--as-of",
        type=date.fromisoformat,
        help="when you last confirmed the figure (default today); staleness is measured from it",
    )
    add.add_argument("--sector", help="its sector, for the sector caps")
    add.add_argument("--country", help="its country (two letters), for the country caps")
    add.add_argument("--notes", help="anything worth recording")
    add.set_defaults(handler=_external_add)
    actions.add_parser("list", help="every external holding, the stale ones marked").set_defaults(
        handler=_external_list
    )
    remove = actions.add_parser("remove", help="you no longer hold it")
    remove.add_argument("holding_id", type=int, help="its id (`holdings external list`)")
    remove.set_defaults(handler=_external_remove)
