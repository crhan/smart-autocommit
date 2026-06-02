"""Commit message generation with a three-tier fallback chain.

    LLM(provider)  →  top-path template  →  ``auto: <repo> <timestamp>``

**Gate 5 lives here, structurally.** This module is the ONLY place that assembles
repo changes for an LLM, and it assembles them from ``--stat`` + ``--name-status``
ONLY — filenames and add/del line counts, never the diff body. No provider can ask
for more; secret *contents* can never reach a model or a commit message.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from . import gitcmd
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
    enabled: bool = True,
    language: str = "en",
    prompt_template: str | None = None,
    timeout: int = 45,
) -> tuple[str, str]:
    """Return ``(message, source)``. Always returns a usable message."""
    if enabled:
        msg = _llm_message(repo, provider, language, prompt_template, timeout)
        if msg:
            return msg, SOURCE_LLM
    tmpl = _template_message(repo)
    if tmpl:
        return tmpl, SOURCE_TEMPLATE
    name = _repo_name(repo)
    return f"auto: {name} {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}", SOURCE_AUTO


def _llm_message(
    repo: str,
    provider: TextProvider,
    language: str,
    prompt_template: str | None,
    timeout: int,
) -> str | None:
    stat = gitcmd.staged_stat(repo)
    name_status = "\n".join(f"{c.status}\t{c.path}" for c in gitcmd.staged_changes(repo))
    if not name_status.strip():
        return None
    instruction = prompt_template or _INSTRUCTIONS.get(language, _INSTRUCTIONS["en"])
    prompt = (
        f"{instruction}\n\n"
        f"=== git diff --cached --stat ===\n{stat}\n\n"
        f"=== file change types ===\n{name_status}\n"
    )
    answer = provider.complete(prompt, timeout=timeout)
    if not answer:
        return None
    # First line only; strip stray quoting/backticks; cap length.
    first = answer.splitlines()[0].strip().strip('"').strip("`").strip()
    return first[:200] or None


def _template_message(repo: str) -> str | None:
    """Degraded message from the distinct top-level segments that changed."""
    tops = _changed_tops(gitcmd.staged_changes(repo))
    if not tops:
        return None
    listed = ", ".join(tops[:6])
    if len(tops) > 6:
        listed += ", …"
    return f"auto: update {listed}"


def _changed_tops(changes: Iterable[gitcmd.StagedChange]) -> list[str]:
    seen: dict[str, None] = {}  # preserve first-seen order, dedup
    for change in changes:
        seen.setdefault(gitcmd.top_segment(change.path), None)
    return list(seen)


def _repo_name(repo: str) -> str:
    text = str(repo).rstrip("/")
    return text.rsplit("/", 1)[-1] or text


__all__ = ["build_message", "SOURCE_LLM", "SOURCE_TEMPLATE", "SOURCE_AUTO"]
