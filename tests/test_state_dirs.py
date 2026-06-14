"""Config vs state location split (XDG dirs).

Runtime state must live OUTSIDE the config dir, so managing ``~/.config`` (or any
dotfiles repo containing the sac config) never picks up the engine's own churning
state. See :mod:`smart_autocommit.state`.
"""

from pathlib import Path

from smart_autocommit import state


def test_config_and_state_split_by_xdg(monkeypatch):
    """Without an override, config follows XDG_CONFIG_HOME and state XDG_STATE_HOME."""
    monkeypatch.delenv("SMART_AUTOCOMMIT_STATE", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", "/x/config")
    monkeypatch.setenv("XDG_STATE_HOME", "/x/state")

    assert state.config_dir() == Path("/x/config/smart-autocommit")
    assert state.default_config_path() == Path("/x/config/smart-autocommit/config.json")
    assert state.state_dir() == Path("/x/state/smart-autocommit")

    # The whole point: runtime state is NOT under the config dir.
    assert state.config_dir() not in state.lock_file("r").parents
    assert state.config_dir() not in state.known_paths_file("r").parents
    assert state.state_dir() in state.lock_file("r").parents


def test_state_defaults_to_local_state(monkeypatch):
    """Bare defaults: config in ~/.config, state in ~/.local/state (not ~/.config)."""
    for var in ("SMART_AUTOCOMMIT_STATE", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.delenv(var, raising=False)
    home = Path.home()
    assert state.config_dir() == home / ".config" / "smart-autocommit"
    assert state.state_dir() == home / ".local" / "state" / "smart-autocommit"


def test_override_collapses_both(monkeypatch, tmp_path):
    """SMART_AUTOCOMMIT_STATE pins config and state to one dir (test isolation / legacy)."""
    monkeypatch.setenv("SMART_AUTOCOMMIT_STATE", str(tmp_path / "s"))
    monkeypatch.setenv("XDG_CONFIG_HOME", "/ignored")
    monkeypatch.setenv("XDG_STATE_HOME", "/ignored")
    assert state.config_dir() == tmp_path / "s"
    assert state.state_dir() == tmp_path / "s"
    assert state.default_config_path() == tmp_path / "s" / "config.json"


def test_relative_xdg_is_ignored(monkeypatch):
    """A relative XDG_*_HOME must be ignored (XDG spec) — else state would resolve
    relative to CWD (the managed repo) and re-introduce the pollution we fix."""
    monkeypatch.delenv("SMART_AUTOCOMMIT_STATE", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative/config")
    monkeypatch.setenv("XDG_STATE_HOME", "relative/state")
    home = Path.home()
    assert state.config_dir() == home / ".config" / "smart-autocommit"
    assert state.state_dir() == home / ".local" / "state" / "smart-autocommit"
