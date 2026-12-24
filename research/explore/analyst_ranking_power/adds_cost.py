"""The most an exam of what a model adds can cost at the paid price, before and after 2027-01-01
(nothing is asked): H17 (``analyst-adds.md``) and H18 (``analyst-adds-sheet.md``), the same exam in
fewer calls.

Every batch once at its full output allowance, on the registered sheets, and the memory probe. A
batch asked a second time is paid from what the cap leaves, so it adds nothing to the worst case; a
probe call that may be asked twice is counted twice, the second carrying the first answer back.
Prices are Google's, read on 2026-12-23, in US dollars per million tokens, thinking counted as
output. Tokens of input are the characters at the budget's cautious rate.

Usage: python -I research/explore/analyst_ranking_power/adds_cost.py <repo>
"""

import math
import sys
from pathlib import Path
from typing import NamedTuple

from obliskiq.config.loader import load_config

SHEETS = 86 + 43
PROBE_QUESTIONS = 15 * 40
HEAD_CHARS = 2100
ROW_CHARS = 230
#: Input and output price until 2026-12-31 and from 2027-01-01.
PRICES = {
    "gemini-3.5-flash-lite": ((0.30, 2.50), (0.30, 2.50)),
    "gemini-3.8-flash": ((0.75, 3.75), (1.50, 7.50)),
}


class Exam(NamedTuple):
    #: Names a sheet and names a batch, in the first setting and in the fallback.
    names: tuple[tuple[int, int], tuple[int, int]]
    #: Per model: a batch's output allowance in each setting, and a probe call's.
    tokens: dict[str, tuple[int, int, int]]
    questions_a_call: int
    probe_chars: int
    probe_attempts: int


EXAMS = {
    "H17": Exam(
        ((120, 40), (80, 40)),
        {"gemini-3.5-flash-lite": (4096, 8192, 512), "gemini-3.8-flash": (8192, 16384, 2048)},
        questions_a_call=1,
        probe_chars=500,
        probe_attempts=1,
    ),
    "H18": Exam(
        ((120, 120), (80, 80)),
        {"gemini-3.5-flash-lite": (16384, 16384, 8192), "gemini-3.8-flash": (32768, 32768, 8192)},
        questions_a_call=20,
        probe_chars=2700,
        probe_attempts=2,
    ),
}


def main() -> None:
    settings = load_config(Path(sys.argv[1]) / "config").settings
    rate = settings.llm.budget.chars_per_token_estimate

    def usd(sent: int, output: int, price: tuple[float, float]) -> float:
        return (sent * price[0] + output * price[1]) / 1e6

    for name, exam in EXAMS.items():
        probe_calls = PROBE_QUESTIONS // exam.questions_a_call
        for setting, (names, batch) in enumerate(exam.names):
            batches = SHEETS * math.ceil(names / batch)
            sent = int((HEAD_CHARS + batch * ROW_CHARS) / rate) + 1
            for year in (0, 1):
                most = {}
                for model, spec in exam.tokens.items():
                    price, probe_cap = PRICES[model][year], spec[2]
                    asked = int(exam.probe_chars / rate) + 1
                    asked += probe_cap if exam.probe_attempts > 1 else 0
                    most[model] = batches * usd(sent, spec[setting], price)
                    most[model] += probe_calls * exam.probe_attempts * usd(asked, probe_cap, price)
                parts = ", ".join(f"{model} {found:.1f}" for model, found in most.items())
                print(
                    f"{name}, {names} names a sheet, "
                    f"{'until 2026-12-31' if year == 0 else 'from 2027-01-01'}: "
                    f"{batches + probe_calls} calls a model, at most "
                    f"{sum(most.values()):.1f} USD ({parts})"
                )


if __name__ == "__main__":
    main()
