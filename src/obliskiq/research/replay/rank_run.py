"""The exam's run (H19): the names fixed, the probe, then every batch once, then the invalid ones
once more.

**The names** of every registered sheet are drawn and stored before any call
(:func:`prepare`): a stopped run asks about the same ones, and the cost is of the real questions.

**A model's setting** is read from what is stored, never kept apart: the first setting until its
first check (the first ten batches, on control sheets) has fewer than eight valid answers, then
the fallback, whose own first check, failed too, leaves the model **not evaluable**. The choice
looks at whether answers are complete, never at an outcome.

**The order.** The probe of every model; then each model's batches, the control sheets first, in
date order; then, when no model has one left, a second turn for each invalid batch. A call the
provider refuses is stored nowhere and asked again later in the run; after
``llm.replay.max_failures_in_a_row`` of them the run stops and the next one resumes it.

**The cap** (``llm.replay.max_usd``) covers all the replay's store has cost, at the paid price: a
provider's free plan charges nothing and is counted as if it did (DECISIONS D217). A run is
refused when that plus the worst case of every question and batch left, each at its full output
allowance, would pass it; each call is checked again before it is made. A second turn is paid from
what the cap leaves, and not asked when it leaves too little.

Nothing here reads an outcome except to know, for the probe, which way a price went.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import dataclasses
import hashlib
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Final

import httpx
from pydantic import ValidationError

from ...config.schema import ObliskConfig
from ...domain.sources import ExtractionStatus
from ...errors import ReplayRefusedError
from ...llm.analyst import problems
from ...llm.analyst_prompts import schema_of
from ...llm.transport import TRANSPORTS, cost_usd
from ...store import ranking as ranking_repo
from ...store import replay as replay_repo
from ...store.db import Store
from ...store.ranking import RankedName, RankingCall, Setting
from ...store.worker import StoreWorker
from ...util.http import RetryPolicy
from ..prereg_ranking import AnalystRankingSpec
from .plan import cutoff_status
from .prices import History, Sessions
from .probe import Probe, ProbeRules, Question, draw_of, listed_questions
from .rank_sheet import RankAnswer, batch_messages, parse_answers, pool_at

FIRST: Final[Setting] = "first"
FALLBACK: Final[Setting] = "fallback"

type Tell = Callable[[str], None]


@dataclass(frozen=True, slots=True, order=True)
class Batch:
    """One batch of a sheet: its number from 1."""

    sheet_date: date
    number: int


@dataclass(frozen=True, slots=True)
class ModelState:
    """Where a model's exam stands, from what is stored."""

    name: str
    setting: Setting
    evaluable: bool
    #: Batches never asked under the setting, in the order they are asked.
    pending: tuple[Batch, ...] = ()
    #: Those of the setting's first check: no other batch is asked while one is left.
    checking: tuple[Batch, ...] = ()
    #: Batches asked once and invalid.
    invalid: tuple[Batch, ...] = ()
    asked: int = 0
    valid: int = 0


# ── what is asked ──


def exam_sheets(spec: AnalystRankingSpec) -> tuple[date, ...]:
    """The control sheets, then the ones after the cutoff, each in date order."""
    return spec.dates.before.days + spec.dates.after.days


def names_a_sheet(spec: AnalystRankingSpec, setting: Setting, day: date) -> int:
    held = spec.question if setting == FIRST else spec.question.fallback
    control = day <= spec.dates.before.last
    return (held.control_names_a_sheet if control else None) or held.names_a_sheet


def names_a_batch(spec: AnalystRankingSpec, setting: Setting) -> int:
    question = spec.question
    return question.names_a_batch if setting == FIRST else question.fallback_names_a_batch


def allowance(spec: AnalystRankingSpec, setting: Setting, model: str) -> int:
    question = spec.question
    held = question.output_tokens if setting == FIRST else question.fallback.output_tokens
    return held[model]


def batches_of(spec: AnalystRankingSpec, setting: Setting) -> tuple[Batch, ...]:
    size = names_a_batch(spec, setting)
    return tuple(
        Batch(day, n)
        for day in exam_sheets(spec)
        for n in range(1, names_a_sheet(spec, setting, day) // size + 1)
    )


def check_models(spec: AnalystRankingSpec, settings: ObliskConfig) -> None:
    """Refuse a model configured unlike its registration."""
    for model in spec.models:
        problem = cutoff_status(model, settings)
        if problem is not None:
            raise ReplayRefusedError(f"the exam is refused: {problem}")


def _setting_state(
    spec: AnalystRankingSpec, name: str, setting: Setting, calls: Iterable[RankingCall]
) -> ModelState:
    """A model's batches under one setting; not evaluable once its first check has failed."""
    done: dict[Batch, list[RankingCall]] = {}
    for call in calls:
        if call.setting == setting:
            done.setdefault(Batch(call.sheet_date, call.batch), []).append(call)
    check = spec.question.first_check
    every = batches_of(spec, setting)
    first = every[: check.batches]
    checking = tuple(batch for batch in first if batch not in done)
    passed = sum(1 for b in first for call in done.get(b, ()) if call.turn == 1 and call.valid)
    asked = len(done)
    valid = sum(1 for held in done.values() if any(call.valid for call in held))
    if not checking and passed < check.min_valid:
        return ModelState(name, setting, evaluable=False, asked=asked, valid=valid)
    return ModelState(
        name,
        setting,
        evaluable=True,
        pending=tuple(batch for batch in every if batch not in done),
        checking=checking,
        invalid=tuple(b for b in every if len(done.get(b, ())) == 1 and not done[b][0].valid),
        asked=asked,
        valid=valid,
    )


def model_state(
    spec: AnalystRankingSpec, settings: ObliskConfig, name: str, calls: Iterable[RankingCall]
) -> ModelState:
    """A model's setting and what it still owes, from its stored batches."""
    model_id = settings.llm.models[name].model_id
    mine = [call for call in calls if call.model_id == model_id]
    found = _setting_state(spec, name, FIRST, mine)
    return found if found.evaluable else _setting_state(spec, name, FALLBACK, mine)


# ── the names and the probe's questions ──


def prepare(store: Store, settings: ObliskConfig, spec: AnalystRankingSpec, *, tell: Tell) -> int:
    """Draw and store the names of every sheet not held yet; the count of sheets drawn now."""
    held = ranking_repo.named_sheets(store, spec.id)
    owed = [day for day in exam_sheets(spec) if day not in held]
    for done, day in enumerate(owed, start=1):
        names = pool_at(store, settings, as_of=day, seed=spec.probe.seed)
        if len(names) < spec.question.names_a_sheet:
            raise ReplayRefusedError(
                f"only {len(names)} names can be drawn on {day.isoformat()}, "
                f"{spec.question.names_a_sheet} needed: load the replay's store first"
            )
        ranking_repo.record_names(store, spec.id, names)
        tell(f"names drawn for {day.isoformat()} ({done} of {len(owed)}): {len(names)}")
    return len(owed)


def outcome(
    history: History | None, horizon: tuple[date, date] | None, *, max_age_days: int
) -> float | None:
    """A name's gross total return over the horizon; ``None`` without one."""
    if history is None or horizon is None:
        return None
    growth = history.growth(*horizon, max_age_days=max_age_days)
    return None if isinstance(growth, str) else growth


def probe_questions(
    store: Store,
    spec: AnalystRankingSpec,
    *,
    histories: Mapping[str, History],
    sessions: Sessions,
) -> list[Question]:
    """The probe's questions, drawn among every name the draw could take with an outcome."""
    pools: dict[date, dict[str, float]] = {}
    companies: dict[date, dict[str, str]] = {}
    for day in exam_sheets(spec):
        horizon = sessions.horizon(day, spec.outcome.horizon_sessions)
        names = ranking_repo.names_of(store, spec.id, day)
        companies[day] = {name.ticker: name.name for name in names}
        pools[day] = {
            name.ticker: growth
            for name in names
            if (
                growth := outcome(
                    histories.get(name.ticker),
                    horizon,
                    max_age_days=spec.outcome.max_mark_age_days,
                )
            )
            is not None
        }
        if len(pools[day]) < spec.outcome.min_graded_a_sheet:
            raise ReplayRefusedError(
                f"only {len(pools[day])} names of {day.isoformat()} have an outcome: the prices "
                "held do not cover it (obliskiq research replay load)"
            )
    return draw_of(
        pools,
        companies,
        seed=spec.probe.seed,
        questions_per_quarter=spec.probe.questions_per_quarter,
    )


def probe_rules(spec: AnalystRankingSpec) -> ProbeRules:
    return ProbeRules(
        words=listed_questions(spec.outcome.horizon_sessions),
        questions_a_call=spec.probe.questions_a_call,
        min_answers=float(spec.probe.min_call_answers),
        output_tokens=spec.probe.output_tokens,
        attempts=spec.probe.attempts,
        read=lambda store: ranking_repo.probes(store, spec.id),
        record=lambda store, answers: ranking_repo.record_probes(store, spec.id, answers),
    )


# ── the run ──


@dataclass(frozen=True, slots=True)
class Quote:
    """What is left to ask a model and its worst case at the prices of ``on``, in US dollars."""

    model: str
    on: date
    setting: Setting
    questions: int
    batches: int
    #: Requests to the provider: the memory questions' calls and the batches, each once.
    calls: int
    worst_usd: float
    #: The same were the first check still to come to send the model to the fallback.
    fallback_usd: float


@dataclass(slots=True)
class RankRun:
    """What a run did."""

    asked: int = 0
    invalid: int = 0
    refused: int = 0
    cost_usd: float = 0.0


class Ranker:
    """Asks each model its probe and its batches, inside the cap, resumably."""

    def __init__(
        self,
        settings: ObliskConfig,
        spec: AnalystRankingSpec,
        *,
        client: httpx.AsyncClient,
        worker: StoreWorker,
        keys: Mapping[str, str | None],
        now: Callable[[], datetime],
        tell: Tell,
    ) -> None:
        self._settings = settings
        self._spec = spec
        self._client = client
        self._worker = worker
        self._keys = keys
        self._now = now
        self._tell = tell
        self._cap = settings.llm.replay.max_usd
        self._policy = dataclasses.replace(
            RetryPolicy.from_settings(settings.http),
            timeout_seconds=float(settings.llm.analyst.request_timeout_seconds),
        )
        self._schema = schema_of(RankAnswer)
        self._probe = Probe(
            settings, probe_rules(spec), client=client, worker=worker, keys=keys, now=now
        )
        self._models = tuple(model.name for model in spec.models)
        self._sheets: dict[date, list[RankedName]] = {}
        self._report = RankRun()
        self._in_a_row = 0

    # ── what is left, and its worst case ──

    async def _question(
        self, setting: Setting, batch: Batch
    ) -> tuple[list[RankedName], list[dict[str, str]]]:
        question = self._spec.question
        if batch.sheet_date not in self._sheets:
            self._sheets[batch.sheet_date] = await self._worker.run(
                ranking_repo.names_of,
                self._spec.id,
                batch.sheet_date,
                first=question.names_a_sheet,
            )
        size = names_a_batch(self._spec, setting)
        names = self._sheets[batch.sheet_date][(batch.number - 1) * size : batch.number * size]
        return names, batch_messages(names, as_of=batch.sheet_date, shown=question.shown)

    def _sent(self, messages: Sequence[Mapping[str, str]]) -> int:
        """The tokens of a question, estimated from its characters."""
        characters = sum(len(m["content"]) for m in messages)
        return int(characters / self._settings.llm.budget.chars_per_token_estimate) + 1

    async def _worst(
        self, model: str, setting: Setting, batches: Iterable[Batch], *, on: date
    ) -> float:
        """Every batch once, at its full output allowance."""
        config = self._settings.llm.models[model]
        cap = allowance(self._spec, setting, model)
        total = 0.0
        for batch in batches:
            _, messages = await self._question(setting, batch)
            total += cost_usd(config, self._sent(messages), cap, on=on)
        return total

    async def _state(self, model: str) -> ModelState:
        calls = await self._worker.run(ranking_repo.calls, self._spec.id)
        return model_state(self._spec, self._settings, model, calls)

    async def _batches_worst(self, *, on: date) -> float:
        """The batches every model still has to be asked once."""
        total = 0.0
        for model in self._models:
            state = await self._state(model)
            total += await self._worst(model, state.setting, state.pending, on=on)
        return total

    async def quotes(self, questions: Sequence[Question], *, on: date) -> list[Quote]:
        """What each model still has to be asked, and its worst case at the prices of ``on``."""
        found = []
        for model in self._models:
            state = await self._state(model)
            owed = await self._probe.pending(model, questions)
            probe = self._probe.worst_cost(model, owed, on=on)
            left = await self._worst(model, state.setting, state.pending, on=on)
            fallback = left
            if state.setting == FIRST and state.checking:
                fallback = await self._worst(
                    model, FIRST, state.checking, on=on
                ) + await self._worst(model, FALLBACK, batches_of(self._spec, FALLBACK), on=on)
            found.append(
                Quote(
                    model=model,
                    on=on,
                    setting=state.setting,
                    questions=sum(len(call) for call in owed),
                    batches=len(state.pending),
                    calls=len(owed) + len(state.pending),
                    worst_usd=probe + left,
                    fallback_usd=probe + fallback,
                )
            )
        return found

    async def unfinished(self, questions: Sequence[Question]) -> str | None:
        """What is still to be asked, or ``None``: an invalid batch is owed a second turn while
        the cap leaves room for it."""
        today = self._now().date()
        spent = await self._spent()
        owed = []
        for model in self._models:
            state = await self._state(model)
            left = sum(len(call) for call in await self._probe.pending(model, questions))
            again = 0
            for batch in state.invalid:
                worst = await self._worst(model, state.setting, [batch], on=today)
                again += spent + worst <= self._cap
            if left or state.pending or again:
                owed.append(
                    f"{model}: {left} memory questions, {len(state.pending)} batches, {again} "
                    "second turns"
                )
        return "; ".join(owed) or None

    async def _spent(self) -> float:
        return await self._worker.run(replay_repo.replay_spend)

    async def _refuse_past_cap(self, worst: float, what: str) -> None:
        spent = await self._spent()
        if spent + worst > self._cap:
            raise ReplayRefusedError(
                f"{what}: spent {spent:.2f} plus its worst case {worst:.2f} USD passes "
                f"llm.replay.max_usd {self._cap:.2f}; nothing is asked (it needs at least "
                f"{spent + worst:.2f}, the owner's to set)"
            )

    # ── the run ──

    async def run(self, questions: Sequence[Question]) -> RankRun:
        """The probe, every batch once, then the invalid ones once more; refused past the cap."""
        self._report = RankRun()
        self._in_a_row = 0
        llm = self._settings.llm
        missing = {
            llm.provider_of(model).key_env
            for model in self._models
            if self._keys.get(llm.models[model].provider) is None
        }
        if missing:
            raise ReplayRefusedError(f"{', '.join(sorted(missing))} unset: nothing is asked")
        left = await self.quotes(questions, on=self._now().date())
        await self._refuse_past_cap(sum(q.worst_usd for q in left), "the exam")
        for model in self._models:
            await self._probe_of(model, questions)
        for model in self._models:
            await self._first_turns(model)
        for model in self._models:
            await self._second_turns(model)
        return self._report

    def _refused(self, what: str, cause: Exception) -> None:
        """Count a call that failed; too many in a row stop the run, to be resumed."""
        self._report.refused += 1
        self._in_a_row += 1
        if self._in_a_row >= self._settings.llm.replay.max_failures_in_a_row:
            raise ReplayRefusedError(
                f"{what}. {self._in_a_row} calls failed in a row: the run stops here, nothing of "
                "them is stored, and the next one resumes it (a provider's quota resets, for one)"
            ) from cause

    async def _probe_of(self, model: str, questions: Sequence[Question]) -> None:
        while owed := await self._probe.pending(model, questions):
            for call in owed:
                worst = self._probe.worst_cost(model, [call], on=self._now().date())
                await self._refuse_past_cap(worst, f"a memory call of {model}")
                try:
                    answers = await self._probe.ask(model, call)
                except ReplayRefusedError as exc:  # it failed: its questions stay pending
                    self._refused(str(exc), exc)
                    continue
                self._in_a_row = 0
                self._report.asked += 1
                self._report.cost_usd += sum(answer.cost_usd for answer in answers)
            tried = sum(len(call) for call in owed)
            self._tell(f"{model}: {tried} memory questions tried, {len(questions)} in all")

    async def _first_turns(self, model: str) -> None:
        setting: Setting | None = None
        while True:
            state = await self._state(model)
            if not state.evaluable:
                self._tell(
                    f"{model}: not evaluable, too few whole answers in its first check on the "
                    "fallback too"
                )
                return
            todo = state.checking or state.pending
            if not todo:
                self._tell(f"{model}: {state.asked} batches asked, {state.valid} valid")
                return
            if state.setting != setting:
                setting = state.setting
                worst = await self._batches_worst(on=self._now().date())
                await self._refuse_past_cap(worst, f"the batches left, {model} on its {setting}")
            for batch in todo:
                await self._ask(model, state.setting, batch, turn=1)
            self._tell(f"{model}: {len(todo)} batches tried, {await self._spent():.2f} USD spent")

    async def _second_turns(self, model: str) -> None:
        state = await self._state(model)
        for done, batch in enumerate(state.invalid):
            worst = await self._worst(model, state.setting, [batch], on=self._now().date())
            if await self._spent() + worst > self._cap:
                self._tell(
                    f"{model}: {len(state.invalid) - done} invalid batches not asked again, the "
                    "cap leaves too little"
                )
                return
            await self._ask(model, state.setting, batch, turn=2)

    async def _ask(self, model: str, setting: Setting, batch: Batch, *, turn: int) -> None:
        """One batch, stored as produced; a refusal is stored nowhere and counted in a row."""
        config = self._settings.llm.models[model]
        provider = self._settings.llm.provider_of(model)
        key = self._keys.get(config.provider)
        if key is None:  # pragma: no cover - the keys are checked before any call
            raise ReplayRefusedError(f"{provider.key_env} unset")
        what = f"{model} on {batch.sheet_date.isoformat()}, batch {batch.number}"
        await self._refuse_past_cap(
            await self._worst(model, setting, [batch], on=self._now().date()), what
        )
        names, messages = await self._question(setting, batch)
        cap = allowance(self._spec, setting, model)
        try:
            reply = await TRANSPORTS[provider.protocol](
                self._client,
                base_url=str(provider.base_url),
                key=key,
                model_id=config.model_id,
                messages=messages,
                schema=self._schema,
                temperature=float(self._spec.question.temperature),
                max_tokens=cap,
                policy=self._policy,
                worst_input_tokens=self._sent(messages),
                api_version=provider.api_version,
            )
        except Exception as exc:  # the call failed: nothing of it is stored
            self._refused(f"{what}: {type(exc).__name__}: {exc}", exc)
            return
        self._in_a_row = 0
        found: dict[int, float] = {}
        error = None
        needed = float(self._spec.question.min_batch_answers)
        try:
            found = parse_answers(reply.content, asked=len(names), needed=needed)
        except (ValidationError, ValueError) as exc:
            error = problems(exc)
            self._report.invalid += 1
        call = RankingCall(
            provider=config.provider,
            model_id=config.model_id,
            setting=setting,
            sheet_date=batch.sheet_date,
            batch=batch.number,
            turn=turn,
            status=ExtractionStatus.OK if error is None else ExtractionStatus.INVALID,
            asked=len(names),
            output=reply.content,
            error=error,
            prompt_sha256=hashlib.sha256(json.dumps(messages).encode()).hexdigest(),
            input_tokens=reply.input_tokens,
            output_tokens=reply.output_tokens,
            cost_usd=cost_usd(
                config, reply.input_tokens, reply.output_tokens, on=self._now().date()
            ),
            produced_at=self._now(),
            answers={names[item - 1].cik: p for item, p in found.items()},
        )
        await self._worker.run(ranking_repo.record_call, self._spec.id, call)
        self._report.asked += 1
        self._report.cost_usd += call.cost_usd
