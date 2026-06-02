"""smart-autocommit — a smart git auto-commit engine.

Deterministic gates decide *what may enter history* (zero LLM); the LLM only
writes the commit message and researches unfamiliar paths, and it **never blocks
a commit** — any LLM/network/timeout failure silently degrades to the pure
deterministic path.

The public command is ``sac``. See :mod:`smart_autocommit.cli`.
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _pkg_version

try:
    __version__ = _pkg_version("smart-autocommit")
except PackageNotFoundError:  # running from a source checkout without an install
    __version__ = "0.0.0+dev"

__all__ = ["__version__"]
