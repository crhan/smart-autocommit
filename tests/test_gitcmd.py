"""Unit tests for the git wrapper's pure helpers."""

from __future__ import annotations

from types import SimpleNamespace

from smart_autocommit import gitcmd
from smart_autocommit.gitcmd import PUSH_DIVERGED, PUSH_OK, PUSH_REJECTED, PUSH_UNREACHABLE


def test_top_segment():
    assert gitcmd.top_segment("a/b/c") == "a"
    assert gitcmd.top_segment("file.json") == "file.json"
    assert gitcmd.top_segment("dir/") == "dir"
    assert gitcmd.top_segment(" spaced/x ") == "spaced"
    assert gitcmd.top_segment("中文目录/文件.txt") == "中文目录"


def test_classify_push_ok():
    assert gitcmd.classify_push(0, "") == PUSH_OK


def test_classify_push_diverged():
    # true non-fast-forward — a pull/merge resolves it
    for msg in [
        "! [rejected]        main -> main (non-fast-forward)",
        "! [rejected]        main -> main (fetch first)",
    ]:
        assert gitcmd.classify_push(1, msg) == PUSH_DIVERGED


def test_classify_push_rejected_is_not_diverged():
    # server-side rejection — pulling won't help, so it must NOT be PUSH_DIVERGED
    for msg in [
        " ! [remote rejected] main -> main (pre-receive hook declined)",
        "remote: error: GH006: Protected branch update failed",
    ]:
        assert gitcmd.classify_push(1, msg) == PUSH_REJECTED


def test_classify_push_unreachable():
    assert gitcmd.classify_push(128, "Could not resolve host: example.com") == PUSH_UNREACHABLE
    assert gitcmd.classify_push(1, "Connection timed out") == PUSH_UNREACHABLE


def test_push_tolerates_non_utf8_stderr(monkeypatch, tmp_path):
    def fake_run(*args, **kwargs):
        return SimpleNamespace(returncode=128, stderr=b"remote: \xffbad output\n")

    monkeypatch.setattr(gitcmd.subprocess, "run", fake_run)

    outcome, stderr = gitcmd.push(tmp_path, "origin", "main")

    assert outcome == PUSH_UNREACHABLE
    assert "bad output" in stderr


def test_parse_host():
    cases = {
        "ssh://git@git.crhan.com:2222/ruohan.chen/home-ubuntu-config.git": "git.crhan.com",
        "git@github.com:user/repo.git": "github.com",
        "https://gitlab.com/group/proj.git": "gitlab.com",
        "git://example.org/x": "example.org",
        "https://user:tok@host.example:8443/p": "host.example",
        "/srv/local/repo.git": None,  # local path
        "": None,
    }
    for url, host in cases.items():
        assert gitcmd.parse_host(url) == host, url
