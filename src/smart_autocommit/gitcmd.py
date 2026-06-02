"""Thin wrapper around the ``git`` CLI.

Every read of a path goes through :func:`git`, which bakes in
``-c core.quotepath=false``. Without it git octal-escapes non-ASCII / Chinese
paths (``"\\344\\275\\240"``), which poisons top-level path parsing — a real bug
the prototype hit. Keeping it in one place means no call site can forget it.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path


class GitError(RuntimeError):
    pass


def git(repo: str | Path, *args: str, check: bool = True, timeout: int = 120) -> str:
    """Run ``git -C <repo> -c core.quotepath=false <args>`` and return stdout.

    With ``check=True`` a non-zero exit raises :class:`GitError`. Callers that
    expect benign non-zero (e.g. ``diff --quiet``) pass ``check=False`` and read
    the returncode via :func:`git_rc`.
    """
    proc = subprocess.run(
        ["git", "-C", str(repo), "-c", "core.quotepath=false", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if check and proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed (rc={proc.returncode}): {proc.stderr.strip()}")
    return proc.stdout.rstrip("\n")


def git_rc(repo: str | Path, *args: str, timeout: int = 120) -> int:
    """Return only the exit code (for predicate-style git commands)."""
    proc = subprocess.run(
        ["git", "-C", str(repo), "-c", "core.quotepath=false", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return proc.returncode


def is_git_repo(path: str | Path) -> bool:
    """True if ``path`` is inside a git work tree."""
    return git_rc(path, "rev-parse", "--is-inside-work-tree") == 0


def repo_root(path: str | Path) -> str:
    """Absolute path of the work-tree root containing ``path``."""
    return git(path, "rev-parse", "--show-toplevel")


def tracked_top_segments(repo: str | Path) -> set[str]:
    """Top-level segment of every tracked file — the known-paths seed."""
    out = git(repo, "ls-files", check=False)
    return {top_segment(line) for line in out.splitlines() if line.strip()}


def untracked_entries(repo: str | Path) -> list[str]:
    """Untracked paths from ``status --porcelain`` (``.gitignore`` already filtered).

    Untracked directories collapse to a single ``dir/`` entry, which is exactly
    what the size/file-count gate wants to measure.
    """
    porcelain = git(repo, "status", "--porcelain", check=False).splitlines()
    return [ln[3:] for ln in porcelain if ln.startswith("?? ")]


@dataclass(frozen=True, slots=True)
class StagedChange:
    status: str  # A, M, D, R…
    path: str


def staged_changes(repo: str | Path) -> list[StagedChange]:
    """Parse ``diff --cached --name-status`` into typed rows."""
    out = git(repo, "diff", "--cached", "--name-status", check=False)
    rows: list[StagedChange] = []
    for line in out.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        status = parts[0].strip()
        # Renames/copies (R100/C75) carry old+new; the new path is the last field.
        path = parts[-1]
        rows.append(StagedChange(status=status[:1], path=path))
    return rows


def staged_stat(repo: str | Path) -> str:
    """``diff --cached --stat`` — filenames + add/del counts only (no diff body).

    This is the *only* representation of changes that may ever reach the LLM.
    """
    return git(repo, "diff", "--cached", "--stat", check=False)


def has_staged_changes(repo: str | Path) -> bool:
    # `diff --cached --quiet` exits non-zero when there *are* staged changes.
    return git_rc(repo, "diff", "--cached", "--quiet") != 0


def top_segment(rel_path: str) -> str:
    """First path segment: ``a/b/c`` -> ``a``; ``file.json`` -> ``file.json``."""
    return rel_path.strip().rstrip("/").split("/", 1)[0]


# ── push outcome classification ──────────────────────────────────────────────
PUSH_OK = "ok"
PUSH_DIVERGED = "diverged"  # remote moved ahead — needs human merge, NEVER --force
PUSH_UNREACHABLE = "unreachable"  # network/remote down — retry next run


def classify_push(returncode: int, stderr: str) -> str:
    if returncode == 0:
        return PUSH_OK
    markers = ("non-fast-forward", "fetch first", "rejected", "[rejected]")
    if any(m in stderr for m in markers):
        return PUSH_DIVERGED
    return PUSH_UNREACHABLE


def push(repo: str | Path, remote: str, branch: str, timeout: int = 180) -> tuple[str, str]:
    """Push and classify the outcome. Returns ``(outcome, stderr)``.

    Never passes ``--force``; a diverged remote keeps the local commit and is
    surfaced for a human.
    """
    proc = subprocess.run(
        ["git", "-C", str(repo), "push", remote, branch],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return classify_push(proc.returncode, proc.stderr), proc.stderr.strip()


__all__ = [
    "GitError",
    "git",
    "git_rc",
    "is_git_repo",
    "repo_root",
    "tracked_top_segments",
    "untracked_entries",
    "StagedChange",
    "staged_changes",
    "staged_stat",
    "has_staged_changes",
    "top_segment",
    "classify_push",
    "push",
    "PUSH_OK",
    "PUSH_DIVERGED",
    "PUSH_UNREACHABLE",
]
