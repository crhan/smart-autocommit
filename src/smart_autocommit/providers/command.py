"""Subprocess-backed providers: Aliyun ``bl``, a generic command, and a pi agent.

These let the owner reuse an already-authenticated local CLI (``bl auth status``)
without the engine managing any API key, while open-source users can point a
generic ``command`` provider at anything that reads a prompt and prints an answer.
"""

from __future__ import annotations

import json
import os
import subprocess

from .. import _io
from .base import Decision, ResearchProvider, TextProvider, parse_batch_decisions, parse_decision
from .research_chat import gather_evidence


class BailianTextProvider(TextProvider):
    """Aliyun Model Studio (``bl``) chat CLI. Reuses global ``bl`` auth."""

    def __init__(self, model: str, command: list[str] | None = None):
        self.model = model
        self.command = command or ["bl"]

    def complete(self, prompt: str, *, timeout: int = 45) -> str | None:
        try:
            proc = subprocess.run(
                [*self.command, "text", "chat", "--model", self.model,
                 "--message", prompt, "--output", "json"],
                capture_output=True,
                text=True,
                timeout=timeout,
                stdin=subprocess.DEVNULL,
            )
            if proc.returncode != 0:
                _io.log(f"bl rc={proc.returncode}: {proc.stderr.strip()[:200]}", "warn")
                return None
            data = json.loads(proc.stdout)
            content = data["choices"][0]["message"]["content"].strip()
            return content or None
        except FileNotFoundError:
            _io.log("bl not found on PATH, degrading message generation", "warn")
            return None
        except Exception as exc:  # timeout, JSON error, shape mismatch — all degrade
            _io.log(f"bl message generation failed: {exc}", "warn")
            return None


class CommandTextProvider(TextProvider):
    """Any argv that turns a prompt into text.

    ``{prompt}`` / ``{model}`` placeholders in ``command`` are substituted; if no
    ``{prompt}`` placeholder is present the prompt is piped on stdin. stdout (its
    first non-empty block) is the completion.
    """

    def __init__(self, command: list[str], model: str | None = None):
        self.command = command
        self.model = model

    def complete(self, prompt: str, *, timeout: int = 45) -> str | None:
        try:
            # Build argv inside the try so a malformed command token (non-string,
            # null) degrades to None rather than raising into the engine.
            argv: list[str] = []
            has_prompt_placeholder = False
            for token in self.command:
                token = str(token)
                if "{prompt}" in token:
                    has_prompt_placeholder = True
                argv.append(token.replace("{prompt}", prompt).replace("{model}", self.model or ""))
            # `input=` and `stdin=` are mutually exclusive in subprocess.run.
            run_kwargs: dict = {"capture_output": True, "text": True, "timeout": timeout}
            if has_prompt_placeholder:
                run_kwargs["stdin"] = subprocess.DEVNULL
            else:
                run_kwargs["input"] = prompt
            proc = subprocess.run(argv, **run_kwargs)
            if proc.returncode != 0:
                _io.log(f"command provider rc={proc.returncode}: {proc.stderr.strip()[:200]}", "warn")
                return None
            return (proc.stdout or "").strip() or None
        except FileNotFoundError:
            _io.log(f"command provider not found: {argv[0]}", "warn")
            return None
        except Exception as exc:
            _io.log(f"command provider failed: {exc}", "warn")
            return None


class AgentResearchProvider(ResearchProvider):
    """A pi-compatible coding agent that investigates a path with read-only tools.

    The toolset is read-only by default (``read,grep,find,ls`` — **no** ``bash``): an
    unattended timer must never be able to spawn an agent with shell write access. The
    deterministic facts a shell would otherwise gather (size, file count, nested-repo /
    symlink detection, ``git check-ignore``) are computed by the engine and handed to
    the agent in the prompt, so dropping ``bash`` costs no signal — the agent only reads
    files / lists the tree to judge track vs ignore.

    Hard-won contract:
      * ``stdin=DEVNULL`` — pi's ``-p`` (print) mode deadlocks waiting for piped
        stdin EOF otherwise;
      * the prompt forces a final ``DECISION: track|ignore`` line we parse back.

    Per AGENTS.md this provider is the documented exception to the stat-only rule (it
    can read file *contents*); the default ``chat`` researcher is not.
    """

    def __init__(self, command: list[str], model: str, tools: str = "read,grep,find,ls"):
        self.command = command
        self.model = model
        self.tools = tools

    def research(self, repo: str, path: str, *, timeout: int = 120) -> tuple[Decision, str]:
        prompt = _research_prompt(repo, path, gather_evidence(repo, path))
        try:
            proc = subprocess.run(
                [*self.command, "-p", prompt, "--model", self.model,
                 "--thinking", "off", "--tools", self.tools, "--no-session"],
                cwd=repo,
                capture_output=True,
                text=True,
                timeout=timeout,
                stdin=subprocess.DEVNULL,  # pi print mode hangs waiting for stdin EOF
                env={**os.environ, "PI_SKIP_VERSION_CHECK": "1", "PI_TELEMETRY": "0"},
            )
            detail = (proc.stdout or "")
            if proc.stderr.strip():
                detail += "\n[stderr] " + proc.stderr
            return parse_decision(detail), detail
        except FileNotFoundError:
            return None, f"agent command not found: {self.command[0]} (research skipped)"
        except Exception as exc:
            return None, f"agent research failed/timed out: {exc}"

    def research_batch(
        self, repo: str, paths: list[str], *, timeout: int = 120
    ) -> dict[str, tuple[Decision, str]]:
        """Judge ALL candidates in ONE pi session — the agent decides how deep to look
        at each path itself (no hard-coded per-file procedure). Returns only the paths
        it decided; omitted/undetermined ones are retried next run. Any failure (pi
        missing, timeout, unparseable output) → ``{}`` → all retried. Never raises."""
        if not paths:
            return {}
        evidence = {p: gather_evidence(repo, p) for p in paths}
        prompt = _batch_research_prompt(repo, paths, evidence)
        # One session for many candidates needs more wall-clock as the list grows;
        # cap it so a stuck agent can't run forever (this is all post-commit anyway).
        effective = min(max(timeout, 60 + 30 * len(paths)), 600)
        try:
            proc = subprocess.run(
                [*self.command, "-p", prompt, "--model", self.model,
                 "--thinking", "off", "--tools", self.tools, "--no-session"],
                cwd=repo,
                capture_output=True,
                text=True,
                timeout=effective,
                stdin=subprocess.DEVNULL,  # pi print mode hangs waiting for stdin EOF
                env={**os.environ, "PI_SKIP_VERSION_CHECK": "1", "PI_TELEMETRY": "0"},
            )
            raw = proc.stdout or ""
            if proc.stderr.strip():
                raw += "\n[stderr] " + proc.stderr
        except FileNotFoundError:
            _io.log(f"agent not found: {self.command[0]}, batch research skipped", "warn")
            return {}
        except Exception as exc:  # timeout etc. — degrade, never raise into the engine
            _io.log(f"agent batch research failed/timed out: {exc}", "warn")
            return {}
        verdicts = parse_batch_decisions(raw, paths)
        tail = raw.strip()[-1500:]
        out: dict[str, tuple[Decision, str]] = {}
        for path, (decision, reason) in verdicts.items():
            detail = f"agent verdict: {decision} — {reason}\n\n--- batch session (tail) ---\n{tail}"
            out[path] = (decision, detail)
        return out


def _batch_research_prompt(repo: str, paths: list[str], evidence: dict[str, str]) -> str:
    blocks = "\n\n".join(f"### `{p}`\n{evidence[p]}" for p in paths)
    return (
        f"You are inside git repo `{repo}` (cwd is already there). The paths below are new "
        "and NOT in this repo's known allowlist. For EACH one, decide whether git should "
        "**track** it (real source / config / docs / assets worth versioning) or **ignore** "
        "it (dependencies, build output, caches, runtime state, logs, nested repos, orphan "
        "data).\n\n"
        "You have READ-ONLY tools (read, grep, find, ls). Investigate however you judge best "
        "— there is no required procedure. Trust the deterministic facts below where they "
        "already settle a path; dig into the files only where they don't.\n\n"
        f"## Candidates\n\n{blocks}\n\n"
        "## How to answer\n\n"
        "Use the tools as much as you need, then output your verdicts as a SINGLE fenced "
        "JSON block and nothing after it:\n\n"
        "```json\n"
        '{"verdicts": [\n'
        '  {"path": "<exact path from the list>", "decision": "track", "reason": "<short>"},\n'
        '  {"path": "<exact path>", "decision": "ignore", "reason": "<short>"}\n'
        "]}\n"
        "```\n\n"
        "Rules: use each path EXACTLY as written above (no leading `./`, no trailing slash, "
        "keep spaces / non-ASCII verbatim); include every candidate once; if genuinely unsure "
        "after looking, OMIT that path rather than guess — it will be revisited next time."
    )


def _research_prompt(repo: str, path: str, evidence: str) -> str:
    return (
        f"You are in git repo `{repo}` (cwd is already here). A new top-level path "
        f"`{path}` is not in the known allowlist. Deterministic facts gathered for you:\n\n"
        f"{evidence}\n\n"
        "Use the READ-ONLY tools (read/ls/grep/find) to look closer if needed — read a "
        "few files, list the tree — and judge what it is: runtime state or cache? a "
        "third-party dependency? a nested repo? real config or source worth versioning?\n"
        "Then decide whether git should **track** it or **ignore** it, with a one-line reason.\n"
        "The LAST line of your output MUST be exactly `DECISION: track` or `DECISION: ignore`."
    )


__all__ = [
    "BailianTextProvider",
    "CommandTextProvider",
    "AgentResearchProvider",
]
