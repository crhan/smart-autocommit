"""Pluggable LLM provider layer.

The engine talks to two kinds of provider, both fully degradable (any error →
``None`` / ``(None, detail)``, the engine carries on with the deterministic path):

  * :class:`TextProvider` — turns a prompt into one completion string. Used for
    commit messages, and by the chat-style research provider. Built-ins:
    ``openai`` (generic OpenAI-compatible HTTP, zero deps via urllib),
    ``bailian`` (Aliyun ``bl`` CLI), ``command`` (any argv that reads a prompt
    and prints the answer).
  * :class:`ResearchProvider` — investigates an unfamiliar path and returns a
    ``track``/``ignore`` suggestion. Built-ins: ``agent`` (a coding agent such as
    ``pi`` that runs read-only tools itself), ``chat`` (wraps a TextProvider: the
    engine gathers read-only evidence deterministically, the model judges it), and
    ``escalating`` (chat first; escalate only a chat ``track`` to the agent to
    re-check by reading file contents — spend the costly agent only on the
    irreversible direction).

Open-source default: an ``openai`` text provider configured from environment
(``SAC_API_KEY``/``OPENAI_API_KEY`` etc.) plus a ``chat`` research provider — no
extra binaries required. The owner's environment overrides these with ``bl``/``pi``.
"""

from __future__ import annotations

from typing import Any

from .base import Decision, NullResearchProvider, NullTextProvider, ResearchProvider, TextProvider
from .command import AgentResearchProvider, BailianTextProvider, CommandTextProvider
from .openai_compat import OpenAITextProvider
from .research_chat import ChatResearchProvider
from .research_escalating import EscalatingResearchProvider


def build_text_provider(spec: dict[str, Any] | None) -> TextProvider:
    """Construct a text provider from a resolved provider spec, or a no-op."""
    # A non-dict spec (e.g. a registry name a user mistakenly inlined as a `text`/`chat`
    # sub-spec — those are resolved only at the top level, not nested) is treated as
    # absent rather than allowed to crash `.get()`. Folds the malformed case into the
    # absent case so no recursion site (chat.text, escalating.chat/agent) can raise.
    if not spec or not isinstance(spec, dict):
        return NullTextProvider()
    kind = spec.get("type", "openai")
    if kind == "openai":
        return OpenAITextProvider(
            base_url=spec.get("base_url", "https://api.openai.com/v1"),
            model=spec.get("model", "gpt-4o-mini"),
            api_key=_resolve_api_key(spec),
        )
    if kind == "bailian":
        return BailianTextProvider(
            model=spec.get("model", "qwen3.6-flash"),
            command=spec.get("command", ["bl"]),
        )
    if kind == "command":
        return CommandTextProvider(
            command=spec["command"],
            model=spec.get("model"),
        )
    return NullTextProvider()


def build_research_provider(
    spec: dict[str, Any] | None,
    text_provider: TextProvider,
) -> ResearchProvider:
    """Construct a research provider.

    With no spec, fall back to a ``chat`` provider over ``text_provider`` if that
    text provider can actually talk to a model — otherwise a no-op.
    """
    # A non-dict spec degrades like an absent one (never crashes `.get()`). This guards
    # both the top level and the recursive `escalating` sub-specs: a user who inlines a
    # registry name (e.g. `"chat": "bl"`) gets graceful degradation, not an AttributeError
    # raised into the engine (the sub-specs are not resolved against the registry).
    if not spec or not isinstance(spec, dict):
        if isinstance(text_provider, NullTextProvider):
            return NullResearchProvider()
        return ChatResearchProvider(text_provider)
    kind = spec.get("type", "chat")
    if kind == "agent":
        return AgentResearchProvider(
            command=spec.get("command", ["pi"]),
            model=spec.get("model", "qwen3.6-flash"),
            tools=spec.get("tools", "read,grep,find,ls"),
        )
    if kind == "escalating":
        # The `chat`/`agent` sub-specs are inline (not registry names) and build
        # through this same dispatcher — so an escalating provider is just a
        # composition of the existing two research shapes. Omitting either falls back
        # to its sensible default (chat over the parent text provider; pi agent).
        return EscalatingResearchProvider(
            chat=build_research_provider(spec.get("chat") or {"type": "chat"}, text_provider),
            agent=build_research_provider(spec.get("agent") or {"type": "agent"}, text_provider),
        )
    if kind == "chat":
        inner = build_text_provider(spec.get("text")) if spec.get("text") else text_provider
        return ChatResearchProvider(inner)
    # Any other type is a *text*-provider spec (e.g. an `openai` provider reused for
    # research) — wrap it in a chat researcher so it can still judge track/ignore.
    return ChatResearchProvider(build_text_provider(spec))


def _resolve_api_key(spec: dict[str, Any]) -> str | None:
    """Prefer an explicit key, else read the named env var, else common defaults."""
    import os

    if spec.get("api_key"):
        return spec["api_key"]
    env_name = spec.get("api_key_env")
    candidates = [env_name] if env_name else ["SAC_API_KEY", "OPENAI_API_KEY"]
    for name in candidates:
        if name and os.environ.get(name):
            return os.environ[name]
    return None


__all__ = [
    "Decision",
    "TextProvider",
    "ResearchProvider",
    "NullTextProvider",
    "NullResearchProvider",
    "OpenAITextProvider",
    "BailianTextProvider",
    "CommandTextProvider",
    "AgentResearchProvider",
    "ChatResearchProvider",
    "EscalatingResearchProvider",
    "build_text_provider",
    "build_research_provider",
]
