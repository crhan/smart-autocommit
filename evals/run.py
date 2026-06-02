"""Replayable scoreboard: run every scenario, emit one JSON line each, exit non-zero
on any failure. This is the version gate — run it before changing gates, prompts,
or providers.

    uv run python -m evals.run            # all scenarios
    uv run python -m evals.run gate3      # only scenarios whose id/category matches
"""

from __future__ import annotations

import sys

from ._log import log
from .scenarios import ALL_SCENARIOS, run_scenario


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    selector = argv[0] if argv else None
    scenarios = [
        s for s in ALL_SCENARIOS
        if not selector or selector in s.id or selector in s.category
    ]
    passed = 0
    for scenario in scenarios:
        result = run_scenario(scenario)
        passed += result.passed
        log(
            "scenario",
            id=scenario.id,
            category=scenario.category,
            status="PASS" if result.passed else "FAIL",
            failures=result.failures,
            description=scenario.description,
        )
    total = len(scenarios)
    log("summary", passed=passed, total=total, ok=(passed == total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
