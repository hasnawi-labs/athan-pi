#!/usr/bin/env bash
# Install systemd user unit for Athan Pi (uses .venv in repo root).
# Run from the athan-pi repo root: ./install.sh

set -e

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVICE_NAME="athan-pi"
USER_UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
UNIT_FILE="$USER_UNIT_DIR/$SERVICE_NAME.service"

if [[ ! -d "$REPO_ROOT/.venv" ]]; then
  echo "Error: .venv not found at $REPO_ROOT/.venv"
  echo "Create it with: python -m venv .venv && .venv/bin/pip install -r requirements.txt"
  exit 1
fi

mkdir -p "$USER_UNIT_DIR"
sed "s|REPO_ROOT|$REPO_ROOT|g" "$REPO_ROOT/athan-pi.service" > "$UNIT_FILE"
systemctl --user daemon-reload

echo ""
echo "Installed: $UNIT_FILE"
echo ""
echo "  Start:   systemctl --user start $SERVICE_NAME"
echo "  Stop:    systemctl --user stop $SERVICE_NAME"
echo "  Status:  systemctl --user status $SERVICE_NAME"
echo "  Logs:    journalctl --user -u $SERVICE_NAME -f"
echo ""
echo "Enable at login (optional):  systemctl --user enable $SERVICE_NAME"
echo "Disable at login:            systemctl --user disable $SERVICE_NAME"
echo ""
