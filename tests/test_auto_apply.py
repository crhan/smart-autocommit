"""End-to-end: an auto-applied research verdict takes effect on the NEXT run.

Drives the real engine twice over one repo+state to prove the "applied → next run"
contract: a `track` path is excluded this round but committed next round; an `ignore`
path is denylisted and never re-committed. auto_apply is opt-in (default off).
"""

from __future__ import annotations

from smart_autocommit import gates, state
from smart_autocommit.engine import process_repo

from evals.scenarios import _agent_batch_stub, build_settings, commit_all, init_repo, write


def _settings(repo, name, inner_json):
    return build_settings(
        repo, name, research_enabled=True, research_auto_apply=True,
        research_provider=_agent_batch_stub(inner_json),
    )


def test_auto_apply_track_takes_effect_next_run(tmp_path, monkeypatch):
    monkeypatch.setenv("SMART_AUTOCOMMIT_STATE", str(tmp_path / "state"))
    repo = init_repo(tmp_path / "repo")
    write(repo, "README.md", "hi\n")
    commit_all(repo)
    write(repo, "README.md", "hi\nmore\n")  # a tracked change so round 1 commits
    write(repo, "mylib/core.py", "def f():\n    return 1\n")
    settings = _settings(repo, "aae2e", '{"verdicts":[{"path":"mylib","decision":"track"}]}')

    # Round 1: mylib is unknown → excluded from THIS commit, but auto-added to known.
    r1 = process_repo(settings, dry_run=False)
    assert r1.committed and "mylib" not in r1.staged_tops
    assert gates.covered_by_known("mylib", state.load_known_paths("aae2e"))

    # Round 2: mylib is now known → its still-untracked files get committed.
    r2 = process_repo(settings, dry_run=False)
    assert "mylib" in r2.staged_tops


def test_auto_apply_ignore_takes_effect_next_run(tmp_path, monkeypatch):
    monkeypatch.setenv("SMART_AUTOCOMMIT_STATE", str(tmp_path / "state"))
    repo = init_repo(tmp_path / "repo")
    write(repo, "README.md", "hi\n")
    commit_all(repo)
    write(repo, "README.md", "hi\nmore\n")
    write(repo, "junk/x.bin", "x\n")
    settings = _settings(repo, "aae2ei", '{"verdicts":[{"path":"junk","decision":"ignore"}]}')

    # Round 1: junk is unknown → excluded, auto-added to the denylist.
    r1 = process_repo(settings, dry_run=False)
    assert "junk" in state.load_auto_denylist("aae2ei")

    # Round 2: junk now hits gate 1 (denylist) — skipped, not re-researched into known.
    r2 = process_repo(settings, dry_run=False)
    assert any("junk" in e for e in r2.skipped.get("denylist", []))
    assert not gates.covered_by_known("junk", state.load_known_paths("aae2ei") or set())


def test_auto_apply_off_by_default_does_not_apply(tmp_path, monkeypatch):
    monkeypatch.setenv("SMART_AUTOCOMMIT_STATE", str(tmp_path / "state"))
    repo = init_repo(tmp_path / "repo")
    write(repo, "README.md", "hi\n")
    commit_all(repo)
    write(repo, "README.md", "hi\nmore\n")
    write(repo, "mylib/core.py", "x\n")
    # research on, but auto_apply NOT set → verdict is advisory only.
    settings = build_settings(
        repo, "aaoff", research_enabled=True,
        research_provider=_agent_batch_stub('{"verdicts":[{"path":"mylib","decision":"track"}]}'),
    )
    process_repo(settings, dry_run=False)
    assert not gates.covered_by_known("mylib", state.load_known_paths("aaoff") or set())


def test_auto_apply_writes_audit_trail(tmp_path, monkeypatch):
    monkeypatch.setenv("SMART_AUTOCOMMIT_STATE", str(tmp_path / "state"))
    repo = init_repo(tmp_path / "repo")
    write(repo, "README.md", "hi\n")
    commit_all(repo)
    write(repo, "README.md", "hi\nmore\n")
    write(repo, "mylib/core.py", "x\n")
    settings = _settings(repo, "aaaudit", '{"verdicts":[{"path":"mylib","decision":"track"}]}')
    process_repo(settings, dry_run=False)
    audit = state.audit_file("aaaudit")
    assert audit.exists()
    text = audit.read_text()
    assert "mylib" in text and "track" in text  # the applied change is auditable


def test_dedupe_prefixes_collapses_to_minimal_cover():
    from smart_autocommit.engine import _dedupe_prefixes

    assert _dedupe_prefixes({"src", "src/python", "src/go"}) == {"src"}  # shallower subsumes
    assert _dedupe_prefixes({"src", "docs", "lib"}) == {"src", "docs", "lib"}  # unrelated kept
    assert _dedupe_prefixes({"src", "srcnew"}) == {"src", "srcnew"}  # boundary respected
    assert _dedupe_prefixes({"a/b", "a/b/c", "a/bc"}) == {"a/b", "a/bc"}  # mixed
