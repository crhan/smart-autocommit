"""Process I/O primitives: exit codes, logging, errors, and the per-repo lock.

Two house rules borrowed from the sibling CLIs (proxyctl):
  * machine-readable stdout is sacred — all logs/diagnostics go to **stderr**, so
    ``--json`` stays a single parseable stream on stdout;
  * errors carry a *semantic* exit code, not a bare ``1``.
"""

from __future__ import annotations

import fcntl
import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

# ── Semantic exit codes (aligned with proxyctl's _io) ────────────────────────
EXIT_OK = 0
EXIT_FAILURE = 1  # one or more repos failed a gate / commit / push
EXIT_USAGE = 2  # bad flags, missing config, unknown --repo
EXIT_LOCKED = 8  # could not acquire a repo lock (machine-actionable)


class SacError(Exception):
    """A fatal, user-facing error that maps to a semantic exit code."""

    def __init__(self, message: str, *, code: int = EXIT_USAGE, hint: str | None = None):
        super().__init__(message)
        self.code = code
        self.hint = hint


# ── Logging — everything to stderr, optionally muted ─────────────────────────
_QUIET = False


def set_quiet(value: bool) -> None:
    global _QUIET
    _QUIET = value


def log(message: str, level: str = "info") -> None:
    """Timestamped line on stderr. ``warn``/``error`` are never muted by --quiet."""
    if _QUIET and level == "info":
        return
    ts = datetime.now().strftime("%H:%M:%S")
    sys.stderr.write(f"{ts} [{level}] {message}\n")
    sys.stderr.flush()


def fail(message: str, *, code: int = EXIT_USAGE, hint: str | None = None) -> None:
    """Print an error to stderr and exit with a semantic code (never returns)."""
    log(message, "error")
    if hint:
        log(f"hint: {hint}", "error")
    raise SystemExit(code)


def emit_json(payload: object) -> None:
    """The one place we write structured data to **stdout** (for CI/scripts)."""
    json.dump(payload, sys.stdout, ensure_ascii=False, indent=2, default=str)
    sys.stdout.write("\n")
    sys.stdout.flush()


# ── Per-repo concurrency lock (flock, non-blocking) ──────────────────────────
class LockBusy(Exception):
    """Another invocation already holds this repo's lock."""


@contextmanager
def repo_lock(lock_path: Path) -> Iterator[None]:
    """Hold an exclusive, non-blocking flock for the duration of the block.

    Raises :class:`LockBusy` if another process holds it — the caller treats a
    busy lock as "skip this repo", not as a failure (a concurrent timer run is
    already handling it).
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lock_path, "w")
    try:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise LockBusy(str(lock_path)) from exc
        yield
    finally:
        # Closing the fd releases the flock; we don't unlink so the path is stable.
        fh.close()
