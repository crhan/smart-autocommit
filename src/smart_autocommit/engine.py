"""The per-repo pipeline — orchestrates the six gates, the two LLM points, and the
commit/push, all under a per-repo lock.

Invariants (BRIEF §5):
  * the LLM never blocks a commit — every LLM path degrades to the deterministic one,
    and unknown-path research runs only after the commit/push completes;
  * unknown top-level paths default-EXCLUDE (miss a round rather than commit an
    unseen dir — git history is a one-way door);
  * push never uses ``--force``; a diverged remote keeps the local commit.

Index discipline (so an autocommit never corrupts or loses a user's index):
  * sac commits ONLY the paths it itself approved, via ``git commit --only -- <paths>``
    — anything pre-staged under an unknown top is never committed;
  * a run that does not produce a real commit unstages EXACTLY what sac staged
    (``current staged − pre-existing staged``), never blanket-resetting the user's
    own staged work.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from . import _io, gates, gitcmd, message, research, state
from .config import RepoSettings
from .gates import GATE_DENYLIST, GATE_NESTED, GATE_OVERSIZED, GATE_UNKNOWN, STAGE
from .providers import build_research_provider, build_text_provider


@dataclass
class RepoResult:
    name: str
    ok: bool
    committed: bool = False
    pushed: str | None = None  # PUSH_OK | PUSH_DIVERGED | PUSH_REJECTED | PUSH_UNREACHABLE | None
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
        with _io.repo_lock(state.lock_file(settings.state_key)):
            return process_repo(settings, dry_run=dry_run)
    except _io.LockBusy:
        _io.log(f"[{settings.name}] another instance is running, skipping")
        return RepoResult(settings.name, ok=True, dry_run=dry_run, note="locked (concurrent run)")
    except Exception as exc:  # never let one repo crash a multi-repo run
        # process_repo's own finally has already scope-cleaned its staging; we only
        # report here (a blanket reset would risk the user's pre-existing index).
        _io.log(f"[{settings.name}] unexpected error: {exc}", "error")
        return RepoResult(settings.name, ok=False, dry_run=dry_run, note=f"error: {exc}")


def process_repo(settings: RepoSettings, *, dry_run: bool) -> RepoResult:
    repo = settings.path
    name = settings.name
    res = RepoResult(name=name, ok=True, dry_run=dry_run)

    if not os.path.isdir(os.path.join(repo, ".git")):
        res.ok = False
        res.note = f"not a git repo: {repo}"
        _io.log(f"[{name}] {res.note}", "error")
        return res

    known = _known_or_seed(repo, settings.state_key, name)
    # Paths the engine auto-excluded from prior research `ignore` verdicts (gate 1).
    auto_denylist = state.load_auto_denylist(settings.state_key)
    # The user's pre-existing index — sac must commit none of it implicitly and
    # restore it untouched if this run does not commit.
    pre_staged = {c.path for c in gitcmd.staged_changes(repo)}

    try:
        # 1) Stage all changes to already-tracked files (modified + deleted).
        gitcmd.git(repo, "add", "-u")

        # 2) Run gates 1–4 over each untracked entry.
        unknown_tops: dict[str, str] = {}  # candidate path -> representative entry
        for entry in gitcmd.untracked_entries(repo):
            decision = gates.classify_entry(repo, entry, known, settings.gates, auto_denylist)
            if decision.action == STAGE:
                try:
                    gitcmd.git(repo, "add", "--", decision.entry)
                except gitcmd.GitError as exc:
                    # A racy entry (deleted, or an empty nested repo appeared) must
                    # skip — never abort the whole round.
                    _io.log(f"[{name}] could not stage '{decision.entry}', skipping: {exc}", "warn")
                continue
            res.skipped.setdefault(decision.gate, []).append(decision.entry)
            if decision.gate == GATE_UNKNOWN:
                # Candidate keyed by the concrete entry (a git-collapsed dir like
                # `api_client/` → `api_client`), so auto-apply can approve/deny exactly
                # that path. For a brand-new top this equals its top segment.
                unknown_tops.setdefault(decision.entry.rstrip("/"), decision.entry)
            elif decision.gate == GATE_NESTED:
                _io.log(f"[{name}] gate 2: skipped nested repo '{decision.entry}'")
            elif decision.gate == GATE_OVERSIZED:
                _io.log(f"[{name}] gate 4: skipped oversized '{decision.entry}' ({decision.reason})")
            elif decision.gate == GATE_DENYLIST:
                _io.log(f"[{name}] gate 1: denylisted '{decision.entry}'")

        # 3) Approved set = staged paths whose top is KNOWN. This excludes anything
        #    pre-staged under an unknown top (an external process / aborted prior run),
        #    so the unknown-path safety gate can't be bypassed via the index.
        staged = gitcmd.staged_changes(repo)
        approved = [c for c in staged if gates.covered_by_known(c.path, known)]
        approved_paths = [c.path for c in approved]
        res.staged_tops = sorted({gitcmd.top_segment(c.path) for c in approved})

        intruder_tops = {gitcmd.top_segment(c.path) for c in staged
                         if not gates.covered_by_known(c.path, known)}
        for seg in sorted(intruder_tops):
            res.skipped.setdefault(GATE_UNKNOWN, []).append(seg)
            unknown_tops.setdefault(seg, seg)
            _io.log(f"[{name}] gate 3: pre-staged unknown top '{seg}' will NOT be committed")

        # 4) Gate 6 — bulk-delete interception (over the set we would commit).
        over = gates.gate_bulk_delete(approved, settings.gates.max_deletes)
        if over is not None:
            res.ok = False
            res.aborted = "bulk-delete"
            res.note = f"{over} staged deletions exceed cap {settings.gates.max_deletes}"
            _io.log(
                f"[{name}] gate 6: {over} deletions exceed {settings.gates.max_deletes}; "
                "suspected accidental wipe — commit aborted",
                "error",
            )
            return res  # finally unstages sac's additions

        # 5) Gate 5 — sensitive filename advisory (warn, never block).
        res.sensitive = gates.scan_sensitive(approved)
        if res.sensitive:
            _io.log(f"[{name}] gate 5: new sensitive-looking files: {', '.join(res.sensitive)}", "warn")

        text_provider = build_text_provider(settings.message_provider)

        # 6) Commit message + commit + push, scoped to the approved set.
        if not approved:
            res.note = "no changes to commit"
            if (
                not dry_run
                and settings.push
                and gitcmd.has_unpushed_commits(settings.path, settings.remote, settings.branch)
            ):
                _io.log(f"[{name}] no changes to commit; retrying pending push")
                _push(settings, res)
            else:
                _io.log(f"[{name}] no changes to commit")
        else:
            stat = gitcmd.staged_stat(repo, approved_paths)
            msg, source = message.build_message(
                repo,
                text_provider,
                changes=approved,
                stat=stat,
                enabled=settings.message_enabled,
                language=settings.message_language,
                prompt_template=settings.message_prompt,
                timeout=settings.message_timeout,
                prefix=settings.message_prefix,
                trailer=settings.message_trailer,
            )
            res.message, res.message_source = msg, source

            if dry_run:
                _io.log(f"[{name}] DRY-RUN would commit {len(approved_paths)} path(s), "
                        f"message=「{msg}」 (source={source})")
                _io.log(f"[{name}] staged:\n{stat}")
            else:
                # Commit ONLY the approved paths; pre-staged intruders are never included.
                gitcmd.git(repo, "commit", "--only", "-m", msg, "--", *approved_paths)
                res.committed = True
                _io.log(f"[{name}] ✓ committed: {msg}")
                if settings.push:
                    _push(settings, res)

        # 7) Research unknown paths LAST — only after the commit/push is done, so a
        #    slow or agent-backed researcher can never block or delay a commit
        #    (BRIEF §5: the LLM never blocks a commit). These paths were already
        #    excluded by gate 3; research only produces a logged suggestion.
        if unknown_tops:
            _research_unknowns(settings, text_provider, unknown_tops, dry_run, res)

        return res
    finally:
        _unstage_sac_additions(repo, pre_staged)


def _push(settings: RepoSettings, res: RepoResult) -> None:
    name = settings.name
    # Safety allowlist: never push a secret-bearing config repo to the wrong remote.
    if settings.push_allowed_hosts:
        host = gitcmd.remote_host(settings.path, settings.remote)
        if host not in settings.push_allowed_hosts:
            res.pushed = gitcmd.PUSH_BLOCKED
            _io.log(
                f"[{name}] refusing to push: remote '{settings.remote}' host "
                f"'{host}' not in allowed_hosts {list(settings.push_allowed_hosts)} "
                "— local commit kept",
                "error",
            )
            return
    outcome, stderr = gitcmd.push(settings.path, settings.remote, settings.branch)
    res.pushed = outcome
    if outcome == gitcmd.PUSH_OK:
        _io.log(f"[{name}] ✓ pushed → {settings.remote}/{settings.branch}")
    elif outcome == gitcmd.PUSH_DIVERGED:
        _io.log(f"[{name}] push rejected (remote diverged) — local commit kept, NOT force-pushing. "
                f"Resolve with a manual pull/merge. git said: {stderr[:200]}", "error")
    elif outcome == gitcmd.PUSH_REJECTED:
        _io.log(f"[{name}] push rejected by the server (hook/policy/permissions) — local commit "
                f"kept; pulling will not help. git said: {stderr[:200]}", "error")
    else:
        _io.log(f"[{name}] push failed (remote unreachable) — local commit kept, will retry. "
                f"git said: {stderr[:200]}", "warn")


def _unstage_sac_additions(repo: str, pre_staged: set[str]) -> None:
    """Unstage exactly what sac added this run, leaving the user's pre-existing index.

    Safe in every exit path: after a successful ``--only`` commit the committed paths
    are no longer staged, so ``current − pre_staged`` is empty (or just leftovers);
    on dry-run/abort/exception it precisely undoes sac's staging.
    """
    try:
        current = {c.path for c in gitcmd.staged_changes(repo)}
    except gitcmd.GitError:
        return
    added = sorted(current - pre_staged)
    if added:
        gitcmd.git(repo, "reset", "-q", "--", *added, check=False)


def _dedupe_prefixes(prefixes: set[str]) -> set[str]:
    """Collapse a prefix set to the minimal cover: drop any prefix already covered by a
    shallower one (``src`` makes ``src/python`` redundant), keeping known-paths from
    growing unbounded as auto-apply accretes verdicts."""
    out: set[str] = set()
    for p in sorted(prefixes, key=len):  # shallowest first
        if not gates.covered_by_known(p, out):
            out.add(p)
    return out


def _known_or_seed(repo: str, state_key: str, name: str) -> set[str]:
    known = state.load_known_paths(state_key)
    if known is None:
        known = gitcmd.tracked_top_segments(repo)
        state.save_known_paths(state_key, known)
        _io.log(f"[{name}] initialised known-paths from {len(known)} tracked top-level entries")
    return known


def _research_unknowns(
    settings: RepoSettings,
    text_provider,
    unknown_tops: dict[str, str],
    dry_run: bool,
    res: RepoResult,
) -> None:
    research_provider = build_research_provider(settings.research_provider, text_provider)
    seen = state.load_research_seen(settings.state_key)
    now = state.local_now()
    sizes: dict[str, tuple[int, int]] = {}
    to_research: list[str] = []
    for seg, _entry in sorted(unknown_tops.items()):
        size, count = gates.dir_size_and_count(os.path.join(settings.path, seg))
        sizes[seg] = (size, count)
        if not settings.research_enabled:
            research.warn_unknown(settings.name, seg, size, count)
            res.research.append({"path": seg, "size": size, "count": count, "decision": None})
            continue
        # Cooldown: a path with a recent definitive suggestion is not re-researched —
        # caps a long-lived unknown at one research run per cooldown window instead of
        # one per timer tick, and stops the research log from growing unbounded.
        prior = seen.get(seg)
        if not dry_run and prior and research.in_cooldown(prior, settings.research_cooldown_days, now):
            decision = prior.get("decision")
            if prior.get("reason") == "sensitive":
                note = "held for review (sensitive files)"
            else:
                note = f"suggests {decision or 'undetermined'}"
            _io.log(f"[{settings.name}] gate 3: unknown path '{seg}' already researched "
                    f"({note}); within cooldown, skipping re-research")
            res.research.append(
                {"path": seg, "size": size, "count": count, "decision": decision, "cooldown": True}
            )
            continue
        if dry_run and settings.research_skip_on_dry_run:
            _io.log(f"[{settings.name}] dry-run: skipping research for '{seg}'")
            res.research.append({"path": seg, "size": size, "count": count, "decision": None})
            continue
        to_research.append(seg)

    if not to_research:
        return

    # One batch session judges all remaining candidates; a tool-using agent looks at
    # each as deep as it decides, a plain provider falls back to per-path research.
    # Failure/timeout/omission → that path is absent or None → undetermined → retried.
    verdicts = research_provider.research_batch(
        settings.path, to_research, timeout=settings.research_timeout
    )
    apply = settings.research_auto_apply and not dry_run
    to_track: set[str] = set()
    to_ignore: set[str] = set()
    audit: list[dict] = []
    for seg in to_research:
        size, count = sizes[seg]
        got = verdicts.get(seg)
        if got is None:
            decision, detail = None, "no verdict returned for this path (undetermined)"
        else:
            decision, detail = got
        research.record_research_block(
            settings.name, seg, decision, detail, size, count, now, state_key=settings.state_key
        )

        # Auto-apply (opt-in): a confirmed verdict updates the engine's own rules,
        # taking effect NEXT run. track is held back if the path holds sensitive-looking
        # files (an auto-tracked secret would land in history + be pushed).
        applied: str | None = None
        if apply and decision == "track":
            if gates.has_sensitive_files(os.path.join(settings.path, seg)):
                _io.log(f"[{settings.name}] research: '{seg}' looks track-worthy but holds "
                        "sensitive-looking files — NOT auto-tracking, left for human review", "warn")
                state.record_research(settings.state_key, seg, None, now, reason="sensitive")
                res.research.append({"path": seg, "size": size, "count": count,
                                     "decision": None, "held": "sensitive"})
                continue
            to_track.add(seg)
            applied = "track→known"
        elif apply and decision == "ignore":
            to_ignore.add(seg)
            applied = "ignore→denylist"

        # Only a definitive track/ignore starts the cooldown; an undetermined path
        # (provider down, omitted, no DECISION) is left to retry next run.
        if not dry_run and decision is not None:
            state.record_research(settings.state_key, seg, decision, now)
        entry = {"path": seg, "size": size, "count": count, "decision": decision}
        if applied:
            entry["applied"] = applied
            audit.append({"path": seg, "decision": decision, "applied": applied})
        res.research.append(entry)

    # Persist the rule changes once (taking effect next run), with an audit breadcrumb.
    if to_track:
        merged = _dedupe_prefixes((state.load_known_paths(settings.state_key) or set()) | to_track)
        state.save_known_paths(settings.state_key, merged)
        _io.log(f"[{settings.name}] research: auto-added to known-paths (effective next run): "
                f"{', '.join(sorted(to_track))}")
    if to_ignore:
        state.save_auto_denylist(settings.state_key,
                                 state.load_auto_denylist(settings.state_key) | to_ignore)
        _io.log(f"[{settings.name}] research: auto-added to denylist: {', '.join(sorted(to_ignore))}")
    for rec in audit:
        state.append_audit(settings.state_key, rec, now)


__all__ = ["RepoResult", "process_repo", "process_repo_locked"]
