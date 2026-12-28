"""An instrument without a conid on Euronext Amsterdam, for the tests of what the collectors and
``universe pin`` do with one: the shipped universe pins every instrument it declares.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

import re
from pathlib import Path

from obliskiq.config import ObliskConfig

#: The unpinned instrument, its listing exchange, and the conid a fake search resolves it to.
UNPINNED = "NEWCO"
EXCHANGE = "AEB"
CONID = 555001
CONTRACT = {CONID: (UNPINNED, EXCHANGE, "EUR")}

#: The shipped row it is a copy of.
_MODEL = "TPSA"


def with_unpinned(settings: ObliskConfig) -> ObliskConfig:
    """``settings`` with the unpinned instrument declared."""
    universe = settings.universe
    model = universe.instrument(_MODEL)
    assert model is not None
    row = model.model_copy(update={"symbol": UNPINNED, "conid": None, "description": None})
    instruments = [*universe.instruments, row]
    return settings.model_copy(
        update={"universe": universe.model_copy(update={"instruments": instruments})}
    )


def add_unpinned(config_dir: Path) -> None:
    """The unpinned instrument declared in a copy of the shipped ``universe.yaml``."""
    path = config_dir / "universe.yaml"
    text = path.read_text(encoding="utf-8")
    found = re.search(rf"^  - symbol: {_MODEL}\n(?:    .*\n)+", text, re.MULTILINE)
    assert found is not None
    row = found[0].replace(f"symbol: {_MODEL}", f"symbol: {UNPINNED}")
    for key in ("conid", "description"):
        row = re.sub(rf"^    {key}: .*$", f"    {key}: null", row, count=1, flags=re.MULTILINE)
    path.write_text(text[: found.start()] + row + "\n" + text[found.start() :], encoding="utf-8")
