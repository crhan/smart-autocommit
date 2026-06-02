"""Run the whole scenario matrix as parametrized pytest cases.

The scenarios live in :mod:`evals.scenarios` (one source of truth, shared with the
``python -m evals.run`` scoreboard). Each spawns real git subprocesses.
"""

from __future__ import annotations

import pytest

from evals.scenarios import ALL_SCENARIOS, run_scenario


@pytest.mark.slow
@pytest.mark.parametrize("scenario", ALL_SCENARIOS, ids=[s.id for s in ALL_SCENARIOS])
def test_scenario(scenario):
    result = run_scenario(scenario)
    assert result.passed, "\n".join(result.failures) + f"\n\nresult: {result.result_summary}"
