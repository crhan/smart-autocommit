"""Provider interfaces and no-op fallbacks.

A provider NEVER raises into the engine. Each method catches its own failures and
degrades to ``None`` (text) or ``(None, detail)`` (research), so the engine's
commit path is unaffected by any LLM/network/timeout error.
"""

from __future__ import annotations

import abc
import re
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


# Match a `DECISION: track|ignore` marker anywhere in a line, tolerating the markdown
# / list decoration real models wrap it in (`**DECISION: ignore**`, `- DECISION: track`,
# `> DECISION: ignore`). The trailing `\b` stops `ignored`/`tracked` from matching.
_DECISION_RE = re.compile(r"DECISION:\s*\**\s*(TRACK|IGNORE)\b", re.IGNORECASE)


def parse_decision(text: str) -> Decision:
    """Find a ``DECISION: track|ignore`` marker, scanning from the end (last wins).

    Tolerant of decoration around the marker: real models don't always obey the
    "a final line that is EXACTLY `DECISION: …`" instruction and emit it bold or
    bulleted, which a strict ``startswith`` would silently miss (→ undetermined →
    a path researched forever). The offline stubs use the bare form, so the
    deterministic tests still exercise the same path.
    """
    for line in reversed(text.splitlines()):
        m = _DECISION_RE.search(line)
        if m:
            return "track" if m.group(1).upper() == "TRACK" else "ignore"
    return None


__all__ = [
    "Decision",
    "TextProvider",
    "ResearchProvider",
    "NullTextProvider",
    "NullResearchProvider",
    "parse_decision",
]
