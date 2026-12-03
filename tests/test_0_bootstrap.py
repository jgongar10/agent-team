"""Import bootstrap for ``python3 -m unittest discover -s tests``.

The project uses a ``src/`` layout. ``unittest`` discovery puts the ``tests``
directory on ``sys.path`` but not the repository's ``src`` directory, so test
modules cannot import ``agent_team`` from a fresh checkout. Adding ``src`` here
keeps the documented discovery command self-contained without requiring an
editable install or an exported ``PYTHONPATH``.
"""

from __future__ import annotations

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
