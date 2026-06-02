"""Unit tests for the commit-message fallback chain.

Gate 5 is verified structurally here too: the prompt is built from --stat /
--name-status only, so no diff body can reach a provider.
"""

from __future__ import annotations

from pathlib import Path

from smart_autocommit import gitcmd, message
from smart_autocommit.message import SOURCE_AUTO, SOURCE_LLM, SOURCE_TEMPLATE
from smart_autocommit.providers.base import NullTextProvider, TextProvider

from evals.scenarios import commit_all, init_repo, write


class _Stub(TextProvider):
    def __init__(self, reply: str | None):
        self.reply = reply
        self.seen_prompt: str | None = None

    def complete(self, prompt: str, *, timeout: int = 45) -> str | None:
        self.seen_prompt = prompt
        return self.reply


def _repo_with_staged_change(tmp_path: Path) -> Path:
    repo = init_repo(tmp_path / "r")
    write(repo, "README.md", "a\n")
    commit_all(repo)
    write(repo, "README.md", "a\nb\n")
    gitcmd.git(repo, "add", "-u")
    return repo


def test_llm_message_wins(tmp_path):
    repo = _repo_with_staged_change(tmp_path)
    msg, source = message.build_message(repo, _Stub("feat: did a thing"))
    assert source == SOURCE_LLM
    assert msg == "feat: did a thing"


def test_llm_message_first_line_and_stripped(tmp_path):
    repo = _repo_with_staged_change(tmp_path)
    msg, source = message.build_message(repo, _Stub('"quoted title"\nbody line'))
    assert source == SOURCE_LLM
    assert msg == "quoted title"


def test_falls_back_to_template_when_llm_none(tmp_path):
    repo = _repo_with_staged_change(tmp_path)
    msg, source = message.build_message(repo, NullTextProvider())
    assert source == SOURCE_TEMPLATE
    assert "README.md" in msg


def test_disabled_skips_llm(tmp_path):
    repo = _repo_with_staged_change(tmp_path)
    stub = _Stub("should not be used")
    msg, source = message.build_message(repo, stub, enabled=False)
    assert source == SOURCE_TEMPLATE
    assert stub.seen_prompt is None  # provider never called


def test_prompt_only_contains_stat_not_diff_body(tmp_path):
    repo = _repo_with_staged_change(tmp_path)
    stub = _Stub("ok")
    message.build_message(repo, stub)
    # the actual added line content ("b") must never appear in the prompt
    assert "git diff --cached --stat" in stub.seen_prompt
    assert "\nb\n" not in stub.seen_prompt


def test_auto_timestamp_when_no_tops(monkeypatch, tmp_path):
    # No staged changes at all → name_status empty → llm returns None → template None →
    # auto. We simulate by pointing at a repo with nothing staged.
    repo = init_repo(tmp_path / "r")
    write(repo, "README.md", "a\n")
    commit_all(repo)
    msg, source = message.build_message(repo, NullTextProvider())
    assert source == SOURCE_AUTO
    assert msg.startswith("snapshot ")


def test_prefix_and_trailer_provenance(tmp_path):
    repo = _repo_with_staged_change(tmp_path)
    msg, source = message.build_message(
        repo, _Stub("did a thing"), prefix="auto(sac): ", trailer=True
    )
    assert source == SOURCE_LLM
    assert msg.startswith("auto(sac): did a thing")  # prefix on the subject line
    lines = msg.splitlines()
    assert lines[0] == "auto(sac): did a thing"
    assert lines[1] == ""  # blank line before the trailer (git trailer convention)
    assert lines[2].startswith("Auto-committed-by: smart-autocommit v")


def test_prefix_applies_to_template_too(tmp_path):
    repo = _repo_with_staged_change(tmp_path)
    msg, source = message.build_message(repo, NullTextProvider(), prefix="auto(sac): ")
    assert source == SOURCE_TEMPLATE
    assert msg.startswith("auto(sac): update ")  # no double "auto:" in the core
