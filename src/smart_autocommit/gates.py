"""The six deterministic gates — they decide *what may enter the repo*.

Zero LLM, ever. The gate dimension is **directory-level** (size + file count of a
new entry), not single-file: real junk (dependency dirs, caches, orphan data) is
thousands of small files, which a per-file threshold never catches.

Gate map (BRIEF §4):
  1. denylist          — ``.gitignore`` is the primary filter (git pre-filters
                         untracked output); an optional engine-side glob denylist
                         adds defense-in-depth for repos with a weak ``.gitignore``.
  2. nested repo skip  — an entry containing ``.git`` would become a gitlink.
  3. unknown top path  — a new top-level segment not in the known set is excluded
                         this round (the core safety gate) and queued for research.
  4. dir size / count  — a new entry over the size or file-count cap is excluded.
  5. sensitive files   — *structural*: only ``--stat``/``--name-status`` ever reach
                         the LLM (enforced in the provider layer, never the diff
                         body). :func:`scan_sensitive` adds an optional filename
                         warning. There is no "block" action here.
  6. bulk-delete       — too many staged deletions aborts the whole commit.
"""

from __future__ import annotations

import fnmatch
import os
from dataclasses import dataclass
from pathlib import Path

from .gitcmd import StagedChange, top_segment

# Gate identifiers (used in decisions, logs, and the --json envelope).
GATE_DENYLIST = "denylist"
GATE_NESTED = "nested"
GATE_UNKNOWN = "unknown"
GATE_OVERSIZED = "oversized"

STAGE = "stage"
SKIP = "skip"

# Filenames that commonly carry secrets — surfaced as a warning, never a block
# (a private config repo legitimately tracks these; blocking would break it).
SENSITIVE_GLOBS = (
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    "*.env",
    ".env",
    "*.secret",
    "*secrets*.json",
    "credentials.json",
)


@dataclass(frozen=True, slots=True)
class GateConfig:
    max_dir_size_mb: float = 5.0
    max_dir_files: int = 200
    max_deletes: int = 20
    # Engine-side glob patterns, empty = .gitignore only. Matched with fnmatch
    # against both the full relative path and the basename, so `*` crosses `/`
    # (e.g. `a/*.log` also matches `a/b/c.log`) and there is no gitignore-style
    # `**`. Basename patterns like `*.log` behave as expected.
    denylist: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class EntryDecision:
    entry: str  # the untracked path as git reported it (may end in '/')
    top: str  # its top-level segment
    action: str  # STAGE | SKIP
    gate: str | None  # which gate fired on SKIP
    reason: str
    size: int = 0  # bytes (computed once, reused by research/logging)
    count: int = 0  # file count


def dir_size_and_count(path: str | Path) -> tuple[int, int]:
    """``(total_bytes, file_count)`` for a file or directory, excluding ``.git``.

    Walks the new entry itself — never the whole top-level dir, so an already-large
    top dir cannot false-positive and block a small legitimate change.
    """
    p = Path(path)
    if p.is_file() or p.is_symlink():
        try:
            return p.stat().st_size, 1
        except OSError:
            return 0, 1
    total = 0
    count = 0
    for root, dirs, files in os.walk(p):
        if ".git" in dirs:
            dirs.remove(".git")
        for name in files:
            count += 1
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total, count


def _matches_denylist(entry: str, patterns: tuple[str, ...]) -> bool:
    rel = entry.rstrip("/")
    base = os.path.basename(rel)
    for pat in patterns:
        if fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(base, pat):
            return True
    return False


def covered_by_known(entry: str, known: set[str]) -> bool:
    """True if ``entry`` is covered by an approved prefix in ``known``.

    Directory-boundary match: ``src`` covers ``src`` and ``src/main.py`` but NOT
    ``srcnew``. Both sides are normalised (trailing ``/`` stripped, whitespace
    trimmed), so a legacy top-level known set (segments, no trailing slash) keeps
    working unchanged — with only top-level segments this is identical to the old
    ``top_segment(entry) in known``. Finer-grained prefixes (e.g. ``docs/zh``, an
    auto-applied research verdict) let a sub-path be approved without trusting its
    whole top.
    """
    e = entry.strip().rstrip("/")
    for prefix in known:
        p = prefix.strip().rstrip("/")
        if p and (e == p or e.startswith(p + "/")):
            return True
    return False


def has_sensitive_files(path: str | Path) -> bool:
    """True if ``path`` (file or dir) contains a file whose basename looks secret-bearing.

    Pre-gate for auto-tracking: a path holding a key/cert/.env is held for human review
    rather than auto-added to known-paths (an auto-tracked secret would land in history
    and be pushed). Walks the entry, skips ``.git``, and returns on the first hit so a
    large tree exits early.
    """
    p = Path(path)
    if p.is_file() or p.is_symlink():
        return any(fnmatch.fnmatch(p.name, pat) for pat in SENSITIVE_GLOBS)
    for root, dirs, files in os.walk(p):
        if ".git" in dirs:
            dirs.remove(".git")
        for name in files:
            if any(fnmatch.fnmatch(name, pat) for pat in SENSITIVE_GLOBS):
                return True
    return False


def classify_entry(
    repo: str | Path,
    entry: str,
    known: set[str],
    cfg: GateConfig,
    auto_denylist: tuple[str, ...] | set[str] = (),
) -> EntryDecision:
    """Run gates 1–4 on a single untracked entry. Pure given the filesystem.

    ``auto_denylist`` is the set of path prefixes the engine auto-excluded from prior
    research ``ignore`` verdicts; it is checked alongside the config denylist in gate 1
    (passed in rather than baked into the frozen ``cfg`` so gates stay side-effect-free).
    """
    seg = top_segment(entry)
    abs_path = os.path.join(str(repo), entry.rstrip("/"))

    # Gate 1 — denylist (config globs + auto-applied ignore verdicts), atop .gitignore.
    if cfg.denylist and _matches_denylist(entry, cfg.denylist):
        return EntryDecision(entry, seg, SKIP, GATE_DENYLIST, "matches denylist pattern")
    if auto_denylist and covered_by_known(entry, set(auto_denylist)):
        return EntryDecision(entry, seg, SKIP, GATE_DENYLIST, "auto-applied ignore (research)")

    # Gate 2 — nested repo: a path containing .git would become a gitlink, and an
    # empty nested repo makes `git add` fatal.
    if os.path.isdir(abs_path) and os.path.exists(os.path.join(abs_path, ".git")):
        return EntryDecision(entry, seg, SKIP, GATE_NESTED, "nested git repo")

    # Gate 3 — unknown path: default-exclude, queue for research. "Known" means
    # covered by an approved prefix (see covered_by_known). With a legacy top-level
    # known set this is identical to the old `seg in known`; finer prefixes let a
    # sub-path be approved without trusting its whole top.
    if not covered_by_known(entry, known):
        return EntryDecision(entry, seg, SKIP, GATE_UNKNOWN, "unknown path")

    # Gate 4 — directory-level size / file-count cap on the new entry itself.
    size, count = dir_size_and_count(abs_path)
    max_bytes = int(cfg.max_dir_size_mb * 1024 * 1024)
    if size > max_bytes or count > cfg.max_dir_files:
        return EntryDecision(
            entry,
            seg,
            SKIP,
            GATE_OVERSIZED,
            f"{size / 1024 / 1024:.1f} MB / {count} files exceeds "
            f"{cfg.max_dir_size_mb} MB / {cfg.max_dir_files} files",
            size=size,
            count=count,
        )

    return EntryDecision(entry, seg, STAGE, None, "within limits", size=size, count=count)


def gate_bulk_delete(staged: list[StagedChange], max_deletes: int) -> int | None:
    """Gate 6. Returns the delete count if it exceeds the cap (caller aborts), else None."""
    deletes = sum(1 for c in staged if c.status == "D")
    return deletes if deletes > max_deletes else None


def scan_sensitive(staged: list[StagedChange]) -> list[str]:
    """Gate 5 (advisory). NEWLY-ADDED staged paths whose basename looks secret-bearing.

    Only ``A`` (added) is flagged, not ``M``: a config repo legitimately tracks and
    edits ``.env``/secrets every run, and warning on each modification is pure noise.
    A brand-new secret-looking file is the signal worth surfacing.
    """
    hits: list[str] = []
    for change in staged:
        if change.status != "A":
            continue
        base = os.path.basename(change.path)
        if any(fnmatch.fnmatch(base, pat) for pat in SENSITIVE_GLOBS):
            hits.append(change.path)
    return hits


__all__ = [
    "GateConfig",
    "EntryDecision",
    "dir_size_and_count",
    "covered_by_known",
    "has_sensitive_files",
    "classify_entry",
    "gate_bulk_delete",
    "scan_sensitive",
    "GATE_DENYLIST",
    "GATE_NESTED",
    "GATE_UNKNOWN",
    "GATE_OVERSIZED",
    "STAGE",
    "SKIP",
    "SENSITIVE_GLOBS",
]
