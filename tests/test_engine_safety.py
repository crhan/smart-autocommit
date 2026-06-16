"""Regression tests for the index-safety fixes from the pre-cutover review.

These cover the paths the review flagged as untested: pre-staged intruders, the
user's pre-existing index under dry-run/exception, special-char filenames, and the
basename collision.
"""

from __future__ import annotations

import subprocess

import pytest

from smart_autocommit import gitcmd, message, state
from smart_autocommit.config import Config
from smart_autocommit.engine import process_repo, process_repo_locked

from evals.scenarios import build_settings, commit_all, init_repo, write


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


def _head_files(repo) -> set[str]:
    out = subprocess.run(
        ["git", "-C", str(repo), "show", "--name-only", "--format=", "HEAD"],
        capture_output=True, text=True,
    )
    return {ln for ln in out.stdout.splitlines() if ln.strip()}


@pytest.fixture(autouse=True)
def _isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("SMART_AUTOCOMMIT_STATE", str(tmp_path / "state"))


def test_pre_staged_unknown_top_is_not_committed(tmp_path):
    """Finding 1: a file pre-staged under an unknown top must never reach history."""
    repo = init_repo(tmp_path / "r")
    write(repo, "README.md", "v1\n")
    commit_all(repo)
    # Steady state: known-paths already established (not a first run), excluding vendor.
    state.save_known_paths("pre", {"README.md"})
    write(repo, "README.md", "v2\n")  # a legitimate known change
    write(repo, "vendor/lib.js", "junk\n")
    _git(repo, "add", "vendor/lib.js")  # external/aborted-run pre-staging under unknown top

    settings = build_settings(repo, "pre")
    result = process_repo(settings, dry_run=False)

    assert result.committed
    assert "README.md" in _head_files(repo)
    assert not any(p.startswith("vendor/") for p in _head_files(repo))  # intruder excluded
    # the intruder stays staged (we didn't touch the user's index), and is surfaced
    assert "vendor" in result.skipped.get("unknown", [])
    assert any(c.path == "vendor/lib.js" for c in gitcmd.staged_changes(repo))


def test_dry_run_preserves_user_staged_index(tmp_path):
    """Finding 5: dry-run must not wipe a user's pre-existing staged change."""
    repo = init_repo(tmp_path / "r")
    write(repo, "a.txt", "1\n")
    write(repo, "b.txt", "1\n")
    commit_all(repo)
    write(repo, "a.txt", "2\n")
    write(repo, "b.txt", "2\n")
    _git(repo, "add", "a.txt")  # user deliberately stages a.txt

    settings = build_settings(repo, "dry")
    process_repo(settings, dry_run=True)

    staged = {c.path for c in gitcmd.staged_changes(repo)}
    assert "a.txt" in staged  # user's staging survives dry-run


def test_exception_after_staging_restores_index(tmp_path, monkeypatch):
    """Findings 2 & 4: an exception mid-pipeline must not leave sac's staging behind."""
    repo = init_repo(tmp_path / "r")
    write(repo, "a.txt", "1\n")
    commit_all(repo)
    write(repo, "a.txt", "2\n")  # a change sac would stage

    def _boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(message, "build_message", _boom)
    settings = build_settings(repo, "boom")
    result = process_repo_locked(settings, dry_run=False)

    assert result.ok is False
    # sac's `git add -u` of a.txt must have been unstaged by the finally cleanup
    assert not gitcmd.has_staged_changes(repo)


def test_special_char_filename_is_committed(tmp_path):
    """Finding 3: a new untracked file with spaces must stage, not abort the round."""
    repo = init_repo(tmp_path / "r")
    write(repo, "docs/intro.md", "x\n")
    commit_all(repo)  # known = {docs}
    write(repo, "docs/a file with spaces.md", "hi\n")  # under a known top

    settings = build_settings(repo, "spaces")
    result = process_repo(settings, dry_run=False)

    assert result.committed
    assert "docs/a file with spaces.md" in _head_files(repo)


def test_basename_collision_distinct_state_keys(tmp_path):
    """Finding 6: two in-place repos sharing a basename get distinct state keys."""
    a = init_repo(tmp_path / "wsA" / "proj")
    b = init_repo(tmp_path / "wsB" / "proj")
    cfg = Config.empty()
    sa = cfg.resolve({"path": str(a)}, str(a))  # no explicit name → ad-hoc in-place
    sb = cfg.resolve({"path": str(b)}, str(b))
    assert sa.name == sb.name == "proj"
    assert sa.state_key != sb.state_key  # no lock/known-paths collision


def test_push_allowlist_blocks_disallowed_host(tmp_path):
    """A remote whose host is not in push_allowed_hosts is refused; commit kept local."""
    repo = init_repo(tmp_path / "r")
    write(repo, "a.txt", "1\n")
    commit_all(repo)
    _git(repo, "remote", "add", "origin", str(tmp_path / "elsewhere.git"))  # local path → host None
    write(repo, "a.txt", "2\n")
    settings = build_settings(repo, "blocked", push=True, push_allowed_hosts=["git.crhan.com"])
    result = process_repo(settings, dry_run=False)
    assert result.committed is True  # commit still made locally
    assert result.pushed == "blocked"  # push refused by the allowlist


def test_no_changes_retries_pending_push(tmp_path):
    """A previous push failure may leave HEAD ahead; a later clean run should push it."""
    remote = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)

    repo = init_repo(tmp_path / "r")
    _git(repo, "branch", "-M", "main")
    write(repo, "a.txt", "1\n")
    commit_all(repo)
    _git(repo, "remote", "add", "origin", str(remote))
    _git(repo, "push", "-u", "origin", "main")

    write(repo, "a.txt", "2\n")
    commit_all(repo, "local ahead")

    settings = build_settings(repo, "retry-push", push=True)
    result = process_repo(settings, dry_run=False)

    assert result.committed is False
    assert result.pushed == "ok"
    remote_head = subprocess.run(
        ["git", "-C", str(remote), "rev-parse", "main"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    local_head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert remote_head == local_head


def test_registered_repo_keeps_name_as_state_key(tmp_path):
    """Backward compat: a registered repo's state key stays its name (existing known/<name>.txt)."""
    repo = init_repo(tmp_path / "r")
    cfg = Config.empty()
    s = cfg.resolve({"name": "openclaw-config", "path": str(repo)}, str(repo))
    assert s.state_key == "openclaw-config"
