"""The run of the exam on companies' filings (H20), day by day on a provider's free plan.

**Before any question.** The allowance of the free plan is read from the service
(:meth:`Reader.allowance`): requests it refuses as malformed, which it counts and does not answer,
are sent until it names a day's quota or as many as the registration needs have passed. Under the
registered least the exam is not run. Nothing is asked before the exam that shares the key has ended
(:func:`others_done`), nor of a model that is configured unlike its registration or that has a
price.

**The order.** The memory questions; the first check (twenty events of 2024); the events of the
first reading by filing date; then the invalid ones once more. Those of the second reading, only
once the first is made.

**The setting** is read from what is stored: the first one until its first check has too few valid
answers, then the provider's own temperature, whose own first check, failed too, leaves the model
**not evaluable**. The choice looks at whether answers are valid, never at an outcome.

A call is made once (:func:`one_try`). One the provider refuses is stored nowhere and stays pending;
the next waits a minute. When the day's quota is what refuses it the run ends there, and the next
run goes on from the same question; so it does after ``llm.replay.max_failures_in_a_row`` refusals
of another kind. A reply without a text is no refusal but an invalid answer, or one filing the
model will not answer about would hold the reading for ever. Nothing here reads an outcome.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import asyncio
import dataclasses
import hashlib
import json
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final

import httpx
from pydantic import ValidationError

from ...config.schema import ObliskConfig
from ...config.schema_llm import LlmModelConfig
from ...domain.sources import ExtractionStatus
from ...errors import ReplayRefusedError
from ...llm.analyst import problems
from ...llm.analyst_prompts import schema_of
from ...llm.transport import TRANSPORTS, LlmCallError, NoAnswerError, Reply
from ...store import ranking as ranking_repo
from ...store import reading as reading_repo
from ...store import sources as source_repo
from ...store.db import Store
from ...store.reading import MemoryQuestion, ReadingCall, ReadingEvent, Setting
from ...store.worker import StoreWorker
from ...util.http import RetryPolicy
from ..patterns import REGISTRY_PATH, RegistryError, registry_entries
from ..prereg_reading import AnalystReadingSpec, Group
from .plan import cutoff_status
from .probe import Probe, ProbeRules, Question
from .read_sheet import ReadAnswer, check_events, chosen, event_messages, memory_words, parse_answer
from .sources import HTTP_OK, SOURCE, Sleep

type Tell = Callable[[str], None]

FIRST: Final[Setting] = "first"
FALLBACK: Final[Setting] = "fallback"
#: The command that reads the files, fixes the events and reads their texts.
LOAD: Final = "obliskiq research replay read --load"
#: The exam that asks with the same free key until it ends.
BEFORE_IT: Final = "H19"
#: The store's record of the calls a day the free plan gives the model.
ALLOWANCE_TARGET: Final = "reading:allowance:"
#: What Google calls a day's quota in a refusal, and one of requests and not of tokens.
DAY: Final = "PerDay"
REQUESTS: Final = "Requests"
TOO_MANY: Final = 429
#: A picture no model can open: the service counts the request and refuses it, at no cost.
MALFORMED: Final = {
    "contents": [
        {"role": "user", "parts": [{"inlineData": {"mimeType": "image/png", "data": "AAAA"}}]}
    ],
    "generationConfig": {"maxOutputTokens": 1},
}
BAD_REQUEST: Final = 400
SECONDS_A_MINUTE: Final = 60.0
#: How often a run says where it is.
TOLD_EVERY: Final = 50


# ── what may be asked ──


def model_of(spec: AnalystReadingSpec, settings: ObliskConfig) -> LlmModelConfig:
    """The registered model as configured; refused when they differ or when it costs anything."""
    problem = cutoff_status(spec.model, settings)
    if problem is not None:
        raise ReplayRefusedError(f"the exam is refused: {problem}")
    model = settings.llm.models[spec.model.name]
    if model.effort != spec.question.reasoning:
        raise ReplayRefusedError(
            f"{model.model_id} is configured to think at {model.effort}, registered at "
            f"{spec.question.reasoning}"
        )
    prices = [model.input_usd_per_million, model.output_usd_per_million]
    if model.later_prices is not None:
        prices += [
            model.later_prices.input_usd_per_million,
            model.later_prices.output_usd_per_million,
        ]
    if any(prices):
        raise ReplayRefusedError(
            f"{model.model_id} has a price: the exam is free or it is not run (its registration's "
            f"max_usd is {spec.max_usd})"
        )
    return model


def others_done(root: Path | None) -> None:
    """Refuse to ask while the exam that shares the free key has no outcome in the registry."""
    if root is None:
        raise RegistryError("no repository holds the research files (an installed wheel)")
    entries = [
        e for e in registry_entries(root / REGISTRY_PATH) if e.get("hypothesis") == BEFORE_IT
    ]
    if not any(entry.get("outcome") or entry.get("replaced_by") for entry in entries):
        raise ReplayRefusedError(
            f"{BEFORE_IT} still asks with the same free key: nothing is asked before "
            f"{REGISTRY_PATH.name} has its outcome"
        )


def allowance_held(store: Store, model_id: str) -> int | None:
    """The calls a day the free plan was read to give the model (at least)."""
    return source_repo.target_rows(store, SOURCE, f"{ALLOWANCE_TARGET}{model_id}")


@dataclass(frozen=True, slots=True)
class DayQuota:
    """A quota of the day a refusal names, and the calls it allows (``None``: it does not say)."""

    calls: int | None


def _violations(node: object) -> Iterator[Mapping[str, object]]:
    if isinstance(node, dict):
        if "quotaId" in node:
            yield node
        for value in node.values():
            yield from _violations(value)
    elif isinstance(node, list):
        for value in node:
            yield from _violations(value)


def day_quota(body: str) -> DayQuota | None:
    """The day's quota a refusal names, or ``None``: one of a minute passes by itself."""
    if DAY not in body:
        return None
    try:
        named = [v for v in _violations(json.loads(body)) if DAY in str(v["quotaId"])]
    except ValueError:
        named = []
    sizes = [str(v.get("quotaValue", "")) for v in named if REQUESTS in str(v["quotaId"])]
    return DayQuota(min((int(size) for size in sizes if size.isdigit()), default=None))


# ── where the exam stands ──


@dataclass(frozen=True, slots=True)
class ExamState:
    """What is left to ask of one group's events, from what is stored."""

    setting: Setting
    evaluable: bool
    #: The first check's events not asked yet: no other is asked while one is left.
    checking: tuple[ReadingEvent, ...] = ()
    pending: tuple[ReadingEvent, ...] = ()
    #: Events asked once and invalid.
    again: tuple[ReadingEvent, ...] = ()
    #: The probability of each event answered under the setting, by its id.
    answers: Mapping[int, float] = dataclasses.field(default_factory=dict)

    @property
    def left(self) -> int:
        return len(self.checking) + len(self.pending) + len(self.again)


def _under(
    spec: AnalystReadingSpec,
    setting: Setting,
    check: Sequence[ReadingEvent],
    events: Sequence[ReadingEvent],
    calls: Iterable[ReadingCall],
) -> ExamState:
    done: dict[int, list[ReadingCall]] = {}
    for call in calls:
        if call.setting == setting:
            done.setdefault(call.event_id, []).append(call)
    checking = tuple(event for event in check if event.event_id not in done)
    valid = sum(1 for event in check if any(c.valid for c in done.get(event.event_id, ())))
    if not checking and valid < spec.question.first_check.min_valid:
        return ExamState(setting, evaluable=False)
    return ExamState(
        setting,
        evaluable=True,
        checking=checking,
        pending=tuple(event for event in events if event.event_id not in done),
        again=tuple(
            event
            for event in events
            if len(done.get(event.event_id, ())) == 1 and not done[event.event_id][0].valid
        ),
        answers={
            event_id: call.probability
            for event_id, held in done.items()
            for call in held
            if call.probability is not None
        },
    )


def exam_state(store: Store, spec: AnalystReadingSpec, model_id: str, group: Group) -> ExamState:
    """Where a group's questions stand under the model's setting."""
    check = check_events(reading_repo.events(store, spec.id, "check"), spec)
    parts = ("first",) if group == "all" else ("first", "second")
    events = chosen(reading_repo.events(store, spec.id, *parts), spec, group)
    calls = [call for call in reading_repo.calls(store, spec.id) if call.model_id == model_id]
    found = _under(spec, FIRST, check, events, calls)
    return found if found.evaluable else _under(spec, FALLBACK, check, events, calls)


def due_group(store: Store, spec: AnalystReadingSpec) -> Group | None:
    """The reading whose questions are asked now: the second's wait for the first to be made."""
    made = {report.companies for report in reading_repo.reports(store, spec.id)}
    if "all" not in made:
        return "all"
    return None if "small" in made else "small"


def memory_owed(store: Store, spec: AnalystReadingSpec, model_id: str) -> int:
    """The memory questions the model has not been asked."""
    done = {
        (answer.quarter, answer.seq)
        for answer in ranking_repo.probes(store, spec.id)
        if answer.model_id == model_id
    }
    return sum(1 for q in reading_repo.questions(store, spec.id) if (q.quarter, q.seq) not in done)


def unfinished(store: Store, spec: AnalystReadingSpec, model_id: str, group: Group) -> str | None:
    """What is left to ask before the group's reading, or ``None``. Nothing is, of a model that is
    not evaluable."""
    part = "first" if group == "all" else "second"
    if part not in reading_repo.fixed_parts(store, spec.id):
        return "its events are not fixed yet"
    memory = memory_owed(store, spec, model_id)
    state = exam_state(store, spec, model_id, group)
    left = state.left if state.evaluable else 0
    return f"{memory} memory questions and {left} events" if memory or left else None


def one_try(settings: ObliskConfig) -> RetryPolicy:
    """A call is made once: on the free plan every try counts, and one refused stays pending."""
    return dataclasses.replace(
        RetryPolicy.from_settings(settings.http),
        timeout_seconds=float(settings.llm.replay.reading.request_timeout_seconds),
        retries=0,
    )


def probe_rules(spec: AnalystReadingSpec, settings: ObliskConfig) -> ProbeRules:
    return ProbeRules(
        words=memory_words(spec.probe.sessions),
        questions_a_call=spec.probe.questions_a_call,
        min_answers=float(spec.probe.min_call_answers),
        output_tokens={spec.model.name: spec.question.output_tokens},
        attempts=spec.probe.attempts,
        read=lambda store: ranking_repo.probes(store, spec.id),
        record=lambda store, answers: ranking_repo.record_probes(store, spec.id, answers),
        policy=one_try(settings),
    )


# ── the run ──


class _RunOver(Exception):
    """The run ends here, and the next one goes on: the day's calls or the time are spent."""


@dataclass(slots=True)
class ReadRun:
    """What a run did."""

    asked: int = 0
    invalid: int = 0
    refused: int = 0
    #: Why it ended before the last question, if it did.
    over: str | None = None


class Reader:
    """Asks the model the memory questions and the events of the reading due, resumably."""

    def __init__(
        self,
        settings: ObliskConfig,
        spec: AnalystReadingSpec,
        *,
        client: httpx.AsyncClient,
        worker: StoreWorker,
        keys: Mapping[str, str | None],
        now: Callable[[], datetime],
        tell: Tell,
        sleep: Sleep = asyncio.sleep,
        until: datetime | None = None,
    ) -> None:
        self._settings = settings
        self._spec = spec
        self._model = model_of(spec, settings)
        self._least = spec.question.least_calls_a_day
        self._provider = settings.llm.provider_of(spec.model.name)
        key = keys.get(self._model.provider)
        if key is None:
            raise ReplayRefusedError(f"{self._provider.key_env} unset: nothing is asked")
        self._key = key
        self._client = client
        self._worker = worker
        self._now = now
        self._tell = tell
        self._sleep = sleep
        self._until = until
        self._config = settings.llm.replay.reading
        self._policy = one_try(settings)
        self._schema = schema_of(ReadAnswer)
        self._probe = Probe(
            settings, probe_rules(spec, settings), client=client, worker=worker, keys=keys, now=now
        )
        self._report = ReadRun()
        self._in_a_row = 0

    # ── the free plan ──

    async def allowance(self) -> int:
        """Read the calls a day the free plan gives the model, and keep it: the quota a refusal
        names, or the registered least once that many requests have been counted."""
        least = self._least
        url = self._config.allowance_url_template.format(model_id=self._model.model_id)
        found = least
        counted = 0
        while counted < least:
            response = await self._client.post(
                url,
                headers={"x-goog-api-key": self._key},
                json=MALFORMED,
                timeout=self._settings.http.timeout_seconds,
            )
            if response.status_code == TOO_MANY:
                quota = day_quota(response.text)
                if quota is not None:
                    found = counted if quota.calls is None else quota.calls
                    break
                await self._sleep(SECONDS_A_MINUTE)  # the minute's quota
                continue
            if response.status_code == HTTP_OK:
                raise ReplayRefusedError(
                    "the service answered a request made to be refused: its allowance cannot be "
                    "read this way"
                )
            if response.status_code == BAD_REQUEST:
                counted += 1
            else:
                self._fail(f"the service answered HTTP {response.status_code}", None)
            await self._sleep(self._config.seconds_between_calls)
        await self._keep_allowance(found)
        return found

    async def _keep_allowance(self, calls: int) -> None:
        await self._worker.run(
            source_repo.record_target,
            SOURCE,
            f"{ALLOWANCE_TARGET}{self._model.model_id}",
            at=self._now(),
            ok=True,
            rows=calls,
            detail="calls a day on the free plan, at least",
        )

    def _enough(self, calls: int | None) -> None:
        if calls is None:
            raise ReplayRefusedError(
                "the free plan's calls a day have not been read: obliskiq research replay read "
                "--allowance first"
            )
        if calls < self._least:
            raise ReplayRefusedError(
                f"the free plan gives {calls} calls a day to {self._model.model_id} and the exam "
                f"needs {self._least}: it is not run as registered, and the owner is told"
            )

    # ── the run ──

    async def run(self) -> ReadRun:
        """Everything left of the reading due, in the registered order, until the day's calls or the
        time are spent."""
        self._report = ReadRun()
        self._in_a_row = 0
        self._enough(await self._worker.run(allowance_held, self._model.model_id))
        group = await self._worker.run(due_group, self._spec)
        if group is None:
            self._report.over = "both readings are made: nothing is left to ask"
            return self._report
        await self._whole(group)
        try:
            await self._memory()
            await self._events(group)
        except _RunOver as over:
            self._report.over = str(over)
        return self._report

    async def _whole(self, group: Group) -> None:
        """Refuse to start before the events are fixed and every text they need is held."""
        part = "first" if group == "all" else "second"
        if part not in await self._worker.run(reading_repo.fixed_parts, self._spec.id):
            raise ReplayRefusedError(f"the events of the {part} reading are not fixed yet ({LOAD})")
        state = await self._worker.run(exam_state, self._spec, self._model.model_id, group)
        held = await self._worker.run(reading_repo.with_text)
        owed = (*state.checking, *state.pending, *state.again)
        missing = sum(1 for event in owed if event.event_id not in held)
        if missing:
            raise ReplayRefusedError(f"the texts of {missing} filings are not held ({LOAD})")

    async def _paced(self) -> None:
        if self._until is not None and self._now() >= self._until:
            raise _RunOver("the time given is spent: the next run goes on from here")
        await self._sleep(self._config.seconds_between_calls)

    async def _refused(self, what: str, cause: BaseException) -> None:
        """A call that failed stays pending; the day's quota, or too many in a row, end the run.
        A minute's quota and a busy moment pass by themselves, and are waited for."""
        self._report.refused += 1
        if isinstance(cause, LlmCallError) and cause.status == TOO_MANY:
            quota = day_quota(cause.body)
            if quota is not None:
                if quota.calls is not None and quota.calls < self._least:
                    await self._keep_allowance(quota.calls)
                    self._enough(quota.calls)
                raise _RunOver("the free plan's calls of the day are spent: run it again tomorrow")
        self._fail(what, cause)
        await self._sleep(SECONDS_A_MINUTE)

    def _fail(self, what: str, cause: BaseException | None) -> None:
        self._in_a_row += 1
        if self._in_a_row >= self._settings.llm.replay.max_failures_in_a_row:
            raise ReplayRefusedError(
                f"{what}. {self._in_a_row} calls failed in a row: the run stops here, nothing of "
                "them is stored, and the next one resumes it"
            ) from cause

    async def _memory(self) -> None:
        questions = [
            _question(q) for q in await self._worker.run(reading_repo.questions, self._spec.id)
        ]
        name = self._spec.model.name
        while owed := await self._probe.pending(name, questions):
            for call in owed:
                await self._paced()
                try:
                    await self._probe.ask(name, call)
                except ReplayRefusedError as exc:  # it failed: its questions stay pending
                    await self._refused(str(exc), exc.__cause__ or exc)
                    continue
                self._in_a_row = 0
                self._report.asked += 1
            self._tell(f"memory questions: {len(questions)} in all")

    async def _events(self, group: Group) -> None:
        while True:
            state = await self._worker.run(exam_state, self._spec, self._model.model_id, group)
            if not state.evaluable:
                self._tell("not evaluable: too few valid answers in the first check, twice")
                return
            todo = state.checking or state.pending
            turn = 1 if todo else 2
            todo = todo or state.again
            if not todo:
                self._tell(f"{len(state.answers)} events have an answer: nothing is left to ask")
                return
            for done, event in enumerate(todo, start=1):
                await self._ask(event, state.setting, turn=turn)
                if done % TOLD_EVERY == 0:
                    self._tell(f"{done} of {len(todo)} asked, the filing of {event.filed}")

    async def _ask(self, event: ReadingEvent, setting: Setting, *, turn: int) -> None:
        """One event, its answer stored as produced; a refusal is stored nowhere."""
        await self._paced()
        text = await self._worker.run(reading_repo.text_of, event.event_id)
        question = self._spec.question
        messages = event_messages(event, text or "", words=question.event_words)
        sent = sum(len(m["content"]) for m in messages)
        silent: str | None = None
        try:
            reply = await TRANSPORTS[self._provider.protocol](
                self._client,
                base_url=str(self._provider.base_url),
                key=self._key,
                model_id=self._model.model_id,
                messages=messages,
                schema=self._schema,
                temperature=float(question.temperature) if setting == FIRST else None,
                max_tokens=question.output_tokens,
                policy=self._policy,
                worst_input_tokens=int(sent / self._settings.llm.budget.chars_per_token_estimate),
                api_version=self._provider.api_version,
                effort=self._model.effort,
            )
        except NoAnswerError as exc:  # it was asked, and the answer has nothing in it
            reply, silent = Reply("", 0, 0), str(exc)
        except Exception as exc:  # the call failed: nothing of it is stored
            await self._refused(f"{event.accession}: {type(exc).__name__}: {exc}", exc)
            return
        self._in_a_row = 0
        probability = error = None
        try:
            probability = parse_answer(reply.content)
        except (ValidationError, ValueError) as exc:
            error = silent or problems(exc)
            self._report.invalid += 1
        call = ReadingCall(
            event_id=event.event_id,
            provider=self._model.provider,
            model_id=self._model.model_id,
            setting=setting,
            turn=turn,
            status=ExtractionStatus.OK if error is None else ExtractionStatus.INVALID,
            probability=probability,
            output=reply.content,
            error=error,
            prompt_sha256=hashlib.sha256(json.dumps(messages).encode()).hexdigest(),
            input_tokens=reply.input_tokens,
            output_tokens=reply.output_tokens,
            cost_usd=0.0,  # a model with a price is refused
            produced_at=self._now(),
        )
        await self._worker.run(reading_repo.record_call, call)
        self._report.asked += 1


def _question(held: MemoryQuestion) -> Question:
    return Question(held.quarter, held.seq, held.sheet_date, held.ticker, held.company, held.rose)
