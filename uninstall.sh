#!/usr/bin/env bash
# Remove `sac` and (optionally) the systemd user timer. Config and engine state
# under ~/.config/smart-autocommit are kept unless you pass --purge.
#
#   ./uninstall.sh            # remove the CLI + timer, keep config/state
#   ./uninstall.sh --purge    # …and delete ~/.config/smart-autocommit
#   ./uninstall.sh --dry-run  # print what would happen, change nothing
set -euo pipefail

CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/smart-autocommit"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
DRY_RUN=""
PURGE=""

for arg in "$@"; do
    case "$arg" in
        --dry-run) DRY_RUN=1 ;;
        --purge) PURGE=1 ;;
        -h|--help) grep '^#' "$0" | sed 's/^# \?//'; exit 0 ;;
        *) echo "unknown arg: $arg" >&2; exit 2 ;;
    esac
done

c_ok()   { printf '\033[0;32m✓\033[0m %s\n' "$*"; }
c_warn() { printf '\033[0;33m⚠\033[0m %s\n' "$*" >&2; }
run()    { if [ -n "$DRY_RUN" ]; then echo "  [dry-run] $*"; else "$@"; fi; }

if command -v systemctl >/dev/null 2>&1 && [ -f "$UNIT_DIR/smart-autocommit.timer" ]; then
    run systemctl --user disable --now smart-autocommit.timer || true
    run rm -f "$UNIT_DIR/smart-autocommit.timer" "$UNIT_DIR/smart-autocommit.service"
    run systemctl --user daemon-reload || true
    c_ok "removed systemd user timer"
fi

if command -v uv >/dev/null 2>&1; then
    run uv tool uninstall smart-autocommit || true
    c_ok "removed sac"
fi

if [ -n "$PURGE" ]; then
    run rm -rf "$CONFIG_DIR"
    c_ok "purged $CONFIG_DIR"
else
    c_warn "kept config + state at $CONFIG_DIR (use --purge to remove)"
fi
