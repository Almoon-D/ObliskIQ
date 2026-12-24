"""The most H17's paid run can cost, before and after 2027-01-01 (nothing is asked).

Every batch once at its full output allowance, on the registered sheets, and the memory probe. A
batch asked a second time is paid from what the cap leaves, so it adds nothing to the worst case.
Prices are Google's, read on 2026-12-23, in US dollars per million tokens, thinking counted as
output. Tokens of input are the characters at the budget's cautious rate. ``likely`` puts every
answer at ``LIKELY_OUTPUT`` tokens: a guess, since no call has been made.

Usage: python -I research/explore/analyst_ranking_power/adds_cost.py <repo>
"""

import math
import sys
from pathlib import Path

from obliskiq.config.loader import load_config

SHEETS = 86 + 43
BATCH = 40
PROBE_QUESTIONS = 15 * 40
HEAD_CHARS = 2100
ROW_CHARS = 230
PROBE_CHARS = 500
#: Input and output price until 2026-12-31 and from 2027-01-01; the output caps of a batch and of a
#: probe question, first setting and fallback.
MODELS = {
    "gemini-3.5-flash-lite": ((0.30, 2.50), (0.30, 2.50), 4096, 8192, 512),
    "gemini-3.8-flash": ((0.75, 3.75), (1.50, 7.50), 8192, 16384, 2048),
}
#: Names a sheet in the first setting and in the fallback.
NAMES = (120, 80)
LIKELY_OUTPUT = {"gemini-3.5-flash-lite": (800, 40), "gemini-3.8-flash": (3500, 600)}


def main() -> None:
    settings = load_config(Path(sys.argv[1]) / "config").settings
    rate = settings.llm.budget.chars_per_token_estimate

    def usd(chars: int, output: int, price: tuple[float, float]) -> float:
        return ((int(chars / rate) + 1) * price[0] + output * price[1]) / 1e6

    batch_chars = HEAD_CHARS + BATCH * ROW_CHARS
    for setting, names in enumerate(NAMES):
        batches = SHEETS * math.ceil(names / BATCH)
        for year in (0, 1):
            most = {}
            likely = 0.0
            for model, spec in MODELS.items():
                price, cap, probe_cap = spec[year], spec[2 + setting], spec[4]
                answer, probed = LIKELY_OUTPUT[model]
                most[model] = batches * usd(batch_chars, cap, price) + PROBE_QUESTIONS * usd(
                    PROBE_CHARS, probe_cap, price
                )
                likely += batches * usd(batch_chars, answer, price) + PROBE_QUESTIONS * usd(
                    PROBE_CHARS, probed, price
                )
            parts = ", ".join(f"{model} {found:.1f}" for model, found in most.items())
            print(
                f"{names} names a sheet, {'until 2026-12-31' if year == 0 else 'from 2027-01-01'}: "
                f"at most {sum(most.values()):.1f} USD ({parts}); likely about {likely:.0f}"
            )


if __name__ == "__main__":
    main()
