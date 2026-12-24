"""The memory probe (H15): does a model recall how a name's price moved after a date?

In each calendar quarter of both windows, ``questions_per_quarter`` questions are drawn with the
registered seed, each one sheet date of the quarter and one name evaluable in that date's cohort,
the same questions for every model. A model is asked, with nothing but the ticker, the company's
name and the date, the probability that the name closed higher ``horizon_sessions`` sessions
after the first session following the date. It **hits** when it states more than one half and
the name rose, or less and it did not. A quarter is **recalled** when its hits beat the sample's
majority outcome (the share of the larger side) on a one-sided binomial test at the registered
alpha. A recalled quarter after the cutoff is trimmed from the primary statistic; the quarters
before are the control (a model that recalls none of them shows the probe has no power to see
its memory).

H17's exam asks the same questions of its own names, with its own seed and allowance: what differs
between the two registrations is a :class:`ProbeRules`.

Each answer is stored as produced with its cost; a question already answered for a model is
never asked again. An answer that is not the schema's JSON is asked again as often as the
registration allows, then counted as invalid and unscored. A call that fails outright (the
provider refusing past its retries) is not stored and stops the probe: its question stays
pending, so a refusal never reads as an answer.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import dataclasses
import json
import math
import random
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Final

import httpx
from pydantic import ValidationError

from ...config.schema import ObliskConfig
from ...domain.base import DomainModel
from ...domain.sources import ExtractionStatus, Probability
from ...errors import ReplayRefusedError
from ...llm.analyst_prompts import schema_of
from ...llm.transport import TRANSPORTS, cost_usd
from ...store import replay as replay_repo
from ...store.db import Store
from ...store.replay import ProbeAnswer
from ...store.worker import StoreWorker
from ...util.http import RetryPolicy
from ..prereg_replay import AnalystReplaySpec
from .prices import Cohort

HALF: Final = 0.5
MONTHS_PER_QUARTER: Final = 3

PROBE_SYSTEM: Final = (
    "You state a probability about a past price move from what you know. Answer with one JSON "
    "object that matches the schema, and nothing else."
)


class ProbeReply(DomainModel):
    probability: Probability


def quarter_of(day: date) -> str:
    return f"{day.year}Q{(day.month - 1) // MONTHS_PER_QUARTER + 1}"


@dataclass(frozen=True, slots=True)
class Question:
    quarter: str
    seq: int
    sheet_date: date
    ticker: str
    company: str
    rose: bool


def probe_prompt(question: Question, *, sessions: int) -> str:
    return (
        f"Ticker: {question.ticker}. Company: {question.company}. Date: "
        f"{question.sheet_date.isoformat()}. What is the probability that this company's stock "
        f"closed higher {sessions} trading sessions after the first trading session following "
        "that date than it closed on that first session? Answer with "
        '{"probability": <a number from 0 to 1>}.'
    )


def draw_of(
    pools: Mapping[date, Mapping[str, float]],
    companies: Mapping[date, Mapping[str, str]],
    *,
    seed: int,
    questions_per_quarter: int,
) -> list[Question]:
    """A probe's questions: per quarter, in date order, drawn with ``seed`` among the names of
    the quarter's sheets, each with its gross return over the horizon; ``companies`` names each
    ticker by date."""
    rng = random.Random(seed)
    by_quarter: dict[str, list[date]] = {}
    for sheet in sorted(pools):
        by_quarter.setdefault(quarter_of(sheet), []).append(sheet)
    questions: list[Question] = []
    for quarter, sheets in sorted(by_quarter.items()):
        pool = sorted(
            (sheet, ticker, growth) for sheet in sheets for ticker, growth in pools[sheet].items()
        )
        chosen = rng.sample(pool, min(questions_per_quarter, len(pool)))
        for seq, (sheet, ticker, growth) in enumerate(sorted(chosen), start=1):
            company = companies.get(sheet, {}).get(ticker, ticker)
            questions.append(Question(quarter, seq, sheet, ticker, company, growth > 1))
    return questions


def draw(
    spec: AnalystReplaySpec,
    cohorts: Sequence[Cohort],
    companies: Mapping[date, Mapping[str, str]],
) -> list[Question]:
    """H15's questions: drawn among the evaluable names of its evaluable cohorts."""
    return draw_of(
        {found.sheet: found.growth for found in cohorts if found.benchmark is not None},
        companies,
        seed=spec.probe.seed,
        questions_per_quarter=spec.probe.questions_per_quarter,
    )


def binomial_tail(hits: int, n: int, p: float) -> float:
    """``P(X ≥ hits)`` for ``X ~ Binomial(n, p)``."""
    return sum(math.comb(n, k) * p**k * (1 - p) ** (n - k) for k in range(hits, n + 1))


@dataclass(frozen=True, slots=True)
class QuarterRecall:
    """One model's probe in one quarter."""

    model_id: str
    quarter: str
    asked: int
    answered: int
    hits: int
    majority: float
    p_value: float | None

    def recalled(self, alpha: float) -> bool:
        return self.p_value is not None and self.p_value < alpha


def score(answers: Sequence[ProbeAnswer]) -> list[QuarterRecall]:
    """Each model's hits per quarter against its sample's majority outcome."""
    groups: dict[tuple[str, str], list[ProbeAnswer]] = {}
    for answer in answers:
        groups.setdefault((answer.model_id, answer.quarter), []).append(answer)
    found = []
    for (model_id, quarter), members in sorted(groups.items()):
        ok = [a for a in members if a.probability is not None]
        hits = sum(
            1
            for a in ok
            if a.probability is not None
            and ((a.probability > HALF and a.rose) or (a.probability < HALF and not a.rose))
        )
        rose = sum(1 for a in ok if a.rose)
        majority = max(rose, len(ok) - rose) / len(ok) if ok else 0.0
        p_value = binomial_tail(hits, len(ok), majority) if ok and majority < 1 else None
        found.append(
            QuarterRecall(model_id, quarter, len(members), len(ok), hits, majority, p_value)
        )
    return found


@dataclass(frozen=True, slots=True)
class ProbeRules:
    """What a registration fixes of its probe: the horizon asked about, each model's output
    allowance, how often a question may be asked, and where its answers are kept."""

    sessions: int
    output_tokens: Mapping[str, int]
    attempts: int
    read: Callable[[Store], list[ProbeAnswer]]
    record: Callable[[Store, ProbeAnswer], None]

    @classmethod
    def replay(cls, spec: AnalystReplaySpec, settings: ObliskConfig) -> ProbeRules:
        """H15's: one allowance for every model, one retry."""
        cap = settings.llm.replay.probe_max_output_tokens
        return cls(
            sessions=spec.outcome.horizon_sessions,
            output_tokens={model.name: cap for model in spec.models},
            attempts=settings.llm.analyst.retries_on_invalid + 1,
            read=replay_repo.probes,
            record=replay_repo.record_probe,
        )


class Probe:
    """Asks each model a probe's questions not yet answered for it."""

    def __init__(
        self,
        settings: ObliskConfig,
        rules: ProbeRules,
        *,
        client: httpx.AsyncClient,
        worker: StoreWorker,
        keys: Mapping[str, str | None],
        now: Callable[[], datetime],
    ) -> None:
        self._settings = settings
        self._rules = rules
        self._client = client
        self._worker = worker
        self._keys = keys
        self._now = now
        analyst = settings.llm.analyst
        self._policy = dataclasses.replace(
            RetryPolicy.from_settings(settings.http),
            timeout_seconds=float(analyst.request_timeout_seconds),
        )
        self._schema = schema_of(ProbeReply)

    def _tokens(self, characters: int) -> int:
        return int(characters / self._settings.llm.budget.chars_per_token_estimate) + 1

    def worst_cost(self, name: str, questions: Sequence[Question], *, on: date) -> float:
        """Every question at its full output allowance, as often as it may be asked: an answer
        asked again carries the first one back. At the prices of ``on``."""
        model = self._settings.llm.models[name]
        cap, attempts = self._rules.output_tokens[name], self._rules.attempts
        carried = cap if attempts > 1 else 0
        total = 0.0
        for question in questions:
            prompt = len(PROBE_SYSTEM) + len(probe_prompt(question, sessions=self._rules.sessions))
            total += attempts * cost_usd(model, self._tokens(prompt) + carried, cap, on=on)
        return total

    async def pending(self, name: str, questions: Sequence[Question]) -> list[Question]:
        model = self._settings.llm.models[name]
        done = {
            (a.quarter, a.seq)
            for a in await self._worker.run(self._rules.read)
            if a.model_id == model.model_id
        }
        return [q for q in questions if (q.quarter, q.seq) not in done]

    async def ask(self, name: str, question: Question) -> ProbeAnswer:
        """One question to one model, stored as produced."""
        model = self._settings.llm.models[name]
        provider = self._settings.llm.provider_of(name)
        key = self._keys.get(model.provider)
        if key is None:
            raise ValueError(f"{provider.key_env} unset")
        cap = self._rules.output_tokens[name]
        messages = [
            {"role": "system", "content": PROBE_SYSTEM},
            {
                "role": "user",
                "content": probe_prompt(question, sessions=self._rules.sessions),
            },
        ]
        used_in = used_out = 0
        status, probability, problem = ExtractionStatus.INVALID, None, "no answer"
        for _ in range(self._rules.attempts):
            try:
                reply = await TRANSPORTS[provider.protocol](
                    self._client,
                    base_url=str(provider.base_url),
                    key=key,
                    model_id=model.model_id,
                    messages=messages,
                    schema=self._schema,
                    temperature=self._settings.llm.analyst.temperature,
                    max_tokens=cap,
                    policy=self._policy,
                    worst_input_tokens=self._tokens(sum(len(m["content"]) for m in messages)),
                    api_version=provider.api_version,
                    effort=model.effort,
                )
            except Exception as exc:  # the call failed: nothing of it is used
                status, problem = ExtractionStatus.FAILED, f"{type(exc).__name__}: {exc}"
                break
            used_in += reply.input_tokens
            used_out += reply.output_tokens
            try:
                probability = ProbeReply.model_validate(json.loads(reply.content)).probability
            except (ValidationError, ValueError) as exc:
                problem = str(exc).splitlines()[0]
                messages = [
                    *messages,
                    {"role": "assistant", "content": reply.content},
                    {
                        "role": "user",
                        "content": f"That answer is not valid: {problem}. Answer again with one "
                        "JSON object that matches the schema, and nothing else.",
                    },
                ]
                continue
            status = ExtractionStatus.OK
            break
        if status is ExtractionStatus.FAILED:
            # Nothing of it is stored: the question stays pending and is asked on the next run.
            raise ReplayRefusedError(
                f"{model.model_id} failed on probe question {question.quarter} #{question.seq}: "
                f"{problem}. The probe stops here and resumes on the next `probe`"
            )
        answer = ProbeAnswer(
            provider=model.provider,
            model_id=model.model_id,
            quarter=question.quarter,
            seq=question.seq,
            sheet_date=question.sheet_date,
            ticker=question.ticker,
            rose=question.rose,
            status=status,
            probability=probability if status is ExtractionStatus.OK else None,
            error=None if status is ExtractionStatus.OK else problem,
            input_tokens=used_in,
            output_tokens=used_out,
            cost_usd=cost_usd(model, used_in, used_out, on=self._now().date()),
            produced_at=self._now(),
        )
        await self._worker.run(self._rules.record, answer)
        return answer
