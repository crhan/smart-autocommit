"""Chat-style research provider — the no-coding-agent fallback.

Since v0.4.0 the owner default is the batch ``agent`` path; this remains for environments
with no agent installed, and is what ``ResearchProvider.research_batch``'s default impl
loops per-path. It judges from engine-gathered metadata only (never file contents).

The engine cannot assume a tool-running agent like ``pi`` is installed, so this
provider gathers the read-only evidence itself (size, file count, nested-repo /
symlink detection, ``git check-ignore``, a shallow listing) and asks a plain
:class:`TextProvider` to judge ``track`` vs ``ignore``.
"""

from __future__ import annotations

import os

from ..gates import dir_size_and_count
from ..gitcmd import git_rc
from .base import Decision, ResearchProvider, TextProvider, parse_decision


class ChatResearchProvider(ResearchProvider):
    def __init__(self, text: TextProvider):
        self.text = text

    def research(self, repo: str, path: str, *, timeout: int = 120) -> tuple[Decision, str]:
        evidence = gather_evidence(repo, path)
        prompt = (
            f"A git repo has a new top-level path `{path}` that is not in its known "
            "allowlist. Based ONLY on the read-only evidence below, decide whether git "
            "should **track** it (real config/source/docs worth versioning) or **ignore** "
            "it (dependencies, caches, runtime state, nested repos, orphan data).\n\n"
            f"{evidence}\n\n"
            "Give a one-line reason, then a final line that is EXACTLY "
            "`DECISION: track` or `DECISION: ignore`."
        )
        answer = self.text.complete(prompt, timeout=timeout)
        if answer is None:
            return None, "chat research: model unavailable\n\n" + evidence
        return parse_decision(answer), answer + "\n\n--- evidence ---\n" + evidence


def gather_evidence(repo: str, path: str) -> str:
    """Deterministic, read-only facts about ``repo/path`` for the model to judge."""
    abs_path = os.path.join(repo, path.rstrip("/"))
    lines: list[str] = []

    if os.path.islink(abs_path):
        lines.append(f"- type: symlink -> {os.readlink(abs_path)}")
    elif os.path.isdir(abs_path):
        lines.append("- type: directory")
        if os.path.exists(os.path.join(abs_path, ".git")):
            lines.append("- contains a `.git` — this is a NESTED git repo")
        try:
            children = sorted(os.listdir(abs_path))[:25]
            lines.append(f"- children ({len(children)} shown): {', '.join(children) or '(empty)'}")
        except OSError:
            pass
    elif os.path.isfile(abs_path):
        lines.append("- type: file")
    else:
        lines.append("- type: missing/unreadable")

    size, count = dir_size_and_count(abs_path)
    lines.append(f"- size: {size / 1024 / 1024:.2f} MB across {count} files")

    # `git check-ignore` tells us whether the user's .gitignore already covers it.
    ignored = git_rc(repo, "check-ignore", "-q", path.rstrip("/")) == 0
    lines.append(f"- git check-ignore: {'already ignored by .gitignore' if ignored else 'not ignored'}")

    return "Evidence:\n" + "\n".join(lines)


__all__ = ["ChatResearchProvider", "gather_evidence"]
