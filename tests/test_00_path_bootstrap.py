"""Bootstrap `src/` so the suite runs from a source checkout without installation."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))


class SourcePathBootstrapTests(unittest.TestCase):
    def test_agent_team_imports_from_this_checkout(self) -> None:
        import agent_team

        self.assertTrue(Path(agent_team.__file__).resolve().is_relative_to(_SRC))
