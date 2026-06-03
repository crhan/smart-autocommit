"""Provider interfaces and no-op fallbacks.

A provider NEVER raises into the engine. Each method catches its own failures and
degrades to ``None`` (text) or ``(None, detail)`` (research), so the engine's
commit path is unaffected by any LLM/network/timeout error.
"""

from __future__ import annotations

import abc
import json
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

    def research_batch(
        self, repo: str, paths: list[str], *, timeout: int = 120
    ) -> dict[str, tuple[Decision, str]]:
        """Investigate several unfamiliar paths at once → ``{path: (decision, detail)}``.

        Default implementation loops the single-path :meth:`research`. A tool-using
        agent overrides this to judge ALL candidates in ONE session, deciding for
        itself how deep to look at each (the harness does the work, not a hard-coded
        procedure). A path the provider cannot decide is returned with decision
        ``None`` *or* omitted entirely — the engine treats both as undetermined and
        retries it next run, so a partial / failed batch never blocks anything.
        """
        return {p: self.research(repo, p, timeout=timeout) for p in paths}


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


# Per-line fallback for a batch verdict when no JSON block parses: `TRACK <path>` /
# `IGNORE <path>`, tolerating markdown/list decoration and quotes around either part.
_BATCH_LINE_RE = re.compile(
    r"""(?ix)^\W*(TRACK|IGNORE)\b\W+["'`]?(\.?/)?(?P<path>.+?)/?["'`]?\s*$"""
)
# Fenced code block body (``` or ```json), used to locate the JSON verdict block.
_FENCE_RE = re.compile(r"```(?:json)?\s*\n?(.*?)```", re.DOTALL)


def _norm_path(p: str) -> str:
    """Normalise to candidate form: strip quotes, leading ``./``, trailing ``/``, space."""
    p = str(p).strip().strip("\"'`")
    if p.startswith("./"):
        p = p[2:]
    return p.rstrip("/").strip()


def parse_batch_decisions(
    text: str, candidates: list[str] | set[str]
) -> dict[str, tuple[Decision, str]]:
    """Extract ``{candidate_path: (decision, reason)}`` from a batch agent's free output.

    Primary path: the last fenced ``json`` block holding ``{"verdicts": [{"path",
    "decision", "reason"}]}`` (also tolerates ``{"track": [...], "ignore": [...]}``).
    Fallback when no JSON parses: scan lines for ``TRACK <path>`` / ``IGNORE <path>``.

    A returned path is ALWAYS one of ``candidates`` (matched after normalising both
    sides) — a verdict for any other path is dropped. This both rejects model
    hallucination and restores the engine's exact original path (so CJK / spaces /
    decoration in the model's echo can't corrupt it). First verdict per path wins.
    """
    norm_to_orig: dict[str, str] = {_norm_path(c): c for c in candidates}
    result: dict[str, tuple[Decision, str]] = {}

    def accept(raw_path: object, decision: object, reason: str = "") -> None:
        orig = norm_to_orig.get(_norm_path(str(raw_path)))
        if orig is None or orig in result:
            return
        d = str(decision).strip().lower()
        if d in ("track", "ignore"):
            result[orig] = (d, reason.strip() or d)

    # Primary: last valid fenced JSON (a small model often writes a draft block first).
    for body in reversed(_FENCE_RE.findall(text)):
        try:
            data = json.loads(body)
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        verdicts = data.get("verdicts")
        if isinstance(verdicts, list):
            for v in verdicts:
                if isinstance(v, dict):
                    accept(v.get("path", ""), v.get("decision", ""), str(v.get("reason", "")))
        else:  # tolerate {"track": [...], "ignore": [...]}
            for d in ("track", "ignore"):
                for p in data.get(d, []) or []:
                    accept(p, d)
        if result:
            break

    # Fallback: per-line scan only if no JSON produced anything.
    if not result:
        for line in text.splitlines():
            m = _BATCH_LINE_RE.match(line)
            if m:
                accept(m.group("path"), m.group(1))

    return result


__all__ = [
    "Decision",
    "TextProvider",
    "ResearchProvider",
    "NullTextProvider",
    "NullResearchProvider",
    "parse_decision",
    "parse_batch_decisions",
]
