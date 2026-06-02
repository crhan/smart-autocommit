"""Unit tests for the three-layer config + legacy compatibility."""

from __future__ import annotations

import json

import pytest

from smart_autocommit._io import SacError
from smart_autocommit.config import Config, normalize_legacy


def test_normalize_legacy_message_model_maps_to_bailian():
    out = normalize_legacy({"message_model": "qwen3.6-flash", "llm_message": True})
    assert out["message"]["provider"] == {"type": "bailian", "model": "qwen3.6-flash"}
    assert out["message"]["enabled"] is True
    # the flat keys are consumed
    assert "message_model" not in out and "llm_message" not in out


def test_normalize_legacy_research_command_maps_to_agent():
    out = normalize_legacy(
        {"research_command": ["pi"], "research_model": "qwen3.6-flash", "research_unknown": True}
    )
    assert out["research"]["provider"] == {
        "type": "agent",
        "command": ["pi"],
        "model": "qwen3.6-flash",
    }
    assert out["research"]["enabled"] is True


def test_normalize_legacy_is_pure():
    src = {"message_model": "m"}
    normalize_legacy(src)
    assert src == {"message_model": "m"}  # untouched


def test_resolve_layering_repo_entry_overrides_defaults(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    cfg = Config(
        defaults={"push": True, "gates": {"max_dir_files": 200}},
        providers={},
        repos=[],
    )
    settings = cfg.resolve(
        {"name": "x", "path": str(repo), "push": False, "gates": {"max_dir_files": 9}},
        str(repo),
    )
    assert settings.push is False
    assert settings.gates.max_dir_files == 9
    assert settings.gates.max_deletes == 20  # built-in default survives the merge


def test_resolve_repo_local_file_layer(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    (repo / ".smart-autocommit.json").write_text(json.dumps({"branch": "develop"}))
    cfg = Config(defaults={"branch": "main"}, providers={}, repos=[])
    settings = cfg.resolve({"name": "x", "path": str(repo)}, str(repo))
    # repo-local layer (develop) overrides central defaults (main)
    assert settings.branch == "develop"


def test_named_provider_resolution(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    cfg = Config(
        defaults={"message": {"provider": "house"}},
        providers={"house": {"type": "openai", "model": "m", "base_url": "u", "api_key": "k"}},
        repos=[],
    )
    settings = cfg.resolve({"name": "x", "path": str(repo)}, str(repo))
    assert settings.message_provider["model"] == "m"


def test_unknown_provider_name_raises(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    cfg = Config(defaults={"message": {"provider": "ghost"}}, providers={}, repos=[])
    with pytest.raises(SacError):
        cfg.resolve({"name": "x", "path": str(repo)}, str(repo))


def test_message_provider_defaults_to_env_openai(tmp_path, monkeypatch):
    monkeypatch.setenv("SAC_MODEL", "my-model")
    monkeypatch.setenv("SAC_BASE_URL", "https://example/v1")
    repo = tmp_path / "r"
    repo.mkdir()
    cfg = Config.empty()
    settings = cfg.resolve({"name": "x", "path": str(repo)}, str(repo))
    assert settings.message_provider["type"] == "openai"
    assert settings.message_provider["model"] == "my-model"
    assert settings.message_provider["base_url"] == "https://example/v1"


def test_load_missing_config_raises(tmp_path):
    with pytest.raises(SacError):
        Config.load(tmp_path / "nope.json")
