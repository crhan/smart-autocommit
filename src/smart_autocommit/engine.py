"""The per-repo pipeline — orchestrates the six gates, the two LLM points, and the
commit/push, all under a per-repo lock.

Invariants (BRIEF §5):
  * the LLM never blocks a commit — every LLM path degrades to the deterministic one;
  * unknown top-level paths default-EXCLUDE (miss a round rather than commit an
    unseen dir — git history is a one-way door);
  * push never uses ``--force``; a diverged remote keeps the local commit.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import _io, gates, gitcmd, message, research, state
from .config import RepoSettings
from .gates import GATE_DENYLIST, GATE_NESTED, GATE_OVERSIZED, GATE_UNKNOWN, STAGE
from .providers import build_research_provider, build_text_provider


@dataclass
class RepoResult:
    name: str
    ok: bool
    committed: bool = False
    pushed: str | None = None  # PUSH_OK | PUSH_DIVERGED | PUSH_UNREACHABLE | None
    message: str | None = None
    message_source: str | None = None
    dry_run: bool = False
    staged_tops: list[str] = field(default_factory=list)
    skipped: dict[str, list[str]] = field(default_factory=dict)  # gate -> [entry, …]
    sensitive: list[str] = field(default_factory=list)
    research: list[dict] = field(default_factory=list)  # [{path, size, count, decision}]
    aborted: str | None = None
    note: str | None = None

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "ok": self.ok,
            "committed": self.committed,
            "pushed": self.pushed,
            "message": self.message,
            "message_source": self.message_source,
            "dry_run": self.dry_run,
            "staged_tops": sorted(self.staged_tops),
            "skipped": {k: sorted(v) for k, v in self.skipped.items()},
            "sensitive": self.sensitive,
            "research": self.research,
            "aborted": self.aborted,
            "note": self.note,
        }


def process_repo_locked(settings: RepoSettings, *, dry_run: bool) -> RepoResult:
    """Run :func:`process_repo` under the per-repo flock. A busy lock is a skip."""
    try:
        with _io.repo_lock(state.lock_file(settings.name)):
            return process_repo(settings, dry_run=dry_run)
    except _io.LockBusy:
        _io.log(f"[{settings.name}] another instance is running, skipping")
        return RepoResult(settings.name, ok=True, note="locked (concurrent run)")
    except Exception as exc:  # never let one repo crash a multi-repo run
        _io.log(f"[{settings.name}] unexpected error: {exc}", "error")
        return RepoResult(settings.name, ok=False, note=f"error: {exc}")


def process_repo(settings: RepoSettings, *, dry_run: bool) -> RepoResult:
    repo = settings.path
    name = settings.name
    res = RepoResult(name=name, ok=True, dry_run=dry_run)

    if not os.path.isdir(os.path.join(repo, ".git")):
        res.ok = False
        res.note = f"not a git repo: {repo}"
        _io.log(f"[{name}] {res.note}", "error")
        return res

    known = _known_or_seed(repo, name)

    # 1) Stage all changes to already-tracked files (modified + deleted).
    gitcmd.git(repo, "add", "-u")

    # 2) Run gates 1–4 over each untracked entry.
    unknown_tops: dict[str, str] = {}  # seg -> representative entry
    for entry in gitcmd.untracked_entries(repo):
        decision = gates.classify_entry(repo, entry, known, settings.gates)
        if decision.action == STAGE:
            gitcmd.git(repo, "add", "--", decision.entry)
            continue
        res.skipped.setdefault(decision.gate, []).append(decision.entry)
        if decision.gate == GATE_UNKNOWN:
            unknown_tops.setdefault(decision.top, decision.entry)
        elif decision.gate == GATE_NESTED:
            _io.log(f"[{name}] gate 2: skipped nested repo '{decision.entry}'")
        elif decision.gate == GATE_OVERSIZED:
            _io.log(f"[{name}] gate 4: skipped oversized '{decision.entry}' ({decision.reason})", "warn")
        elif decision.gate == GATE_DENYLIST:
            _io.log(f"[{name}] gate 1: denylisted '{decision.entry}'")

    staged = gitcmd.staged_changes(repo)
    # staged_tops reflects every top-level path in the commit (tracked edits via
    # `add -u` plus newly-staged entries), not just the new ones.
    res.staged_tops = sorted({gitcmd.top_segment(c.path) for c in staged})

    # 3) Gate 6 — bulk-delete interception (abort the whole commit).
    over = gates.gate_bulk_delete(staged, settings.gates.max_deletes)
    if over is not None:
        gitcmd.git(repo, "reset", "-q")
        res.ok = False
        res.aborted = "bulk-delete"
        res.note = f"{over} staged deletions exceed cap {settings.gates.max_deletes}"
        _io.log(
            f"[{name}] gate 6: {over} deletions exceed {settings.gates.max_deletes}; "
            "suspected accidental wipe — commit aborted, all changes unstaged",
            "error",
        )
        return res

    # 4) Gate 5 — sensitive filename advisory (warn, never block).
    res.sensitive = gates.scan_sensitive(staged)
    if res.sensitive:
        _io.log(f"[{name}] gate 5: sensitive-looking files staged: {', '.join(res.sensitive)}", "warn")

    # 5) Research unknown paths (post-gating; they are already excluded this round).
    if unknown_tops:
        _research_unknowns(settings, unknown_tops, dry_run, res)

    # 6) Anything to commit?
    if not gitcmd.has_staged_changes(repo):
        res.note = "no changes to commit"
        _io.log(f"[{name}] no changes to commit")
        return res

    # 7) Commit message (LLM → template → auto), then commit + push.
    text_provider = build_text_provider(settings.message_provider)
    msg, source = message.build_message(
        repo,
        text_provider,
        enabled=settings.message_enabled,
        language=settings.message_language,
        prompt_template=settings.message_prompt,
        timeout=settings.message_timeout,
    )
    res.message, res.message_source = msg, source

    if dry_run:
        stat = gitcmd.staged_stat(repo)
        _io.log(f"[{name}] DRY-RUN would commit, message=「{msg}」 (source={source})")
        _io.log(f"[{name}] staged:\n{stat}")
        gitcmd.git(repo, "reset", "-q")
        return res

    gitcmd.git(repo, "commit", "-m", msg)
    res.committed = True
    _io.log(f"[{name}] ✓ committed: {msg}")

    if settings.push:
        outcome, stderr = gitcmd.push(repo, settings.remote, settings.branch)
        res.pushed = outcome
        if outcome == gitcmd.PUSH_OK:
            _io.log(f"[{name}] ✓ pushed → {settings.remote}/{settings.branch}")
        elif outcome == gitcmd.PUSH_DIVERGED:
            _io.log(
                f"[{name}] push rejected (remote diverged) — local commit kept, NOT force-pushing. "
                f"Resolve manually. git said: {stderr[:200]}",
                "error",
            )
        else:
            _io.log(f"[{name}] push failed (remote unreachable) — local commit kept, will retry. "
                    f"git said: {stderr[:200]}", "warn")

    return res


def _known_or_seed(repo: str, name: str) -> set[str]:
    known = state.load_known_paths(name)
    if known is None:
        known = gitcmd.tracked_top_segments(repo)
        state.save_known_paths(name, known)
        _io.log(f"[{name}] initialised known-paths from {len(known)} tracked top-level entries")
    return known


def _research_unknowns(
    settings: RepoSettings,
    unknown_tops: dict[str, str],
    dry_run: bool,
    res: RepoResult,
) -> None:
    text_provider = build_text_provider(settings.message_provider)
    research_provider = build_research_provider(settings.research_provider, text_provider)
    for seg, entry in sorted(unknown_tops.items()):
        size, count = gates.dir_size_and_count(os.path.join(settings.path, seg))
        if settings.research_enabled:
            decision = research.research_unknown(
                settings.path,
                settings.name,
                seg,
                research_provider,
                size=size,
                count=count,
                timeout=settings.research_timeout,
                dry_run=dry_run,
                skip_on_dry_run=settings.research_skip_on_dry_run,
            )
        else:
            research.warn_unknown(settings.name, seg, size, count)
            decision = None
        res.research.append({"path": seg, "size": size, "count": count, "decision": decision})


__all__ = ["RepoResult", "process_repo", "process_repo_locked"]
