"""Scenario-matrix evals for smart-autocommit.

One source of truth (:mod:`evals.scenarios`) drives both the replayable scoreboard
(``python -m evals.run``, JSONL on stdout) and the pytest suite
(``tests/test_scenarios.py``). Each scenario builds a throwaway git repo, runs the
engine with deterministic offline provider stubs, and asserts on the decision.
"""
