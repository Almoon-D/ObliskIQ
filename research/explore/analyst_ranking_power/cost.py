"""The worst case of H16's paid run, by names a sheet and output cap (nothing is asked).

Every batch of 40 at its full output allowance and asked twice (the second time with the first
answer in it), on 172 sheets, and the memory probe H15 fixes; tokens at the budget's cautious
rate. Prices are ``config/llm.yaml``'s, and Gemini Flash's from 2027-01-01 (twice as much, Google's
pricing page read on 2026-12-23). A row is the longest a name's line gets.

Usage: python -I research/explore/analyst_ranking_power/cost.py <repo>
"""

import math
import sys
from pathlib import Path

from obliskiq.config.loader import load_config
from obliskiq.scoreboard.rules import load_locked_replay

BATCH = 40
ATTEMPTS = 2
ROW_CHARS = 210
HEAD_CHARS = 1700
PROBE_CHARS = 700
FLASH_LITE_CAP = 2048
CAPS = (2048, 3072, 4096)
SIZES = (80, 120, 160, 200)
MODELS = ("gemini_flash_lite", "gemini_flash")
#: Gemini Flash's prices double on this factor from 2027-01-01.
RISE = {"gemini_flash_lite": 1.0, "gemini_flash": 2.0}
#: The calendar quarters H15's two windows touch.
QUARTERS = 15


def main() -> None:
    repo = Path(sys.argv[1])
    llm = load_config(repo / "config").settings.llm
    spec = load_locked_replay(repo / "research/preregistrations/analyst-replay.md").spec
    sheets = spec.dates.after.sheets + spec.dates.before.sheets
    questions = QUARTERS * spec.probe.questions_per_quarter

    def call(name: str, chars: int, cap: int, rise: float) -> float:
        model = llm.models[name]
        tokens = int(chars / llm.budget.chars_per_token_estimate) + 1 + cap
        paid = tokens * model.input_usd_per_million + cap * model.output_usd_per_million
        return ATTEMPTS * rise * paid / 1e6

    for size in SIZES:
        batches = math.ceil(size / BATCH) * sheets
        for cap in CAPS:
            for year in (2026, 2027):
                total = {}
                for name in MODELS:
                    rise = RISE[name] if year == 2027 else 1.0
                    own = FLASH_LITE_CAP if name == "gemini_flash_lite" else cap
                    total[name] = batches * call(
                        name, HEAD_CHARS + BATCH * ROW_CHARS, own, rise
                    ) + questions * call(
                        name, PROBE_CHARS, llm.replay.probe_max_output_tokens, rise
                    )
                parts = ", ".join(f"{name} {usd:.1f}" for name, usd in total.items())
                print(f"{size} names, cap {cap}, {year}: {sum(total.values()):.1f} USD ({parts})")


if __name__ == "__main__":
    main()
