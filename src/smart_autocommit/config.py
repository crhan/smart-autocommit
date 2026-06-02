"""Three-layer configuration (BRIEF §4).

Precedence, lowest to highest:

  1. built-in defaults (:data:`BUILT_IN_DEFAULTS`)
  2. central ``defaults`` block in the config file
  3. repo-local ``.smart-autocommit.json`` (travels with the repo, for in-place use)
  4. the repo's ``repos[]`` entry in the central config
  5. CLI flags (``--dry-run`` etc., applied by the engine, not here)

The on-disk schema is backward-compatible with the prototype's flat config
(``message_model`` / ``research_command`` / ``llm_message`` …): :func:`normalize_legacy`
folds those into the structured ``message``/``research`` form, so the existing
``~/.config/smart-autocommit/config.json`` keeps working with zero migration.
"""

from __future__ import annotations

import copy
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from ._io import EXIT_USAGE, SacError
from .gates import GateConfig

REPO_LOCAL_FILENAME = ".smart-autocommit.json"

BUILT_IN_DEFAULTS: dict = {
    "remote": "origin",
    "branch": "main",
    "enabled": True,
    "push": True,
    "gates": {"max_dir_size_mb": 5, "max_dir_files": 200, "max_deletes": 20, "denylist": []},
    "message": {"enabled": True, "language": "en", "prompt": None, "timeout": 45, "provider": None},
    "research": {"enabled": True, "timeout": 120, "skip_on_dry_run": True, "provider": None},
}


@dataclass(frozen=True, slots=True)
class RepoSettings:
    name: str
    path: str
    remote: str
    branch: str
    enabled: bool
    push: bool
    gates: GateConfig
    message_enabled: bool
    message_language: str
    message_prompt: str | None
    message_timeout: int
    message_provider: dict | None
    research_enabled: bool
    research_timeout: int
    research_skip_on_dry_run: bool
    research_provider: dict | None


@dataclass
class Config:
    defaults: dict = field(default_factory=dict)
    providers: dict = field(default_factory=dict)
    repos: list[dict] = field(default_factory=list)
    path: Path | None = None

    @classmethod
    def load(cls, path: str | Path) -> Config:
        p = Path(path).expanduser()
        if not p.exists():
            raise SacError(
                f"config not found: {p}",
                code=EXIT_USAGE,
                hint="create it, pass --config <path>, or run `sac init` in a repo",
            )
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise SacError(f"config is not valid JSON: {p}: {exc}", code=EXIT_USAGE) from exc
        return cls(
            defaults=raw.get("defaults", {}),
            providers=raw.get("providers", {}),
            repos=raw.get("repos", []),
            path=p,
        )

    @classmethod
    def empty(cls) -> Config:
        """For in-place mode with no central config — built-in defaults only."""
        return cls()

    def repo_names(self) -> list[str]:
        return [r.get("name", "") for r in self.repos]

    def find_repo(self, name: str) -> dict | None:
        for entry in self.repos:
            if entry.get("name") == name:
                return entry
        return None

    def resolve(self, repo_entry: dict, repo_path: str | Path) -> RepoSettings:
        """Merge all layers for one repo and return the typed, frozen settings."""
        repo_path = str(Path(repo_path).expanduser())
        merged = copy.deepcopy(BUILT_IN_DEFAULTS)
        _deep_merge(merged, normalize_legacy(self.defaults))
        _deep_merge(merged, normalize_legacy(read_repo_local(repo_path)))
        _deep_merge(merged, normalize_legacy(_without(repo_entry, {"name", "path"})))

        gates_raw = merged.get("gates", {})
        gates = GateConfig(
            max_dir_size_mb=float(gates_raw.get("max_dir_size_mb", 5)),
            max_dir_files=int(gates_raw.get("max_dir_files", 200)),
            max_deletes=int(gates_raw.get("max_deletes", 20)),
            denylist=tuple(gates_raw.get("denylist", []) or ()),
        )
        msg = merged.get("message", {})
        res = merged.get("research", {})
        return RepoSettings(
            name=repo_entry.get("name") or _basename(repo_path),
            path=repo_path,
            remote=merged.get("remote", "origin"),
            branch=merged.get("branch", "main"),
            enabled=bool(merged.get("enabled", True)),
            push=bool(merged.get("push", True)),
            gates=gates,
            message_enabled=bool(msg.get("enabled", True)),
            message_language=msg.get("language", "en"),
            message_prompt=msg.get("prompt"),
            message_timeout=int(msg.get("timeout", 45)),
            message_provider=self._resolve_provider(msg.get("provider"), default_env=True),
            research_enabled=bool(res.get("enabled", True)),
            research_timeout=int(res.get("timeout", 120)),
            research_skip_on_dry_run=bool(res.get("skip_on_dry_run", True)),
            research_provider=self._resolve_provider(res.get("provider"), default_env=False),
        )

    def _resolve_provider(self, ref: object, *, default_env: bool) -> dict | None:
        """A provider reference is a registry name, an inline spec, or absent."""
        if isinstance(ref, str):
            spec = self.providers.get(ref)
            if spec is None:
                raise SacError(
                    f"unknown provider '{ref}' (not in config 'providers')",
                    code=EXIT_USAGE,
                )
            return spec
        if isinstance(ref, dict):
            return ref
        # Absent: prefer a registry "default"; for messages fall back to env-OpenAI
        # so the tool works out of the box with just an exported API key.
        if "default" in self.providers:
            return self.providers["default"]
        return _env_openai_spec() if default_env else None


# ── merging / normalisation helpers ──────────────────────────────────────────
def _deep_merge(base: dict, override: dict) -> dict:
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value
    return base


def _without(d: dict, drop: set[str]) -> dict:
    return {k: v for k, v in d.items() if k not in drop}


def normalize_legacy(d: dict) -> dict:
    """Fold the prototype's flat keys into the structured message/research form.

    Pure: returns a new dict; never mutates the input. Structured keys already
    present win over the legacy ones, so a mixed config behaves predictably.
    """
    if not d:
        return {}
    out = copy.deepcopy(d)
    message = dict(out.get("message", {})) if isinstance(out.get("message"), dict) else {}
    research = dict(out.get("research", {})) if isinstance(out.get("research"), dict) else {}

    if "llm_message" in out:
        message.setdefault("enabled", out.pop("llm_message"))
    if "message_model" in out:
        # The prototype generated messages via Aliyun `bl`; preserve that behaviour.
        message.setdefault("provider", {"type": "bailian", "model": out.pop("message_model")})
    if "llm_timeout_sec" in out:
        message.setdefault("timeout", out.pop("llm_timeout_sec"))

    if "research_unknown" in out:
        research.setdefault("enabled", out.pop("research_unknown"))
    if "research_command" in out or "research_model" in out:
        command = out.pop("research_command", ["pi"])
        model = out.pop("research_model", "qwen3.6-flash")
        research.setdefault("provider", {"type": "agent", "command": command, "model": model})
    if "research_timeout_sec" in out:
        research.setdefault("timeout", out.pop("research_timeout_sec"))
    if "skip_research_on_dry_run" in out:
        research.setdefault("skip_on_dry_run", out.pop("skip_research_on_dry_run"))

    out.pop("strategy", None)  # reserved placeholder in the prototype; unused
    if message:
        out["message"] = message
    if research:
        out["research"] = research
    return out


def read_repo_local(repo_path: str) -> dict:
    p = Path(repo_path) / REPO_LOCAL_FILENAME
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SacError(f"{p} is not valid JSON: {exc}", code=EXIT_USAGE) from exc


def _env_openai_spec() -> dict:
    return {
        "type": "openai",
        "base_url": os.environ.get("SAC_BASE_URL")
        or os.environ.get("OPENAI_BASE_URL")
        or "https://api.openai.com/v1",
        "model": os.environ.get("SAC_MODEL") or os.environ.get("OPENAI_MODEL") or "gpt-4o-mini",
    }


def _basename(path: str) -> str:
    return path.rstrip("/").rsplit("/", 1)[-1] or path


__all__ = [
    "Config",
    "RepoSettings",
    "BUILT_IN_DEFAULTS",
    "REPO_LOCAL_FILENAME",
    "normalize_legacy",
    "read_repo_local",
]
