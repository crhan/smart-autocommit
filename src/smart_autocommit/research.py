"""Unknown-path research (LLM intervention point #2).

When gate 3 excludes an unfamiliar top-level path, we *optionally* ask a research
provider what it is and whether to track/ignore it. The result is recorded as a
**suggestion + warning only** — the engine never auto-edits ``.gitignore`` or the
known-paths file. LLM judgement flip-flops; auto-applying it would pollute history
or silently start tracking junk. A human (or an explicit confirm step) lands it.

This step runs AFTER the commit/push completes, on paths already excluded by gate 3,
so a slow or agent-backed researcher can never block or delay a commit.
"""

from __future__ import annotations

from datetime import datetime

from . import _io, state
from .providers.base import Decision, ResearchProvider


def research_unknown(
    repo: str,
    name: str,
    path: str,
    provider: ResearchProvider,
    *,
    state_key: str | None = None,
    size: int,
    count: int,
    timeout: int = 120,
    dry_run: bool = False,
    skip_on_dry_run: bool = True,
) -> Decision:
    """Investigate one unfamiliar path, append a research-log block, return the suggestion."""
    if dry_run and skip_on_dry_run:
        _io.log(f"[{name}] dry-run: skipping research for '{path}'")
        return None

    now = datetime.now()
    try:
        decision, detail = provider.research(repo, path, timeout=timeout)
    except Exception as exc:  # research must never block or delay a commit
        _io.log(f"[{name}] research failed for '{path}', skipping: {exc}", "warn")
        return None
    record_research_block(name, path, decision, detail, size, count, now, state_key=state_key)
    return decision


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
    return (now - last_dt).total_seconds() < cooldown_days * 86400


__all__ = ["research_unknown", "record_research_block", "warn_unknown", "in_cooldown"]
