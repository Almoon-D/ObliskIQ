"""The most an exam of what a model adds can cost at the paid price, before and after 2027-01-01
(nothing is asked): H17 (``analyst-adds.md``), H18 (``analyst-adds-sheet.md``), the same exam in
fewer calls, and H19 (``analyst-adds-recent.md``), on later dates and with Gemini Helium.

Every batch once at its full output allowance, on the registered sheets, and the memory probe. A
batch asked a second time is paid from what the cap leaves, so it adds nothing to the worst case; a
probe call that may be asked twice is counted twice, the second carrying the first answer back.
Prices are Google's, read on 2026-12-23 and 24, in US dollars a million tokens, thinking counted as
output. Tokens of input are the characters at the budget's cautious rate.

Usage: python -I research/explore/analyst_ranking_power/adds_cost.py <repo>
"""

import sys
from pathlib import Path
from typing import NamedTuple

from obliskiq.config.loader import load_config

HEAD_CHARS = 2100
ROW_CHARS = 230
#: Input and output price until 2026-12-31 and from 2027-01-01.
PRICES = {
    "gemini-3.5-flash-lite": ((0.30, 2.50), (0.30, 2.50)),
    "gemini-3.8-flash": ((0.75, 3.75), (1.50, 7.50)),
    "gemini-helium": ((1.50, 7.50), (1.50, 7.50)),
}


class Exam(NamedTuple):
    #: Batches and names in one, in the first setting and in the fallback.
    batches: tuple[tuple[int, int], tuple[int, int]]
    #: Per model: a batch's output allowance in each setting, and a probe call's.
    tokens: dict[str, tuple[int, int, int]]
    questions: int
    questions_a_call: int
    probe_chars: int
    probe_attempts: int


EXAMS = {
    "H17": Exam(
        ((129 * 3, 40), (129 * 2, 40)),
        {"gemini-3.5-flash-lite": (4096, 8192, 512), "gemini-3.8-flash": (8192, 16384, 2048)},
        questions=15 * 40,
        questions_a_call=1,
        probe_chars=500,
        probe_attempts=1,
    ),
    "H18": Exam(
        ((129, 120), (129, 80)),
        {"gemini-3.5-flash-lite": (16384, 16384, 8192), "gemini-3.8-flash": (32768, 32768, 8192)},
        questions=15 * 40,
        questions_a_call=20,
        probe_chars=2700,
        probe_attempts=2,
    ),
    "H19": Exam(
        ((29 + 29 * 4, 120), (29 + 29 * 4, 80)),
        {"gemini-3.5-flash-lite": (16384, 16384, 8192), "gemini-helium": (32768, 32768, 8192)},
        questions=8 * 40,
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
        probe_calls = exam.questions // exam.questions_a_call
        for setting, (batches, names) in enumerate(exam.batches):
            sent = int((HEAD_CHARS + names * ROW_CHARS) / rate) + 1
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
                    f"{name}, {names} names a call, "
                    f"{'until 2026-12-31' if year == 0 else 'from 2027-01-01'}: "
                    f"{batches + probe_calls} calls a model, at most "
                    f"{sum(most.values()):.1f} USD ({parts})"
                )


if __name__ == "__main__":
    main()
