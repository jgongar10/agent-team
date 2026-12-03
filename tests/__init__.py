"""Test package bootstrap.

The project uses a ``src/`` layout. ``pyproject.toml`` already tells pytest to add
``src`` to ``sys.path``; mirror that here so the documented
``python3 -m unittest tests.test_adapters -v`` command also works from a fresh
checkout without installing the package first.
"""

from __future__ import annotations

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
