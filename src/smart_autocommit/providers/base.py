"""Provider interfaces and no-op fallbacks.

A provider NEVER raises into the engine. Each method catches its own failures and
degrades to ``None`` (text) or ``(None, detail)`` (research), so the engine's
commit path is unaffected by any LLM/network/timeout error.
"""

from __future__ import annotations

import abc
from typing import Literal

Decision = Literal["track", "ignore"] | None


class TextProvider(abc.ABC):
    """Turns a prompt into a single completion string (or ``None`` on any failure)."""

    @abc.abstractmethod
    def complete(self, prompt: str, *, timeout: int = 45) -> str | None: ...


class ResearchProvider(abc.ABC):
    """Investigates an unfamiliar path → ``(decision, detail_text)``.

    ``decision`` is ``"track"``/``"ignore"`` or ``None`` when undetermined.
    ``detail`` is human-readable investigation output recorded to the research log.
    """

    @abc.abstractmethod
    def research(self, repo: str, path: str, *, timeout: int = 120) -> tuple[Decision, str]: ...


class NullTextProvider(TextProvider):
    """Used when no LLM is configured; always degrades."""

    def complete(self, prompt: str, *, timeout: int = 45) -> str | None:
        return None


class NullResearchProvider(ResearchProvider):
    def research(self, repo: str, path: str, *, timeout: int = 120) -> tuple[Decision, str]:
        return None, "no research provider configured"


def parse_decision(text: str) -> Decision:
    """Find a ``DECISION: track|ignore`` line, scanning from the end (last wins)."""
    for line in reversed(text.splitlines()):
        upper = line.strip().upper()
        if upper.startswith("DECISION:"):
            if "TRACK" in upper:
                return "track"
            if "IGNORE" in upper:
                return "ignore"
            return None
    return None


__all__ = [
    "Decision",
    "TextProvider",
    "ResearchProvider",
    "NullTextProvider",
    "NullResearchProvider",
    "parse_decision",
]
