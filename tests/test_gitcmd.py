"""Unit tests for the git wrapper's pure helpers."""

from __future__ import annotations

from smart_autocommit import gitcmd
from smart_autocommit.gitcmd import PUSH_DIVERGED, PUSH_OK, PUSH_UNREACHABLE


def test_top_segment():
    assert gitcmd.top_segment("a/b/c") == "a"
    assert gitcmd.top_segment("file.json") == "file.json"
    assert gitcmd.top_segment("dir/") == "dir"
    assert gitcmd.top_segment(" spaced/x ") == "spaced"
    assert gitcmd.top_segment("中文目录/文件.txt") == "中文目录"


def test_classify_push_ok():
    assert gitcmd.classify_push(0, "") == PUSH_OK


def test_classify_push_diverged():
    for msg in ["! [rejected] main -> main (non-fast-forward)", "fetch first", "Updates were rejected"]:
        assert gitcmd.classify_push(1, msg) == PUSH_DIVERGED


def test_classify_push_unreachable():
    assert gitcmd.classify_push(128, "Could not resolve host: example.com") == PUSH_UNREACHABLE
    assert gitcmd.classify_push(1, "Connection timed out") == PUSH_UNREACHABLE
