#!/usr/bin/env bash
# Run the dashboard for this Ubuntu user session, listening on loopback only.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
unit=netprobe-dashboard.service
flags=(--live)
case "${1:-readonly}" in
    readonly) ;;
    control) flags+=(--enable-faults) ;;
    stop) exec systemctl --user stop "$unit" ;;
    status) exec systemctl --user status "$unit" --no-pager ;;
    *) echo "Usage: bash demo/live_service.sh [readonly|control|status|stop]" >&2; exit 2 ;;
esac

test -x .venv/bin/python && test -f demo/frontend/dist/index.html || {
    echo "Missing .venv or frontend build" >&2
    exit 1
}
if systemctl --user is-active --quiet "$unit"; then
    systemctl --user stop "$unit"
fi
systemd-run --user --unit="$unit" --working-directory="$PWD" \
    --property=Restart=on-failure --property=TimeoutStopSec=150 \
    "$PWD/.venv/bin/python" -m demo.dashboard "${flags[@]}"
