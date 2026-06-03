"""Unit tests for the deterministic gates (no real LLM, no commits)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from smart_autocommit import gates
from smart_autocommit.gates import (
    GATE_DENYLIST,
    GATE_NESTED,
    GATE_OVERSIZED,
    GATE_UNKNOWN,
    STAGE,
    GateConfig,
    covered_by_known,
)
from smart_autocommit.gitcmd import StagedChange


def _mkrepo(tmp_path: Path) -> Path:
    repo = tmp_path / "r"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    return repo


def test_dir_size_and_count_file(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("hello")
    assert gates.dir_size_and_count(f) == (5, 1)


def test_dir_size_and_count_dir_skips_git(tmp_path):
    d = tmp_path / "d"
    (d / ".git").mkdir(parents=True)
    (d / ".git" / "junk").write_text("x" * 100)
    (d / "real.txt").write_text("abc")
    size, count = gates.dir_size_and_count(d)
    assert count == 1 and size == 3  # .git contents excluded


def test_gate2_nested_repo(tmp_path):
    repo = _mkrepo(tmp_path)
    nested = repo / "vendored"
    nested.mkdir()
    subprocess.run(["git", "-C", str(nested), "init", "-q"], check=True)
    d = gates.classify_entry(repo, "vendored/", {"vendored"}, GateConfig())
    assert d.action != STAGE and d.gate == GATE_NESTED


def test_gate3_unknown_top(tmp_path):
    repo = _mkrepo(tmp_path)
    (repo / "newdir").mkdir()
    (repo / "newdir" / "x").write_text("1")
    d = gates.classify_entry(repo, "newdir/", set(), GateConfig())
    assert d.gate == GATE_UNKNOWN


@pytest.mark.parametrize(
    "entry, known, expected",
    [
        # legacy top-level set (no trailing slash) — must behave exactly as before
        ("src/main.py", {"src"}, True),
        ("src", {"src"}, True),
        ("srcnew/x", {"src"}, False),       # directory boundary: src must NOT cover srcnew
        ("src-new/x", {"src"}, False),
        ("tools/x", {"src", "docs"}, False),
        ("x.py", set(), False),             # empty known covers nothing
        # multi-level prefixes (auto-applied verdicts, the new capability)
        ("docs/zh/guide.md", {"docs/zh"}, True),
        ("docs/en/guide.md", {"docs/zh"}, False),   # sibling sub-dir not covered
        ("a/b/c", {"a/b"}, True),
        ("a/bc", {"a/b"}, False),            # boundary again, one level deeper
        ("a/b", {"a/b/c"}, False),           # parent NOT covered by a deeper prefix
        # trailing-slash normalisation on both sides
        ("src/", {"src"}, True),
        ("docs/zh/x", {"docs/zh/"}, True),
        # non-ASCII and spaces survive verbatim
        ("文档/中文.md", {"文档"}, True),
        ("文档2/x", {"文档"}, False),
        ("my dir/file.txt", {"my dir"}, True),
    ],
)
def test_covered_by_known(entry, known, expected):
    assert covered_by_known(entry, known) is expected


def test_gate3_subpath_prefix_known(tmp_path):
    # A multi-level prefix approves a sub-path without trusting its whole top.
    repo = _mkrepo(tmp_path)
    (repo / "docs" / "zh").mkdir(parents=True)
    (repo / "docs" / "zh" / "g.md").write_text("x")
    (repo / "docs" / "en").mkdir(parents=True)
    (repo / "docs" / "en" / "g.md").write_text("x")
    known = {"docs/zh"}
    assert gates.classify_entry(repo, "docs/zh/g.md", known, GateConfig()).action == STAGE
    assert gates.classify_entry(repo, "docs/en/g.md", known, GateConfig()).gate == GATE_UNKNOWN


def test_gate4_oversized_by_count(tmp_path):
    repo = _mkrepo(tmp_path)
    big = repo / "cache"
    big.mkdir()
    for i in range(10):
        (big / f"f{i}").write_text("x")
    d = gates.classify_entry(repo, "cache/", {"cache"}, GateConfig(max_dir_files=5))
    assert d.gate == GATE_OVERSIZED and d.count == 10


def test_gate4_passes_within_limits(tmp_path):
    repo = _mkrepo(tmp_path)
    (repo / "src").mkdir()
    (repo / "src" / "a.py").write_text("x")
    d = gates.classify_entry(repo, "src/a.py", {"src"}, GateConfig())
    assert d.action == STAGE


def test_gate1_denylist_precedes_others(tmp_path):
    repo = _mkrepo(tmp_path)
    (repo / "build.log").write_text("noise")
    # Even though the top is unknown, denylist fires first (gate ordering).
    d = gates.classify_entry(repo, "build.log", set(), GateConfig(denylist=("*.log",)))
    assert d.gate == GATE_DENYLIST


def test_gate6_bulk_delete():
    changes = [StagedChange("D", f"f{i}") for i in range(5)] + [StagedChange("M", "keep")]
    assert gates.gate_bulk_delete(changes, max_deletes=3) == 5
    assert gates.gate_bulk_delete(changes, max_deletes=10) is None


def test_gate5_scan_sensitive_only_new():
    changes = [
        StagedChange("A", "secrets/server.pem"),  # new secret → flagged
        StagedChange("A", "id_rsa"),  # new secret → flagged
        StagedChange("A", "src/main.py"),  # new but not sensitive
        StagedChange("M", "config/app.env"),  # modified tracked secret → NOT flagged (noise)
        StagedChange("D", "old.key"),  # deletions not flagged
    ]
    hits = gates.scan_sensitive(changes)
    assert "secrets/server.pem" in hits
    assert "id_rsa" in hits
    assert "src/main.py" not in hits
    assert "config/app.env" not in hits  # only newly-added sensitive files warn
    assert "old.key" not in hits
