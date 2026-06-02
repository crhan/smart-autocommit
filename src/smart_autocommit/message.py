"""Commit message generation with a three-tier fallback chain.

    LLM(provider)  →  top-path template  →  ``auto: <repo> <timestamp>``

**Gate 5 lives here, structurally.** This module is the ONLY place that assembles
repo changes for an LLM, and it assembles them from ``--stat`` + ``--name-status``
ONLY — filenames and add/del line counts, never the diff body. No provider can ask
for more; secret *contents* can never reach a model or a commit message.

The provider call is wrapped so that even a provider that violates the
never-raise contract degrades to the template tier — the LLM can never block a commit.
"""

from __future__ import annotations

import socket
from collections.abc import Iterable
from datetime import datetime

from . import __version__, _io, gitcmd
from .gitcmd import StagedChange
from .providers.base import TextProvider

SOURCE_LLM = "llm"
SOURCE_TEMPLATE = "template"
SOURCE_AUTO = "auto"

_INSTRUCTIONS = {
    "en": (
        "Below is the staged-change summary of a git repo (filenames and add/del line "
        "counts only — no diff body). Write a single concise English commit message "
        "saying what this change does. No explanation, no quotes, no prefix."
    ),
    "zh": (
        "下面是一个 git 仓库的暂存区变更摘要(只有文件名和增删行数,没有正文)。"
        "请用一行简洁的中文写 commit message,说清这次「做了什么」,不要解释、不要引号、不要前缀。"
    ),
}


def build_message(
    repo: str,
    provider: TextProvider,
    *,
    changes: list[StagedChange] | None = None,
    stat: str | None = None,
    enabled: bool = True,
    language: str = "en",
    prompt_template: str | None = None,
    timeout: int = 45,
    prefix: str = "",
    trailer: bool = False,
) -> tuple[str, str]:
    """Return ``(message, source)``. Always returns a usable message.

    ``changes``/``stat`` let the caller scope the message to an approved subset and
    avoid re-reading git; if omitted they are read from the repo's full staged set.
    ``prefix`` is prepended to the subject and ``trailer`` appends an
    ``Auto-committed-by:`` provenance line, so an autocommit is distinguishable from
    a human commit.
    """
    if changes is None:
        changes = gitcmd.staged_changes(repo)
    if stat is None:
        stat = gitcmd.staged_stat(repo)

    core, source = _core_message(repo, provider, changes, stat, enabled, language,
                                 prompt_template, timeout)
    subject = f"{prefix}{core}"
    if trailer:
        return f"{subject}\n\n{_trailer_line()}", source
    return subject, source


def _core_message(repo, provider, changes, stat, enabled, language, prompt_template, timeout):
    if enabled:
        msg = _llm_message(provider, changes, stat, language, prompt_template, timeout)
        if msg:
            return msg, SOURCE_LLM
    tmpl = _template_message(changes)
    if tmpl:
        return tmpl, SOURCE_TEMPLATE
    return f"snapshot {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}", SOURCE_AUTO


def _trailer_line() -> str:
    return f"Auto-committed-by: smart-autocommit v{__version__} ({socket.gethostname()})"


def _llm_message(
    provider: TextProvider,
    changes: list[StagedChange],
    stat: str,
    language: str,
    prompt_template: str | None,
    timeout: int,
) -> str | None:
    name_status = "\n".join(f"{c.status}\t{c.path}" for c in changes)
    if not name_status.strip():
        return None
    instruction = prompt_template or _INSTRUCTIONS.get(language, _INSTRUCTIONS["en"])
    prompt = (
        f"{instruction}\n\n"
        f"=== git diff --cached --stat ===\n{stat}\n\n"
        f"=== file change types ===\n{name_status}\n"
    )
    try:
        answer = provider.complete(prompt, timeout=timeout)
    except Exception as exc:  # invariant: an LLM error must never block a commit
        _io.log(f"message provider raised, degrading to template: {exc}", "warn")
        return None
    if not answer:
        return None
    # First line only; strip stray quoting/backticks; cap length.
    first = answer.splitlines()[0].strip().strip('"').strip("`").strip()
    return first[:200] or None


def _template_message(changes: list[StagedChange]) -> str | None:
    """Degraded message from the distinct top-level segments that changed."""
    tops = _changed_tops(changes)
    if not tops:
        return None
    listed = ", ".join(tops[:6])
    if len(tops) > 6:
        listed += ", …"
    return f"update {listed}"


def _changed_tops(changes: Iterable[StagedChange]) -> list[str]:
    seen: dict[str, None] = {}  # preserve first-seen order, dedup
    for change in changes:
        seen.setdefault(gitcmd.top_segment(change.path), None)
    return list(seen)


__all__ = ["build_message", "SOURCE_LLM", "SOURCE_TEMPLATE", "SOURCE_AUTO"]
