"""Unit tests for the escalating research provider.

Policy under test: chat judges first; the costly agent is consulted **only** when chat
wants to ``track`` (the irreversible direction). A chat ``ignore``/``undetermined`` is
never escalated. Whether the agent ran is asserted directly via a recording fake — the
cleanest signal, no inference from decisions needed.
"""

from __future__ import annotations

from smart_autocommit.providers import build_research_provider
from smart_autocommit.providers.base import Decision, NullTextProvider, ResearchProvider
from smart_autocommit.providers.research_escalating import EscalatingResearchProvider


class _Recording(ResearchProvider):
    """A stub research provider that records how many times it was consulted."""

    def __init__(self, decision: Decision, detail: str = "", *, raises: bool = False):
        self.decision = decision
        self.detail = detail
        self.raises = raises
        self.calls = 0

    def research(self, repo: str, path: str, *, timeout: int = 120) -> tuple[Decision, str]:
        self.calls += 1
        if self.raises:
            raise RuntimeError("boom")
        return self.decision, self.detail or f"stub-detail:{self.decision}"


def _esc(chat: _Recording, agent: _Recording) -> EscalatingResearchProvider:
    return EscalatingResearchProvider(chat=chat, agent=agent)


def test_chat_ignore_is_trusted_no_escalation():
    chat = _Recording("ignore", "junk by its name")
    agent = _Recording("track", "TRIPWIRE: must not run")  # a track tripwire
    decision, detail = _esc(chat, agent).research("/r", "cache")
    assert decision == "ignore"
    assert agent.calls == 0  # the costly agent is never consulted on a chat `ignore`
    assert "junk by its name" in detail
    assert "TRIPWIRE" not in detail


def test_chat_undetermined_does_not_escalate():
    chat = _Recording(None, "chat model down")
    agent = _Recording("ignore")
    decision, _ = _esc(chat, agent).research("/r", "x")
    assert decision is None
    assert agent.calls == 0  # undetermined ≠ track → escalating it buys nothing


def test_chat_track_escalates_and_agent_overrides_to_ignore():
    # The core rescue: chat is fooled into `track`; the agent reads contents → `ignore`.
    chat = _Recording("track", "looks like a python package")
    agent = _Recording("ignore", "first line is a codegen DO-NOT-EDIT header")
    decision, detail = _esc(chat, agent).research("/r", "api_client")
    assert decision == "ignore"
    assert agent.calls == 1
    # detail must keep BOTH segments so the flip is auditable.
    assert "looks like a python package" in detail
    assert "codegen DO-NOT-EDIT header" in detail
    assert "OVERRODE" in detail


def test_chat_track_agent_confirms_track():
    chat = _Recording("track", "real source")
    agent = _Recording("track", "confirmed real source")
    decision, detail = _esc(chat, agent).research("/r", "src")
    assert decision == "track"
    assert agent.calls == 1
    assert "confirmed" in detail


def test_chat_track_agent_unavailable_degrades_to_none_not_track():
    # The non-obvious invariant: a failed escalation must NOT surface chat's unreviewed
    # `track` (that would freeze an unverified judgement into the cooldown). It returns
    # None so the path is left unrecorded and retried next run.
    chat = _Recording("track", "looks like source")
    agent = _Recording(None, "pi not found")
    decision, detail = _esc(chat, agent).research("/r", "mystery")
    assert decision is None
    assert agent.calls == 1
    assert "retry" in detail.lower()
    assert "looks like source" in detail  # both segments still recorded for audit
    assert "pi not found" in detail


def test_provider_never_raises_into_engine():
    # Hard invariant: a provider catches its own exceptions and degrades to None.
    chat_raises = _Recording("track", raises=True)
    decision, _ = _esc(chat_raises, _Recording("ignore")).research("/r", "x")
    assert decision is None

    # A raise during the agent escalation also degrades, never propagates.
    agent_raises = _Recording("ignore", raises=True)
    decision2, _ = _esc(_Recording("track", "t"), agent_raises).research("/r", "x")
    assert decision2 is None


def test_malformed_subspecs_degrade_not_crash():
    # The `chat`/`agent` sub-specs (and a chat's `text`) are inline, not registry refs —
    # they are NOT resolved against the providers registry. A user who inlines a name
    # (`"chat": "bl"`) or any non-dict must get graceful degradation, never an
    # AttributeError raised into the engine (which runs research with no try/except
    # around the builder). Build must not raise, and research must return cleanly.
    for bad in (
        {"type": "escalating", "chat": "bl", "agent": "pi"},     # registry-name mistake
        {"type": "escalating", "chat": 123},                      # non-dict scalar
        {"type": "escalating", "agent": ["pi"]},                  # non-dict list
        {"type": "escalating", "chat": {}, "agent": {}},          # empty dicts → defaults
        {"type": "escalating", "chat": {"type": "chat", "text": "bl"}},  # malformed text sub-spec
    ):
        prov = build_research_provider(bad, NullTextProvider())
        decision, detail = prov.research("/nonexistent", "x")  # must not raise
        assert decision is None  # null text → chat undetermined → no escalation
        assert isinstance(detail, str)
