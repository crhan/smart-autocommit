"""Escalating research provider — cheap chat first, the costly agent only when it matters.

SUPERSEDED (v0.4.0): the default research path is now a single batch ``agent`` session that
decides per-path how deep to look (ARCHITECTURE §5) — one self-directed agent subsumes this
hard-coded two-stage escalation. Kept for back-compat; no longer the owner default.

The two research routes have asymmetric blind spots *and* asymmetric costs, so the
right policy is not "pick one" but "spend the expensive one only on the decision whose
downside is irreversible".

Blind spots (empirically observed):
  * ``chat`` judges from surface evidence only — size, file count, children names,
    ``git check-ignore``. Fast and cheap, and decisive for the common cases where the
    *name* already gives it away (caches, dependencies, runtime state). But it never
    reads file *contents*, so a directory disguised as source (an ``api_client/`` of
    ``.py`` files that are actually codegen output — the truth lives only in a
    ``# Code generated … DO NOT EDIT`` header) fools it into ``track``.
  * ``agent`` (pi) reads file contents and catches exactly that — but it is slow and
    expensive.

Asymmetric cost of the two mistakes:
  * a wrong ``track`` writes junk into git history — a **one-way door**, costly;
  * a wrong ``ignore`` only misses one round — recoverable, warned, re-tried next run.

So: let chat carry the bulk, and escalate to the agent **only when chat wants to
track** — the costly, irreversible direction. A chat ``ignore`` is trusted as-is; a
chat ``undetermined`` (model down) is not escalated either (escalating an undetermined
surface judgement buys nothing — it just retries next run).

Degradation contract (the subtle one — see AGENTS.md): if the agent cannot deliver a
trustworthy verdict during an escalation (pi missing, timeout, no ``DECISION`` line →
``None``), this provider returns ``None`` — **never** chat's unreviewed ``track``.
Returning ``track`` would let the engine freeze an *unverified* judgement into the
research cooldown (the engine records only a non-``None`` decision); returning ``None``
leaves the path unrecorded so the escalation is retried next run. research only ever
*suggests*, so ``None`` is always safe.
"""

from __future__ import annotations

from .base import Decision, ResearchProvider


class EscalatingResearchProvider(ResearchProvider):
    def __init__(self, chat: ResearchProvider, agent: ResearchProvider):
        self.chat = chat
        self.agent = agent

    def research(self, repo: str, path: str, *, timeout: int = 120) -> tuple[Decision, str]:
        # Defence in depth: the children already catch their own exceptions and degrade
        # to (None, detail), but the engine's hard rule is that a provider NEVER raises.
        try:
            chat_decision, chat_detail = self.chat.research(repo, path, timeout=timeout)
        except Exception as exc:
            return None, f"escalating: chat stage crashed: {exc}"

        chat_seg = _segment("chat (surface evidence only)", chat_decision, chat_detail)

        # chat ignore / undetermined → trust it, do not spend the agent.
        if chat_decision != "track":
            if chat_decision == "ignore":
                why = "decisive ignore — agent not consulted (a wrong ignore is cheap & recoverable)"
            else:
                why = "chat undetermined — agent not consulted, will retry next run"
            summary = f"escalating: chat={_word(chat_decision)} → FINAL {_word(chat_decision)}\n({why})"
            return chat_decision, summary + "\n\n" + chat_seg

        # chat wants to TRACK → the irreversible direction. Escalate: the agent reads
        # file contents and re-judges before anything is suggested for history.
        try:
            agent_decision, agent_detail = self.agent.research(repo, path, timeout=timeout)
        except Exception as exc:
            agent_decision, agent_detail = None, f"agent stage crashed: {exc}"

        agent_seg = _segment("agent (read file contents)", agent_decision, agent_detail)
        both = chat_seg + "\n\n" + agent_seg

        if agent_decision is None:
            # No trustworthy verdict. Do NOT fall back to chat's unreviewed `track`.
            summary = (
                "escalating: chat=track → agent=undetermined → FINAL undetermined\n"
                "(agent could not review the contents — NOT recorded, will retry next run)"
            )
            return None, summary + "\n\n" + both

        verb = "confirmed chat's track" if agent_decision == "track" else "OVERRODE chat's track"
        summary = (
            f"escalating: chat=track → agent={_word(agent_decision)} → FINAL {_word(agent_decision)}\n"
            f"(agent {verb} after reading file contents)"
        )
        return agent_decision, summary + "\n\n" + both


def _word(decision: Decision) -> str:
    return {"track": "track", "ignore": "ignore"}.get(decision, "undetermined")


def _segment(title: str, decision: Decision, detail: str) -> str:
    """One labelled stage of the investigation, verdict in the header for skimmability."""
    return f"=== {title} → {_word(decision)} ===\n{detail.strip()}"


__all__ = ["EscalatingResearchProvider"]
