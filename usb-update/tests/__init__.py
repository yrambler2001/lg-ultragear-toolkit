"""Tests on simulated monitors; see ../run_tests.py."""

import sys
from pathlib import Path

_TOOLS = Path(__file__).resolve().parent.parent
for _folder in (_TOOLS, _TOOLS.parent / "pico-flasher"):
    sys.path.insert(0, str(_folder))
