"""Unit tests for parse_decision — the DECISION-line parser shared by every provider.

Regression guard for an empirically-observed failure: a real `pi` run judged a codegen
package `ignore` correctly but emitted `**DECISION: ignore**` (markdown bold), which the
old strict `startswith("DECISION:")` silently missed → undetermined → the path would be
researched on every run forever. The offline stubs use the bare form, so this is the only
place the decorated shapes are pinned.
"""

from __future__ import annotations

import pytest

from smart_autocommit.providers.base import parse_decision


@pytest.mark.parametrize(
    "text, expected",
    [
        # bare form (what the offline stubs and the prompt ask for)
        ("some reasoning\nDECISION: track", "track"),
        ("some reasoning\nDECISION: ignore", "ignore"),
        # markdown bold — the real-pi shape that broke before the fix
        ("reasons\n**DECISION: ignore**", "ignore"),
        ("**DECISION: track**", "track"),
        # other decoration models reach for
        ("- DECISION: ignore", "ignore"),
        ("> DECISION: track", "track"),
        ("DECISION: **ignore**", "ignore"),
        ("  decision: Track  ", "track"),  # case / whitespace insensitive
        # last marker wins (scan from the end)
        ("DECISION: track\nthen reconsidered\nDECISION: ignore", "ignore"),
        # no usable marker → undetermined
        ("no verdict here", None),
        ("DECISION: maybe", None),
        ("", None),
        # must NOT match substrings of other words
        ("the file is tracked and ignored\nno marker", None),
    ],
)
def test_parse_decision(text, expected):
    assert parse_decision(text) == expected
