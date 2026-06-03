"""Unknown-path research (LLM intervention point #2).

When gate 3 excludes an unfamiliar path, the engine asks a research provider what it is
and whether to track/ignore it (in one batch call — see ``engine._research_unknowns``).
The verdict is recorded as a suggestion in the research log. By default it is **advisory
only**; with ``research.auto_apply`` (opt-in) a confirmed verdict also updates the
engine's own rules (track → known-paths, ignore → an auto-denylist) — but never the
managed repo's ``.gitignore``, and a path with sensitive-looking files is held for human
review.

This step runs AFTER the commit/push completes, on paths already excluded by gate 3, so a
slow or agent-backed researcher can never block or delay a commit.
"""

from __future__ import annotations

from datetime import datetime

from . import _io, state
from .providers.base import Decision


def record_research_block(
    name: str,
    path: str,
    decision: Decision,
    detail: str,
    size: int,
    count: int,
    when: datetime,
    *,
    state_key: str | None = None,
):
    """Append one markdown research block (suggestion + truncated detail) and log it.

    Shared by the single-path :func:`research_unknown` and the engine's batch path, so
    both write an identical, auditable record. Returns the log file path.
    """
    suggestion = {"track": "**track**", "ignore": "**ignore**"}.get(decision, "**undetermined**")
    block = (
        f"\n## {when.strftime('%Y-%m-%d %H:%M:%S')}  unknown path: `{path}`\n"
        f"- size: {size / 1024 / 1024:.2f} MB / {count} files\n"
        f"- suggestion: {suggestion}\n"
        "<details><summary>research detail</summary>\n\n```\n"
        f"{detail[:4000]}\n"
        "```\n</details>\n"
    )
    log_path = state.append_research(state_key or name, block, when)
    # Routine by-design exclusion → info (the suggestion is recorded to the research
    # log file for audit; sac never edits rules itself). Not a stop-the-world signal.
    _io.log(
        f"[{name}] gate 3: unknown path '{path}' ({size / 1024 / 1024:.1f} MB / {count} files) "
        f"→ excluded this round; research suggests {suggestion.strip('*')}; logged to {log_path}"
    )
    return log_path


def warn_unknown(name: str, path: str, size: int, count: int) -> None:
    """Gate-3 note when research is disabled — surfaces the excluded path at info level."""
    _io.log(
        f"[{name}] gate 3: unknown path '{path}' "
        f"({size / 1024 / 1024:.1f} MB / {count} files) → excluded this round (research off)"
    )


def in_cooldown(prior: dict, cooldown_days: int, now: datetime) -> bool:
    """True if a prior research record is recent enough to skip re-researching.

    ``cooldown_days <= 0`` disables the cooldown (always re-research).
    """
    if cooldown_days <= 0:
        return False
    last = prior.get("last")
    if not last:
        return False
    try:
        last_dt = datetime.fromisoformat(last)
    except (ValueError, TypeError):
        return False
    # Records written before timestamps carried a zone are naive; `now` is aware.
    # Normalise both to local-aware so the subtraction never throws on a naive/aware
    # mix — an old naive `last` is simply read back as local time.
    if now.tzinfo is None:
        now = now.astimezone()
    if last_dt.tzinfo is None:
        last_dt = last_dt.astimezone()
    return (now - last_dt).total_seconds() < cooldown_days * 86400


__all__ = ["record_research_block", "warn_unknown", "in_cooldown"]
