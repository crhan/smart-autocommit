"""Engine state that lives **outside** every managed repo.

Why outside the repo: a known-paths file committed *inside* the managed repo
would itself become a new top-level path that trips its own unknown-path gate on
the first run, and would pollute the repo's history. Centralising state under one
``STATE_DIR`` also makes auditing trivial.

Two locations, both overridable by ``$SMART_AUTOCOMMIT_STATE`` (which collapses
them into one dir — used by tests and anyone wanting the old single-location
layout):

- **config** under ``$XDG_CONFIG_HOME`` (default ``~/.config/smart-autocommit``) —
  just ``config.json``, editable and safe to commit.
- **state** under ``$XDG_STATE_HOME`` (default ``~/.local/state/smart-autocommit``)
  — runtime files that must stay out of any managed repo::

      STATE_DIR/
      ├── known/<repo>.txt               # known top-level paths (unknown-path gate baseline)
      ├── research/<repo>-<YYYYMMDD>.md  # unknown-path research log + track/ignore suggestions
      ├── denylist/<repo>.txt            # auto-applied ignore verdicts
      ├── audit/<repo>.jsonl             # rollback breadcrumbs for auto-applied changes
      └── locks/<repo>.lock              # per-repo flock
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path


def local_now() -> datetime:
    """Timezone-aware 'now' in the local zone (e.g. ``…+08:00``).

    Timestamps that get persisted into machine-read state — the cooldown ``last``
    and the audit ``ts`` — must carry an offset. A naive ``datetime.now()``
    serialises to ``2026-06-03T22:01:45`` with no zone, which is ambiguous across
    DST/hosts *and* makes the cooldown subtraction throw ``TypeError`` the moment a
    naive value meets an aware one. ``.astimezone()`` stamps the local offset.
    """
    return datetime.now().astimezone()


def _xdg_dir(xdg_var: str, default_base: Path) -> Path:
    """Resolve ``<base>/smart-autocommit`` honouring ``$SMART_AUTOCOMMIT_STATE``.

    Resolution order, evaluated at call time so the env override is honoured
    per-process:

    1. ``$SMART_AUTOCOMMIT_STATE`` — collapses config+state into one dir (tests
       point it at a tmpdir; also the old single-location layout).
    2. ``$xdg_var`` (e.g. ``XDG_STATE_HOME``) — *only if absolute*. The XDG Base
       Dir spec mandates ignoring a relative value; honouring one would resolve
       state relative to CWD (the managed repo) and re-introduce exactly the
       pollution this module exists to avoid.
    3. ``default_base`` (``~/.local/state`` or ``~/.config``).
    """
    override = os.environ.get("SMART_AUTOCOMMIT_STATE")
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get(xdg_var)
    xdg_path = Path(xdg).expanduser() if xdg else None
    base = xdg_path if xdg_path and xdg_path.is_absolute() else default_base
    return base / "smart-autocommit"


def state_dir() -> Path:
    """Runtime state (known-paths, locks, research, denylist, audit).

    Lives under ``$XDG_STATE_HOME`` (default ``~/.local/state``) — deliberately
    **not** under the config dir. Otherwise managing ``~/.config`` (or any dotfiles
    repo that happens to contain the sac config) would pick up the engine's own
    churning state on every run — the very pollution this module promises to avoid.
    """
    return _xdg_dir("XDG_STATE_HOME", Path.home() / ".local" / "state")


def config_dir() -> Path:
    """Where ``config.json`` lives — ``$XDG_CONFIG_HOME`` (default ``~/.config``).

    Separate from :func:`state_dir` so config is editable/committable while runtime
    state stays out of any managed repo.
    """
    return _xdg_dir("XDG_CONFIG_HOME", Path.home() / ".config")


def default_config_path() -> Path:
    return config_dir() / "config.json"


def known_paths_file(name: str) -> Path:
    return state_dir() / "known" / f"{name}.txt"


def research_log_file(name: str, when: datetime | None = None) -> Path:
    day = (when or local_now()).strftime("%Y%m%d")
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


# ── research cooldown (skip re-researching a known unknown path) ──────────────
def research_seen_file(name: str) -> Path:
    return state_dir() / "research" / f"{name}.seen.json"


def load_research_seen(name: str) -> dict[str, dict]:
    """``{unknown_path: {"decision": "track"|"ignore"|None, "last": ISO8601}}``.

    Records which unknown paths were already researched and when, so the engine can
    skip re-researching the same path every run. A missing/corrupt file → empty map
    (research simply runs — the safe direction).
    """
    path = research_seen_file(name)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def record_research(
    name: str, path_seg: str, decision: str | None, when: datetime, reason: str | None = None
) -> None:
    """Remember that ``path_seg`` was researched at ``when`` with ``decision``.

    ``reason`` (e.g. ``"sensitive"``) records *why* an undetermined verdict was
    reached, so a path held back by the sensitive-file gate gets a cooldown entry
    (``decision=None`` + reason) and is not re-researched every single run.
    """
    seen = load_research_seen(name)
    entry = {"decision": decision, "last": when.isoformat(timespec="seconds")}
    if reason:
        entry["reason"] = reason
    seen[path_seg] = entry
    f = research_seen_file(name)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(
        json.dumps(seen, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


# ── auto-applied ignore rules (repo-EXTERNAL; never touches the repo's .gitignore) ──
_DENYLIST_HEADER = "# auto-applied ignore verdicts (research). engine-managed; remove a line to undo."


def auto_denylist_file(name: str) -> Path:
    return state_dir() / "denylist" / f"{name}.txt"


def load_auto_denylist(name: str) -> set[str]:
    """Paths the engine auto-excluded from a research ``ignore`` verdict (empty if none)."""
    path = auto_denylist_file(name)
    if not path.exists():
        return set()
    out: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            out.add(line)
    return out


def save_auto_denylist(name: str, paths: set[str]) -> None:
    path = auto_denylist_file(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "\n".join(sorted(paths))
    path.write_text(f"{_DENYLIST_HEADER}\n{body}\n", encoding="utf-8")


# ── audit trail for every auto-applied rule change (so a human can review / undo) ──
def audit_file(name: str) -> Path:
    return state_dir() / "audit" / f"{name}.jsonl"


def append_audit(name: str, record: dict, when: datetime | None = None) -> Path:
    """Append one JSON line describing an auto-applied change (rollback breadcrumb)."""
    path = audit_file(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = {"ts": (when or local_now()).isoformat(timespec="seconds"), **record}
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")
    return path


__all__ = [
    "local_now",
    "state_dir",
    "config_dir",
    "default_config_path",
    "known_paths_file",
    "research_log_file",
    "lock_file",
    "load_known_paths",
    "save_known_paths",
    "append_research",
    "research_seen_file",
    "load_research_seen",
    "record_research",
    "auto_denylist_file",
    "load_auto_denylist",
    "save_auto_denylist",
    "audit_file",
    "append_audit",
]
