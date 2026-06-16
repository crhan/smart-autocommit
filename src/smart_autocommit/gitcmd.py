"""Thin wrapper around the ``git`` CLI.

Two robustness rules baked in here so no call site can forget them:
  * **NUL-delimited reads.** ``status``/``diff`` use ``-z`` so paths with spaces,
    tabs, quotes, or backslashes are returned raw — git C-quotes them in the
    human format, which ``core.quotepath=false`` does *not* prevent (that flag
    only disables octal-escaping of non-ASCII bytes).
  * **Timeouts become GitError**, not a raw ``TimeoutExpired`` — callers already
    handle ``GitError``/non-zero, and a hung git must never crash a repo run.
"""

from __future__ import annotations

import subprocess
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

GIT_TIMEOUT_RC = 124  # what git_rc returns on a timeout (matches coreutils `timeout`)


class GitError(RuntimeError):
    pass


def git(repo: str | Path, *args: str, check: bool = True, timeout: int = 120) -> str:
    """Run ``git -C <repo> -c core.quotepath=false <args>`` and return stdout."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "-c", "core.quotepath=false", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise GitError(f"git {' '.join(args)} timed out after {timeout}s") from exc
    if check and proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed (rc={proc.returncode}): {proc.stderr.strip()}")
    return proc.stdout.rstrip("\n")


def git_rc(repo: str | Path, *args: str, timeout: int = 120) -> int:
    """Return only the exit code (for predicate-style git commands). Timeout → 124."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "-c", "core.quotepath=false", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return GIT_TIMEOUT_RC
    return proc.returncode


def is_git_repo(path: str | Path) -> bool:
    return git_rc(path, "rev-parse", "--is-inside-work-tree") == 0


def repo_root(path: str | Path) -> str:
    return git(path, "rev-parse", "--show-toplevel")


def tracked_top_segments(repo: str | Path) -> set[str]:
    """Top-level segment of every tracked file — the known-paths seed."""
    out = git(repo, "ls-files", "-z", check=False)
    return {top_segment(p) for p in out.split("\0") if p}


def untracked_entries(repo: str | Path) -> list[str]:
    """Untracked paths from ``status --porcelain -z`` (``.gitignore`` already filtered).

    ``-z`` is NUL-delimited and never C-quotes, so paths with spaces/quotes survive.
    Untracked directories still collapse to a single ``dir/`` entry — the unit the
    size/file-count gate wants.
    """
    out = git(repo, "status", "--porcelain", "-z", check=False)
    return [rec[3:] for rec in out.split("\0") if rec.startswith("?? ")]


@dataclass(frozen=True, slots=True)
class StagedChange:
    status: str  # A, M, D, R…
    path: str


def staged_changes(repo: str | Path) -> list[StagedChange]:
    """Parse ``diff --cached --name-status -z`` into typed rows (rename-safe)."""
    out = git(repo, "diff", "--cached", "--name-status", "-z", check=False)
    fields = out.split("\0")
    rows: list[StagedChange] = []
    i = 0
    while i < len(fields):
        status = fields[i].strip()
        if not status:
            i += 1
            continue
        # Rename/copy (R100/C75) emit status, old, new as three NUL records; the
        # tracked path that matters is the new one.
        if status[0] in ("R", "C"):
            path = fields[i + 2] if i + 2 < len(fields) else fields[i + 1]
            i += 3
        else:
            path = fields[i + 1] if i + 1 < len(fields) else ""
            i += 2
        if path:
            rows.append(StagedChange(status=status[:1], path=path))
    return rows


def staged_stat(repo: str | Path, paths: Iterable[str] | None = None) -> str:
    """``diff --cached --stat`` (optionally scoped to ``paths``) — names + counts only.

    This is the *only* representation of changes that may ever reach the LLM.
    """
    args = ["diff", "--cached", "--stat"]
    if paths is not None:
        args += ["--", *paths]
    return git(repo, *args, check=False)


def has_staged_changes(repo: str | Path) -> bool:
    # `diff --cached --quiet` exits non-zero when there *are* staged changes.
    return git_rc(repo, "diff", "--cached", "--quiet") != 0


def has_unpushed_commits(repo: str | Path, remote: str, branch: str) -> bool:
    """Return True when HEAD is ahead of the configured remote-tracking branch.

    This is intentionally local-only. A stale ref may cause a harmless no-op push;
    a network fetch here would make the "no changes" path depend on the remote.
    """
    remote_ref = f"refs/remotes/{remote}/{branch}"
    if git_rc(repo, "show-ref", "--verify", "--quiet", remote_ref) != 0:
        return False
    out = git(repo, "rev-list", "--count", f"{remote_ref}..HEAD", check=False)
    try:
        return int(out.strip() or "0") > 0
    except ValueError:
        return False


def top_segment(rel_path: str) -> str:
    """First path segment: ``a/b/c`` -> ``a``; ``file.json`` -> ``file.json``."""
    return rel_path.strip().rstrip("/").split("/", 1)[0]


# ── remote host (for the push allowlist) ─────────────────────────────────────
def remote_host(repo: str | Path, remote: str) -> str | None:
    """Host of a remote's URL, or None if it can't be determined."""
    url = git(repo, "remote", "get-url", remote, check=False)
    return parse_host(url)


def parse_host(url: str) -> str | None:
    """Extract the host from any git remote URL form.

    Handles ``ssh://git@host:port/path``, scp-like ``git@host:path``,
    ``https://host/path``, ``git://host/path``, and bare local paths (→ None).
    """
    url = url.strip()
    if not url:
        return None
    if "://" in url:  # scheme://[user@]host[:port]/path
        rest = url.split("://", 1)[1]
        authority = rest.split("/", 1)[0]
        if "@" in authority:
            authority = authority.split("@", 1)[1]
        return authority.split(":", 1)[0] or None
    if "@" in url and ":" in url:  # scp-like git@host:path
        authority = url.split("@", 1)[1]
        return authority.split(":", 1)[0] or None
    return None  # local path / unrecognised


# ── push outcome classification ──────────────────────────────────────────────
PUSH_OK = "ok"
PUSH_DIVERGED = "diverged"  # remote moved ahead — human merge/pull, NEVER --force
PUSH_REJECTED = "rejected"  # server hook / branch-protection / permission — pull won't help
PUSH_UNREACHABLE = "unreachable"  # network/remote down — retry next run
PUSH_BLOCKED = "blocked"  # remote host not in the configured push allowlist


def classify_push(returncode: int, stderr: str) -> str:
    if returncode == 0:
        return PUSH_OK
    s = stderr.lower()  # git phrasing varies in case across versions
    # Check true non-fast-forward FIRST (it also prints "[rejected] ... (fetch first)").
    if "non-fast-forward" in s or "fetch first" in s:
        return PUSH_DIVERGED
    if any(m in s for m in ("[remote rejected]", "! [rejected]", "protected branch", "hook declined")):
        return PUSH_REJECTED
    return PUSH_UNREACHABLE


def push(repo: str | Path, remote: str, branch: str, timeout: int = 180) -> tuple[str, str]:
    """Push and classify the outcome. Returns ``(outcome, stderr)``. Never ``--force``s."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "push", remote, branch],
            capture_output=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        # A stalled remote is a transient network condition: keep the local commit, retry.
        return PUSH_UNREACHABLE, f"push timed out after {timeout}s"
    stderr = proc.stderr.decode("utf-8", "replace").strip()
    return classify_push(proc.returncode, stderr), stderr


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
    "has_unpushed_commits",
    "top_segment",
    "remote_host",
    "parse_host",
    "classify_push",
    "push",
    "PUSH_OK",
    "PUSH_DIVERGED",
    "PUSH_REJECTED",
    "PUSH_UNREACHABLE",
    "PUSH_BLOCKED",
]
