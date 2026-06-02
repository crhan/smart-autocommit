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

# ── optional: systemd --user timer (managed mode) ────────────────────────────
if [ -n "$WITH_SERVICE" ]; then
    if ! command -v systemctl >/dev/null 2>&1; then
        c_err "--service needs systemd (systemctl not found)"; exit 1
    fi
    UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
    run mkdir -p "$UNIT_DIR"
    for unit in smart-autocommit.service smart-autocommit.timer; do
        if [ -f "$UNIT_DIR/$unit" ]; then
            c_warn "$UNIT_DIR/$unit exists — left unchanged (preserving your edits)"
        else
            run cp "$SCRIPT_DIR/systemd/$unit" "$UNIT_DIR/$unit"
            c_ok "installed $unit"
        fi
    done
    c_warn "the unit's ExecStart runs 'sac --all'; ensure its Environment=PATH includes"
    c_warn "  $BIN_DIR and any provider CLIs (bl/pi) — edit $UNIT_DIR/smart-autocommit.service"
    run systemctl --user daemon-reload
    run systemctl --user enable --now smart-autocommit.timer
    linger="$(loginctl show-user "$(whoami)" -p Linger --value 2>/dev/null || echo no)"
    if [ "$linger" != "yes" ]; then
        c_warn "enable linger so the timer runs while you're logged out:"
        echo "    sudo loginctl enable-linger $(whoami)"
    fi
    c_ok "timer installed — check it with: systemctl --user list-timers smart-autocommit.timer"
fi

c_ok "done. Try:  cd <a git repo> && sac --dry-run"
