"""The scenario matrix — the engine's acceptance backbone (BRIEF §8).

Covers all six gates + LLM degradation + dry-run + push outcomes + Chinese paths
+ research decisions, plus the deterministic-only path (no real LLM is ever
called: provider stubs are real ``command`` providers running ``printf``/``false``,
so they're offline, deterministic, and still exercise the provider code).
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from smart_autocommit.config import Config, RepoSettings
from smart_autocommit.engine import RepoResult, process_repo

# A real command provider that deterministically returns a fixed message.
STUB_MESSAGE = {"type": "command", "command": ["printf", "%s", "sac-test: stub commit message"]}
# A command provider that always fails → message degrades to the template.
FAIL_MESSAGE = {"type": "command", "command": ["false"]}
# A chat researcher whose underlying text model deterministically says "ignore".
RESEARCH_IGNORE = {
    "type": "chat",
    "text": {"type": "command", "command": ["printf", "%s", "runtime junk\nDECISION: ignore"]},
}
# A researcher that would say "track" — used to prove the cooldown skips it.
RESEARCH_TRACK = {
    "type": "chat",
    "text": {"type": "command", "command": ["printf", "%s", "real config\nDECISION: track"]},
}

# ── escalating-provider stubs ────────────────────────────────────────────────
# An agent sub-provider stub: `AgentResearchProvider` appends pi-specific flags
# (`-p <prompt> --model … --tools … --no-session`) to `command`. Wrapping the stub in
# `sh -c '<script>'` makes those trailing args harmless positional params ($0,$1,…) the
# script ignores, so it deterministically prints a fixed DECISION regardless of flags.
def _agent_stub(decision: str) -> dict:
    return {"type": "agent",
            "command": ["sh", "-c", f"printf 'agent read the contents\\nDECISION: {decision}\\n'"]}


def _agent_batch_stub(inner_json: str) -> dict:
    """A pi-style agent stub for the BATCH path: emits a fenced JSON verdict block.

    `inner_json` is the object after the fence (no single quotes — JSON uses double).
    sh -c ignores the pi flags AgentResearchProvider.research_batch appends.
    """
    script = "printf '```json\\n%s\\n```\\n' '" + inner_json + "'"
    return {"type": "agent", "command": ["sh", "-c", script]}


# chat is decisive `ignore`; the agent is a `track` TRIPWIRE that must never run.
ESCALATE_CHAT_IGNORE = {
    "type": "escalating",
    "chat": {"type": "chat",
             "text": {"type": "command", "command": ["printf", "%s", "cache by its name\nDECISION: ignore"]}},
    "agent": _agent_stub("track"),
}
# chat is fooled into `track`; the agent reads contents and OVERRIDES to `ignore`.
ESCALATE_RESCUE = {
    "type": "escalating",
    "chat": {"type": "chat",
             "text": {"type": "command", "command": ["printf", "%s", "looks like a python pkg\nDECISION: track"]}},
    "agent": _agent_stub("ignore"),
}
# chat says `track`; the agent binary does not exist → undetermined (not a frozen track).
ESCALATE_AGENT_DOWN = {
    "type": "escalating",
    "chat": {"type": "chat",
             "text": {"type": "command", "command": ["printf", "%s", "looks like source\nDECISION: track"]}},
    "agent": {"type": "agent", "command": ["sac-no-such-agent-binary-xyz"]},
}


# ── git test helpers ─────────────────────────────────────────────────────────
def _git(repo: str | Path, *args: str) -> str:
    out = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    )
    return out.stdout.strip()


def init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q")
    _git(path, "config", "user.email", "test@example.com")
    _git(path, "config", "user.name", "sac-test")
    _git(path, "config", "commit.gpgsign", "false")
    return path


def write(repo: Path, rel: str, content: str = "x\n") -> None:
    target = repo / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def commit_all(repo: Path, msg: str = "init") -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", msg)


def log_count(repo: Path) -> int:
    out = subprocess.run(
        ["git", "-C", str(repo), "rev-list", "--count", "HEAD"],
        capture_output=True, text=True,
    )
    return int(out.stdout.strip() or "0")


def build_settings(
    repo: Path,
    name: str = "scenario",
    *,
    message_provider: dict | None = None,
    research_provider: dict | None = None,
    message_enabled: bool = True,
    research_enabled: bool = False,
    push: bool = False,
    push_allowed_hosts: list[str] | None = None,
    remote: str = "origin",
    branch: str = "main",
    gates: dict | None = None,
    language: str = "en",
    research_auto_apply: bool = False,
) -> RepoSettings:
    """Resolve real :class:`RepoSettings` through the real config layering."""
    defaults: dict = {
        "push": push,
        "push_allowed_hosts": push_allowed_hosts or [],
        "remote": remote,
        "branch": branch,
        "message": {
            "enabled": message_enabled,
            "language": language,
            "provider": message_provider or STUB_MESSAGE,
        },
        "research": {"enabled": research_enabled, "skip_on_dry_run": True,
                     "provider": research_provider, "auto_apply": research_auto_apply},
    }
    if gates:
        defaults["gates"] = gates
    cfg = Config(defaults=defaults, providers={}, repos=[])
    return cfg.resolve({"name": name, "path": str(repo)}, str(repo))


# ── declarative expectations ─────────────────────────────────────────────────
@dataclass
class Expect:
    ok: bool | None = None
    committed: bool | None = None
    pushed: str | None = None
    aborted: str | None = None
    message_source: str | None = None
    message_contains: str | None = None
    staged_tops_superset: set[str] | None = None
    staged_tops_excludes: set[str] | None = None
    skipped_gate: str | None = None
    skipped_has: tuple[str, str] | None = None  # (gate, substring of an entry)
    research_decisions: dict[str, str | None] | None = None
    research_seen_excludes: str | None = None  # path must NOT be frozen into the cooldown (retryable)
    known_after_includes: str | None = None  # auto-apply added this to known-paths (next-run)
    denylist_after_includes: str | None = None  # auto-apply added this to the auto-denylist
    sensitive_has: str | None = None
    note_contains: str | None = None
    commits_unchanged: bool = False  # repo HEAD count must equal the pre-run count


def check(
    expect: Expect, result: RepoResult, repo: Path, commits_before: int, state_key: str = ""
) -> list[str]:
    fails: list[str] = []

    def eq(label: str, want: object, got: object) -> None:
        if want is not None and want != got:
            fails.append(f"{label}: expected {want!r}, got {got!r}")

    eq("ok", expect.ok, result.ok)
    eq("committed", expect.committed, result.committed)
    eq("pushed", expect.pushed, result.pushed)
    eq("aborted", expect.aborted, result.aborted)
    eq("message_source", expect.message_source, result.message_source)

    if expect.message_contains and expect.message_contains not in (result.message or ""):
        fails.append(f"message should contain {expect.message_contains!r}, got {result.message!r}")
    if expect.staged_tops_superset and not expect.staged_tops_superset <= set(result.staged_tops):
        fails.append(f"staged_tops {set(result.staged_tops)} missing {expect.staged_tops_superset}")
    if expect.staged_tops_excludes and expect.staged_tops_excludes & set(result.staged_tops):
        fails.append(f"staged_tops {set(result.staged_tops)} should exclude {expect.staged_tops_excludes}")
    if expect.skipped_gate and expect.skipped_gate not in result.skipped:
        fails.append(f"expected a skip at gate {expect.skipped_gate!r}, skipped={result.skipped}")
    if expect.skipped_has:
        gate, sub = expect.skipped_has
        if not any(sub in e for e in result.skipped.get(gate, [])):
            fails.append(f"gate {gate} should have skipped an entry containing {sub!r}: {result.skipped.get(gate)}")
    if expect.research_decisions is not None:
        got = {r["path"]: r["decision"] for r in result.research}
        for path, decision in expect.research_decisions.items():
            if got.get(path) != decision:
                fails.append(f"research[{path}]: expected {decision!r}, got {got.get(path)!r}")
    if expect.research_seen_excludes is not None:
        from smart_autocommit import state
        seen = state.load_research_seen(state_key)
        if expect.research_seen_excludes in seen:
            fails.append(
                f"{expect.research_seen_excludes!r} must NOT be recorded in the cooldown "
                f"(an undetermined verdict is retryable), but seen.json has {seen}"
            )
    if expect.known_after_includes is not None:
        from smart_autocommit import gates, state
        known = state.load_known_paths(state_key) or set()
        if not gates.covered_by_known(expect.known_after_includes, known):
            fails.append(f"{expect.known_after_includes!r} should be covered by known-paths "
                         f"after auto-apply, got {sorted(known)}")
    if expect.denylist_after_includes is not None:
        from smart_autocommit import gates, state
        dl = state.load_auto_denylist(state_key)
        if not gates.covered_by_known(expect.denylist_after_includes, dl):
            fails.append(f"{expect.denylist_after_includes!r} should be in the auto-denylist "
                         f"after auto-apply, got {sorted(dl)}")
    if expect.sensitive_has and not any(expect.sensitive_has in s for s in result.sensitive):
        fails.append(f"sensitive should flag {expect.sensitive_has!r}, got {result.sensitive}")
    if expect.note_contains and expect.note_contains not in (result.note or ""):
        fails.append(f"note should contain {expect.note_contains!r}, got {result.note!r}")
    if expect.commits_unchanged and log_count(repo) != commits_before:
        fails.append(f"commit count changed: {commits_before} -> {log_count(repo)}")
    return fails


# ── scenario model + runner ──────────────────────────────────────────────────
@dataclass
class Scenario:
    id: str
    category: str
    description: str
    build: Callable[[Path], RepoSettings]
    expect: Expect
    dry_run: bool = False


@dataclass
class ScenarioResult:
    id: str
    passed: bool
    failures: list[str] = field(default_factory=list)
    result_summary: dict = field(default_factory=dict)


def run_scenario(scenario: Scenario) -> ScenarioResult:
    """Build the repo in an isolated state dir, run the engine, check expectations."""
    with tempfile.TemporaryDirectory(prefix="sac-eval-") as tmp:
        root = Path(tmp)
        prev_state = os.environ.get("SMART_AUTOCOMMIT_STATE")
        os.environ["SMART_AUTOCOMMIT_STATE"] = str(root / "state")
        try:
            settings = scenario.build(root)
            commits_before = log_count(Path(settings.path))
            result = process_repo(settings, dry_run=scenario.dry_run)
            failures = check(
                scenario.expect, result, Path(settings.path), commits_before, settings.state_key
            )
            return ScenarioResult(scenario.id, not failures, failures, result.as_dict())
        finally:
            if prev_state is None:
                os.environ.pop("SMART_AUTOCOMMIT_STATE", None)
            else:
                os.environ["SMART_AUTOCOMMIT_STATE"] = prev_state


# ── the matrix ───────────────────────────────────────────────────────────────
def _happy(root: Path) -> RepoSettings:
    repo = init_repo(root / "repo")
    write(repo, "README.md", "hello\n")
    write(repo, "src/main.py", "print(1)\n")
    commit_all(repo)
    write(repo, "README.md", "hello\nworld\n")  # modify tracked
    write(repo, "src/util.py", "print(2)\n")  # new file under known top
    return build_settings(repo, "happy")


def _no_changes(root: Path) -> RepoSettings:
    repo = init_repo(root / "repo")
    write(repo, "README.md")
    commit_all(repo)
    return build_settings(repo, "nochange")


def _unknown_path(root: Path) -> RepoSettings:
    repo = init_repo(root / "repo")
    write(repo, "README.md", "hi\n")
    commit_all(repo)
    write(repo, "README.md", "hi\nmore\n")  # known change so it still commits
    write(repo, "newdir/blob.bin", "data\n")  # unfamiliar top
    return build_settings(repo, "unknown")


def _nested_repo(root: Path) -> RepoSettings:
    repo = init_repo(root / "repo")
    write(repo, "README.md")
    commit_all(repo)
    write(repo, "README.md", "changed\n")
    nested = repo / "vendored"
    init_repo(nested)
    write(nested, "thing.txt")
    return build_settings(repo, "nested")


def _big_dir(root: Path) -> RepoSettings:
    repo = init_repo(root / "repo")
    write(repo, "README.md")
    commit_all(repo)
    write(repo, "README.md", "changed\n")
    for i in range(30):
        write(repo, f"cache/f{i}", f"{i}\n")  # new top with too many files
    # Pre-seed known so it clears gate 3 and is judged by gate 4 instead.
    from smart_autocommit import state

    state.save_known_paths("bigdir", {"README.md", "cache"})
    return build_settings(repo, "bigdir", gates={"max_dir_files": 5})


def _bulk_delete(root: Path) -> RepoSettings:
    repo = init_repo(root / "repo")
    for i in range(8):
        write(repo, f"data/f{i}")
    write(repo, "data/keep")  # keep the dir non-empty
    commit_all(repo)
    for i in range(8):
        (repo / "data" / f"f{i}").unlink()
    return build_settings(repo, "bulk", gates={"max_deletes": 3})


def _llm_degradation(root: Path) -> RepoSettings:
    repo = init_repo(root / "repo")
    write(repo, "README.md")
    commit_all(repo)
    write(repo, "README.md", "changed\n")
    return build_settings(repo, "degrade", message_provider=FAIL_MESSAGE)


def _dry_run(root: Path) -> RepoSettings:
    repo = init_repo(root / "repo")
    write(repo, "README.md")
    commit_all(repo)
    write(repo, "README.md", "changed\n")
    return build_settings(repo, "dryrun")


def _push_diverged(root: Path) -> RepoSettings:
    remote = root / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    repo = init_repo(root / "repo")
    write(repo, "README.md", "v1\n")
    commit_all(repo)
    _git(repo, "branch", "-M", "main")
    _git(repo, "remote", "add", "origin", str(remote))
    _git(repo, "push", "-q", "origin", "main")
    # Diverge the remote via a second clone, then make a conflicting local change.
    other = init_repo(root / "other")
    _git(other, "remote", "add", "origin", str(remote))
    _git(other, "fetch", "-q", "origin")
    _git(other, "checkout", "-q", "-B", "main", "origin/main")
    write(other, "README.md", "remote-side\n")
    commit_all(other, "remote change")
    _git(other, "push", "-q", "origin", "main")
    write(repo, "README.md", "local-side\n")
    return build_settings(repo, "diverged", push=True, remote="origin", branch="main")


def _push_unreachable(root: Path) -> RepoSettings:
    repo = init_repo(root / "repo")
    write(repo, "README.md", "v1\n")
    commit_all(repo)
    _git(repo, "branch", "-M", "main")
    _git(repo, "remote", "add", "origin", str(root / "does-not-exist.git"))
    write(repo, "README.md", "v2\n")
    return build_settings(repo, "unreachable", push=True, remote="origin", branch="main")


def _chinese_path(root: Path) -> RepoSettings:
    repo = init_repo(root / "repo")
    write(repo, "README.md", "hi\n")
    write(repo, "docs/intro.md", "x\n")
    commit_all(repo)
    write(repo, "README.md", "hi\nmore\n")
    write(repo, "docs/中文文件.md", "内容\n")  # new file under KNOWN top → should stage
    write(repo, "陌生目录/数据.txt", "内容\n")  # unfamiliar Chinese top → excluded, not octal-escaped
    return build_settings(repo, "chinese")


def _research_decision(root: Path) -> RepoSettings:
    repo = init_repo(root / "repo")
    write(repo, "README.md")
    commit_all(repo)
    write(repo, "README.md", "changed\n")
    write(repo, "node_modules/pkg/index.js", "x\n")  # unknown top to research
    return build_settings(repo, "research", research_enabled=True, research_provider=RESEARCH_IGNORE)


def _research_without_commit(root: Path) -> RepoSettings:
    repo = init_repo(root / "repo")
    write(repo, "README.md")
    commit_all(repo)
    write(repo, "vendor/lib.js", "x\n")  # unknown top, and NOTHING else changed
    return build_settings(repo, "researchonly", research_enabled=True, research_provider=RESEARCH_IGNORE)


def _research_cooldown(root: Path) -> RepoSettings:
    repo = init_repo(root / "repo")
    write(repo, "README.md")
    commit_all(repo)
    write(repo, "README.md", "changed\n")  # tracked change so it still commits
    write(repo, "vendor/lib.js", "x\n")  # unknown top, "already researched" below
    from datetime import datetime

    from smart_autocommit import state

    # Pre-seed: vendor was just researched with an `ignore` suggestion. The provider
    # here would say `track` — if the cooldown works it is never consulted, so the
    # recorded `ignore` is what surfaces.
    state.record_research("cooldown", "vendor", "ignore", datetime.now())
    return build_settings(repo, "cooldown", research_enabled=True, research_provider=RESEARCH_TRACK)


def _escalate_chat_ignore(root: Path) -> RepoSettings:
    repo = init_repo(root / "repo")
    write(repo, "README.md")
    commit_all(repo)
    write(repo, "README.md", "changed\n")
    write(repo, "cachedir/blob.bin", "x\n")  # unknown top a chat `ignore` resolves on sight
    return build_settings(repo, "esc_ignore", research_enabled=True, research_provider=ESCALATE_CHAT_IGNORE)


def _escalate_rescue(root: Path) -> RepoSettings:
    repo = init_repo(root / "repo")
    write(repo, "README.md")
    commit_all(repo)
    write(repo, "README.md", "changed\n")
    # Looks like a Python SDK package by its names → chat would `track`; the agent stub
    # plays the role of having read the codegen header and overrides to `ignore`.
    write(repo, "api_client/__init__.py", "x\n")
    write(repo, "api_client/users.py", "# Code generated by openapi-generator. DO NOT EDIT.\n")
    return build_settings(repo, "esc_rescue", research_enabled=True, research_provider=ESCALATE_RESCUE)


def _escalate_agent_down(root: Path) -> RepoSettings:
    repo = init_repo(root / "repo")
    write(repo, "README.md")
    commit_all(repo)
    write(repo, "README.md", "changed\n")
    write(repo, "mystery/thing.py", "x\n")  # chat says track; agent binary is missing
    return build_settings(repo, "esc_agentdown", research_enabled=True, research_provider=ESCALATE_AGENT_DOWN)


def _agent_batch_research(root: Path) -> RepoSettings:
    repo = init_repo(root / "repo")
    write(repo, "README.md")
    commit_all(repo)
    write(repo, "README.md", "changed\n")
    write(repo, "datadir/blob.bin", "x\n")  # unknown top, judged in one batch session
    return build_settings(
        repo, "agentbatch", research_enabled=True,
        research_provider=_agent_batch_stub(
            '{"verdicts":[{"path":"datadir","decision":"ignore","reason":"orphan data dump"}]}'
        ),
    )


def _autoapply_track(root: Path) -> RepoSettings:
    repo = init_repo(root / "repo")
    write(repo, "README.md")
    commit_all(repo)
    write(repo, "README.md", "changed\n")
    write(repo, "mylib/core.py", "def f():\n    return 1\n")  # unknown; agent says track
    return build_settings(
        repo, "aatrack", research_enabled=True, research_auto_apply=True,
        research_provider=_agent_batch_stub(
            '{"verdicts":[{"path":"mylib","decision":"track","reason":"hand-written source"}]}'
        ),
    )


def _autoapply_ignore(root: Path) -> RepoSettings:
    repo = init_repo(root / "repo")
    write(repo, "README.md")
    commit_all(repo)
    write(repo, "README.md", "changed\n")
    write(repo, "junkcache/x.bin", "x\n")  # unknown; agent says ignore
    return build_settings(
        repo, "aaignore", research_enabled=True, research_auto_apply=True,
        research_provider=_agent_batch_stub(
            '{"verdicts":[{"path":"junkcache","decision":"ignore","reason":"runtime cache"}]}'
        ),
    )


def _autoapply_sensitive_held(root: Path) -> RepoSettings:
    repo = init_repo(root / "repo")
    write(repo, "README.md")
    commit_all(repo)
    write(repo, "README.md", "changed\n")
    write(repo, "vault/id_rsa", "PRIVATE KEY\n")  # sensitive file inside the unknown dir
    write(repo, "vault/settings.py", "x\n")
    return build_settings(
        repo, "aasens", research_enabled=True, research_auto_apply=True,
        research_provider=_agent_batch_stub(
            '{"verdicts":[{"path":"vault","decision":"track","reason":"looks like config"}]}'
        ),
    )


def _denylist(root: Path) -> RepoSettings:
    repo = init_repo(root / "repo")
    write(repo, "README.md")
    commit_all(repo)
    write(repo, "README.md", "changed\n")
    write(repo, "build.log", "noise\n")  # known? no — but denylist matches first
    from smart_autocommit import state

    state.save_known_paths("deny", {"README.md", "build.log"})
    return build_settings(repo, "deny", gates={"denylist": ["*.log"]})


def _sensitive(root: Path) -> RepoSettings:
    repo = init_repo(root / "repo")
    write(repo, "README.md")
    write(repo, "secrets/id_rsa", "KEY\n")  # already tracked top
    commit_all(repo)
    write(repo, "secrets/server.pem", "CERT\n")  # new sensitive file under known top
    return build_settings(repo, "sensitive")


def _real_repo_dry_run(root: Path) -> RepoSettings:
    repo = init_repo(root / "repo")
    write(repo, ".gitignore", "*.pyc\n__pycache__/\nnode_modules/\n")
    write(repo, "README.md", "# project\n")
    write(repo, "src/app.py", "print(1)\n")
    write(repo, "tests/test_app.py", "assert True\n")
    commit_all(repo)
    write(repo, "src/app.py", "print(2)\n")
    write(repo, "src/__pycache__/app.pyc", "junk\n")  # ignored by .gitignore → never seen
    write(repo, "node_modules/x/index.js", "junk\n")  # ignored
    return build_settings(repo, "realdry")


ALL_SCENARIOS: list[Scenario] = [
    Scenario("happy_path", "core", "tracked change + new file under a known top commits with an LLM message",
             _happy, Expect(ok=True, committed=True, message_source="llm",
                            message_contains="stub commit message", staged_tops_superset={"README.md", "src"})),
    Scenario("no_changes", "core", "a clean repo commits nothing",
             _no_changes, Expect(ok=True, committed=False, note_contains="no changes")),
    Scenario("unknown_path", "gate3", "an unfamiliar top-level dir is excluded; known change still commits",
             _unknown_path, Expect(ok=True, committed=True, skipped_gate="unknown",
                                   staged_tops_excludes={"newdir"})),
    Scenario("nested_repo", "gate2", "a nested git repo is skipped",
             _nested_repo, Expect(ok=True, committed=True, skipped_gate="nested",
                                  skipped_has=("nested", "vendored"))),
    Scenario("big_dir", "gate4", "a new known top over the file-count cap is excluded",
             _big_dir, Expect(ok=True, committed=True, skipped_gate="oversized",
                             skipped_has=("oversized", "cache"))),
    Scenario("bulk_delete", "gate6", "too many staged deletions aborts the commit and unstages everything",
             _bulk_delete, Expect(ok=False, committed=False, aborted="bulk-delete", commits_unchanged=True)),
    Scenario("llm_degradation", "degrade", "a failing message provider falls back to the template",
             _llm_degradation, Expect(ok=True, committed=True, message_source="template")),
    Scenario("dry_run", "mode", "dry-run computes a message but commits nothing",
             _dry_run, Expect(ok=True, committed=False, message_source="llm", commits_unchanged=True),
             dry_run=True),
    Scenario("push_diverged", "push", "a diverged remote keeps the local commit, never force-pushes",
             _push_diverged, Expect(ok=True, committed=True, pushed="diverged")),
    Scenario("push_unreachable", "push", "an unreachable remote keeps the local commit",
             _push_unreachable, Expect(ok=True, committed=True, pushed="unreachable")),
    Scenario("chinese_path", "i18n", "Chinese paths parse without octal escaping; unknown Chinese top excluded",
             _chinese_path, Expect(ok=True, committed=True, staged_tops_superset={"docs"},
                                   skipped_has=("unknown", "陌生目录"))),
    Scenario("research_decision", "gate3", "an unknown path is researched into an ignore suggestion (not applied)",
             _research_decision, Expect(ok=True, committed=True, skipped_gate="unknown",
                                       research_decisions={"node_modules": "ignore"})),
    Scenario("research_without_commit", "gate3",
             "research still runs (after the commit stage) when there is nothing to commit",
             _research_without_commit, Expect(ok=True, committed=False, note_contains="no changes",
                                             research_decisions={"vendor": "ignore"})),
    Scenario("research_cooldown", "gate3",
             "a path researched within the cooldown is not re-researched (recorded suggestion reused)",
             _research_cooldown, Expect(ok=True, committed=True,
                                       research_decisions={"vendor": "ignore"})),
    Scenario("escalate_chat_ignore", "gate3",
             "escalating: a chat `ignore` is trusted; the agent (a track tripwire) is never consulted",
             _escalate_chat_ignore, Expect(ok=True, committed=True, skipped_gate="unknown",
                                          research_decisions={"cachedir": "ignore"})),
    Scenario("escalate_rescue", "gate3",
             "escalating: chat says track, the agent reads contents and overrides to ignore (the rescue)",
             _escalate_rescue, Expect(ok=True, committed=True, skipped_gate="unknown",
                                     research_decisions={"api_client": "ignore"})),
    Scenario("escalate_agent_unavailable", "gate3",
             "escalating: chat track + agent unavailable → undetermined, NOT frozen into cooldown (retryable)",
             _escalate_agent_down, Expect(ok=True, committed=True, skipped_gate="unknown",
                                         research_decisions={"mystery": None},
                                         research_seen_excludes="mystery")),
    Scenario("agent_batch_research", "gate3",
             "a pi-style agent judges unknown paths in one batch session (fenced JSON verdicts parsed)",
             _agent_batch_research, Expect(ok=True, committed=True, skipped_gate="unknown",
                                          research_decisions={"datadir": "ignore"})),
    Scenario("auto_apply_track", "gate3",
             "auto-apply on: a track verdict adds the path to known-paths (effective next run)",
             _autoapply_track, Expect(ok=True, committed=True, skipped_gate="unknown",
                                     research_decisions={"mylib": "track"}, known_after_includes="mylib")),
    Scenario("auto_apply_ignore", "gate3",
             "auto-apply on: an ignore verdict adds the path to the engine's auto-denylist",
             _autoapply_ignore, Expect(ok=True, committed=True, skipped_gate="unknown",
                                      research_decisions={"junkcache": "ignore"},
                                      denylist_after_includes="junkcache")),
    Scenario("auto_apply_sensitive_held", "gate3",
             "auto-apply on: a track verdict is HELD (not applied) when the path holds sensitive files",
             _autoapply_sensitive_held, Expect(ok=True, committed=True, skipped_gate="unknown",
                                              research_decisions={"vault": None})),
    Scenario("denylist", "gate1", "an engine denylist glob excludes a matching new file",
             _denylist, Expect(ok=True, committed=True, skipped_gate="denylist",
                              skipped_has=("denylist", "build.log"))),
    Scenario("sensitive_advisory", "gate5", "a sensitive-looking file is flagged but still committed",
             _sensitive, Expect(ok=True, committed=True, sensitive_has="server.pem")),
    Scenario("real_repo_dry_run", "mode", "a realistic repo dry-run: gitignored junk never appears",
             _real_repo_dry_run, Expect(ok=True, committed=False, message_source="llm",
                                       staged_tops_excludes={"node_modules"}, commits_unchanged=True),
             dry_run=True),
]


__all__ = ["Scenario", "ScenarioResult", "Expect", "run_scenario", "ALL_SCENARIOS"]
