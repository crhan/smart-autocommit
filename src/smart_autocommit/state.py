"""Engine state that lives **outside** every managed repo.

Why outside the repo: a known-paths file committed *inside* the managed repo
would itself become a new top-level path that trips its own unknown-path gate on
the first run, and would pollute the repo's history. Centralising state under one
``STATE_DIR`` also makes auditing trivial.

Layout (``STATE_DIR`` defaults to ``~/.config/smart-autocommit``, override with
``$SMART_AUTOCOMMIT_STATE``)::

    STATE_DIR/
    ├── config.json                    # central config (defaults + repos[])
    ├── known/<repo>.txt               # known top-level paths (unknown-path gate baseline)
    ├── research/<repo>-<YYYYMMDD>.md  # unknown-path research log + track/ignore suggestions
    └── locks/<repo>.lock              # per-repo flock
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path


def state_dir() -> Path:
    """Resolved at call time so tests can point ``$SMART_AUTOCOMMIT_STATE`` at tmp."""
    override = os.environ.get("SMART_AUTOCOMMIT_STATE")
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "smart-autocommit"


def default_config_path() -> Path:
    return state_dir() / "config.json"


def known_paths_file(name: str) -> Path:
    return state_dir() / "known" / f"{name}.txt"


def research_log_file(name: str, when: datetime | None = None) -> Path:
    day = (when or datetime.now()).strftime("%Y%m%d")
    return state_dir() / "research" / f"{name}-{day}.md"


def lock_file(name: str) -> Path:
    return state_dir() / "locks" / f"{name}.lock"


# ── known-paths (the unknown-path gate's baseline) ───────────────────────────
_KNOWN_HEADER = "# auto-initialised: snapshot of tracked top-level paths on first run"


def load_known_paths(name: str) -> set[str] | None:
    """Return the known top-level segments, or ``None`` if not initialised yet."""
    path = known_paths_file(name)
    if not path.exists():
        return None
    out: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            out.add(line)
    return out


def save_known_paths(name: str, tops: set[str], header: str = _KNOWN_HEADER) -> None:
    path = known_paths_file(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "\n".join(sorted(tops))
    path.write_text(f"{header}\n{body}\n", encoding="utf-8")


def append_research(name: str, block: str, when: datetime | None = None) -> Path:
    """Append a markdown research block; one file per repo per day."""
    path = research_log_file(name, when)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(block)
        if not block.endswith("\n"):
            fh.write("\n")
    return path


__all__ = [
    "state_dir",
    "default_config_path",
    "known_paths_file",
    "research_log_file",
    "lock_file",
    "load_known_paths",
    "save_known_paths",
    "append_research",
]
