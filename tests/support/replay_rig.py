"""A configuration the analyst's replay (H15) accepts.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import re
from pathlib import Path


def configure_as_registered(config_dir: Path) -> None:
    """Gemini 3.8 Flash with the cutoff H15 registered: with the later one Google's card states, the
    shipped one, the replay is refused (DECISIONS D221)."""
    path = config_dir / "llm.yaml"
    text, changed = re.subn(
        r"(model_id: gemini-3\.8-flash\n(?: +\S.*\n)*? +training_cutoff: )2026-03"
        r"(\n +cutoff_source: )stated",
        r"\g<1>2025-01\g<2>inherited",
        path.read_text(encoding="utf-8"),
    )
    assert changed == 1
    path.write_text(text, encoding="utf-8")
