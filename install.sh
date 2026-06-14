#!/usr/bin/env bash
# Install `sac` onto your PATH, set up the config dir, and (optionally) install the
# systemd --user timer for unattended managed-mode runs.
#
#   ./install.sh             # install sac + create config
#   ./install.sh --service   # …and install + enable the systemd user timer
#   ./install.sh --dry-run   # print what would happen, change nothing
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/smart-autocommit"
BIN_DIR="$HOME/.local/bin"
DRY_RUN=""
WITH_SERVICE=""

for arg in "$@"; do
    case "$arg" in
        --dry-run) DRY_RUN=1 ;;
        --service) WITH_SERVICE=1 ;;
        -h|--help) grep '^#' "$0" | sed 's/^# \?//'; exit 0 ;;
        *) echo "unknown arg: $arg (see --help)" >&2; exit 2 ;;
    esac
done

c_info() { printf '\033[0;34m›\033[0m %s\n' "$*"; }
c_ok()   { printf '\033[0;32m✓\033[0m %s\n' "$*"; }
c_warn() { printf '\033[0;33m⚠\033[0m %s\n' "$*" >&2; }
c_err()  { printf '\033[0;31m✗\033[0m %s\n' "$*" >&2; }
run()    { if [ -n "$DRY_RUN" ]; then echo "  [dry-run] $*"; else "$@"; fi; }

# ── prerequisites ────────────────────────────────────────────────────────────
command -v git >/dev/null 2>&1 || { c_err "git is required"; exit 1; }
if ! command -v uv >/dev/null 2>&1; then
    c_err "uv is required (https://docs.astral.sh/uv/). Install it, then re-run."
    c_info "  curl -LsSf https://astral.sh/uv/install.sh | sh"
    exit 1
fi
c_ok "git and uv found"

# ── install the CLI ──────────────────────────────────────────────────────────
c_info "installing sac via uv tool install"
run uv tool install --force "$SCRIPT_DIR"

if [[ ":$PATH:" != *":$BIN_DIR:"* ]]; then
    c_warn "$BIN_DIR is not on your PATH"
    echo "    add to your shell rc:  export PATH=\"$BIN_DIR:\$PATH\""
fi

# ── config dir ───────────────────────────────────────────────────────────────
run mkdir -p "$CONFIG_DIR"
if [ -f "$CONFIG_DIR/config.json" ]; then
    c_ok "config exists: $CONFIG_DIR/config.json (left unchanged)"
else
    c_info "writing starter config to $CONFIG_DIR/config.json"
    run cp "$SCRIPT_DIR/config.example.json" "$CONFIG_DIR/config.json"
    c_warn "edit it: set your providers and the repos[] you want managed"
fi

# ── optional: service mode (managed-mode scheduler) ──────────────────────────
# Linux → systemd --user timer; macOS → launchd LaunchAgent. Same cadence
# (every 30 min, sac --all), same PATH footgun (list your provider CLIs).
install_service_systemd() {
    command -v systemctl >/dev/null 2>&1 || { c_err "--service on Linux needs systemd (systemctl not found)"; exit 1; }
    local unit_dir="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
    run mkdir -p "$unit_dir"
    for unit in smart-autocommit.service smart-autocommit.timer; do
        if [ -f "$unit_dir/$unit" ]; then
            c_warn "$unit_dir/$unit exists — left unchanged (preserving your edits)"
        else
            run cp "$SCRIPT_DIR/systemd/$unit" "$unit_dir/$unit"
            c_ok "installed $unit"
        fi
    done
    c_warn "the unit's ExecStart runs 'sac --all'; ensure its Environment=PATH includes"
    c_warn "  $BIN_DIR and any provider CLIs (bl/pi) — edit $unit_dir/smart-autocommit.service"
    run systemctl --user daemon-reload
    run systemctl --user enable --now smart-autocommit.timer
    local linger; linger="$(loginctl show-user "$(whoami)" -p Linger --value 2>/dev/null || echo no)"
    if [ "$linger" != "yes" ]; then
        c_warn "enable linger so the timer runs while you're logged out:"
        echo "    sudo loginctl enable-linger $(whoami)"
    fi
    c_ok "timer installed — check it with: systemctl --user list-timers smart-autocommit.timer"
}

install_service_launchd() {
    command -v launchctl >/dev/null 2>&1 || { c_err "--service on macOS needs launchctl"; exit 1; }
    local label="com.crhan.smart-autocommit"
    local plist="$label.plist"
    local la_dir="$HOME/Library/LaunchAgents"
    local dst="$la_dir/$plist"
    run mkdir -p "$la_dir"
    # state dir for the agent's log (StandardOutPath) must exist before first run —
    # launchd won't create the parent dir and the job fails to spawn if it's missing.
    # Hardcode $HOME/.local/state (NOT $XDG_STATE_HOME): the plist's log path is the
    # rendered __HOME__/.local/state/... and the launchd job can't see the installer's
    # XDG_STATE_HOME anyway (jobs don't inherit the login shell env), so the engine
    # falls back to this same default at runtime. All three must point at one dir.
    run mkdir -p "$HOME/.local/state/smart-autocommit"
    if [ -f "$dst" ]; then
        c_warn "$dst exists — left unchanged (preserving your edits)"
    else
        c_info "rendering $plist (__HOME__ → $HOME) → $dst"
        if [ -n "$DRY_RUN" ]; then
            echo "  [dry-run] sed 's|__HOME__|$HOME|g' $SCRIPT_DIR/launchd/$plist > $dst"
        else
            sed "s|__HOME__|$HOME|g" "$SCRIPT_DIR/launchd/$plist" > "$dst"
        fi
        c_ok "installed $plist"
    fi
    c_warn "the agent's PATH must include $BIN_DIR and any provider CLIs (bl/pi);"
    c_warn "  launchd starts with a minimal PATH — edit $dst if yours live elsewhere"
    # reload idempotently (bootout the old instance if present, then bootstrap)
    run launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
    run launchctl bootstrap "gui/$(id -u)" "$dst"
    c_ok "agent loaded — runs every 30 min on the half hour; trigger now with:"
    echo "    launchctl kickstart -k gui/$(id -u)/$label"
}

if [ -n "$WITH_SERVICE" ]; then
    case "$(uname -s)" in
        Linux)  install_service_systemd ;;
        Darwin) install_service_launchd ;;
        *)      c_err "--service supports Linux (systemd) and macOS (launchd) only"; exit 1 ;;
    esac
fi

c_ok "done. Try:  cd <a git repo> && sac --dry-run"
