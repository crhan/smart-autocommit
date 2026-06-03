"""Unit tests for parse_batch_decisions — the batch agent verdict parser.

Robustness matters: a tool-using agent judges many candidates in one free-text
session, so the parser must survive markdown, thinking text, draft blocks, bad JSON,
hallucinated paths, and CJK/space paths — and ALWAYS return paths from the candidate
set (restoring the engine's exact original path).
"""

from __future__ import annotations

from smart_autocommit.providers.base import parse_batch_decisions

CANDIDATES = ["node_modules", "src/api_client", "数据", "my dir"]


def test_fenced_json_verdicts_with_reason():
    text = (
        "Let me investigate...\n"
        "```json\n"
        '{"verdicts": [\n'
        '  {"path": "node_modules", "decision": "ignore", "reason": "npm deps"},\n'
        '  {"path": "src/api_client", "decision": "ignore", "reason": "codegen output"}\n'
        "]}\n"
        "```\n"
    )
    r = parse_batch_decisions(text, CANDIDATES)
    assert r["node_modules"] == ("ignore", "npm deps")
    assert r["src/api_client"] == ("ignore", "codegen output")


def test_hallucinated_path_is_dropped():
    text = (
        '```json\n{"verdicts": ['
        '{"path": "node_modules", "decision": "track"},'
        '{"path": "evil/not-a-candidate", "decision": "track"}'
        "]}\n```"
    )
    r = parse_batch_decisions(text, CANDIDATES)
    assert set(r) == {"node_modules"}  # hallucinated path rejected


def test_omitted_candidates_are_absent():
    text = '```json\n{"verdicts": [{"path": "node_modules", "decision": "ignore"}]}\n```'
    r = parse_batch_decisions(text, CANDIDATES)
    assert set(r) == {"node_modules"}  # the other three → undetermined → engine retries


def test_cjk_and_space_paths_match_candidate():
    text = (
        '```json\n{"verdicts": ['
        '{"path": "数据", "decision": "track"},'
        '{"path": "my dir", "decision": "ignore"}'
        "]}\n```"
    )
    r = parse_batch_decisions(text, CANDIDATES)
    assert r["数据"][0] == "track"
    assert r["my dir"][0] == "ignore"


def test_leading_dotslash_and_trailing_slash_normalised():
    text = '```json\n{"verdicts": [{"path": "./node_modules/", "decision": "ignore"}]}\n```'
    r = parse_batch_decisions(text, CANDIDATES)
    assert r == {"node_modules": ("ignore", "ignore")}  # restored to candidate form


def test_alt_track_ignore_lists_structure():
    text = '```json\n{"track": ["src/api_client"], "ignore": ["node_modules"]}\n```'
    r = parse_batch_decisions(text, CANDIDATES)
    assert r["src/api_client"][0] == "track"
    assert r["node_modules"][0] == "ignore"


def test_bad_json_falls_back_to_per_line():
    text = "I cannot emit JSON but:\nIGNORE node_modules\n- **TRACK** src/api_client\n"
    r = parse_batch_decisions(text, CANDIDATES)
    assert r["node_modules"][0] == "ignore"
    assert r["src/api_client"][0] == "track"


def test_last_valid_fence_wins():
    text = (
        "draft:\n```json\n{\"verdicts\": [{\"path\": \"node_modules\", \"decision\": \"track\"}]}\n```\n"
        "final answer:\n```json\n{\"verdicts\": [{\"path\": \"node_modules\", \"decision\": \"ignore\"}]}\n```"
    )
    r = parse_batch_decisions(text, CANDIDATES)
    assert r["node_modules"][0] == "ignore"


def test_no_verdict_returns_empty():
    assert parse_batch_decisions("nothing parseable here", CANDIDATES) == {}
    assert parse_batch_decisions("", CANDIDATES) == {}
