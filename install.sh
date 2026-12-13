#!/usr/bin/env bash
# Install systemd unit for Athan Pi (stdlib only, runs on the system python3).
# Run from the athan-pi repo root: ./install.sh [--system]
#
#   ./install.sh         → user unit (~/.config/systemd/user/)
#   sudo ./install.sh --system   → system unit (/etc/systemd/system/), runs as INSTALL_USER (pi)
# On headless devices (e.g. Raspberry Pi), use --system so the service runs at boot without a login.

set -e

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVICE_NAME="athan-pi"
SYSTEM_INSTALL=false

if [[ "${1:-}" == "--system" ]]; then
  SYSTEM_INSTALL=true
fi

if ! compgen -G "$REPO_ROOT/prayer-times/json/*.json" > /dev/null; then
  echo "Error: no prayer-times/json/<year>.json in $REPO_ROOT"
  echo "Generate one with: python3 tools/extract_mawaqit_pdf.py prayer-times/pdf/<year>.pdf"
  exit 1
fi

if [[ "$SYSTEM_INSTALL" == true ]]; then
  if [[ $EUID -ne 0 ]]; then
    echo "System install requires sudo. Run: sudo ./install.sh --system"
    exit 1
  fi
  INSTALL_USER="${SUDO_USER:-root}"
  if [[ "$INSTALL_USER" == "root" ]]; then
    echo "Warning: Running as root. Consider: sudo -u pi ./install.sh --system (as pi from pi's home)"
    INSTALL_USER="pi"
  fi
  UNIT_FILE="/etc/systemd/system/$SERVICE_NAME.service"
  sed -e "s|REPO_ROOT|$REPO_ROOT|g" -e "s|INSTALL_USER|$INSTALL_USER|g" \
    "$REPO_ROOT/athan-pi.system.service" > "$UNIT_FILE"
  systemctl daemon-reload
  echo ""
  echo "Installed: $UNIT_FILE (runs as user: $INSTALL_USER)"
  echo ""
  echo "  Start:   sudo systemctl start $SERVICE_NAME"
  echo "  Stop:    sudo systemctl stop $SERVICE_NAME"
  echo "  Status:  sudo systemctl status $SERVICE_NAME"
  echo "  Logs:    sudo journalctl -u $SERVICE_NAME -f"
  echo ""
  echo "Enable at boot:  sudo systemctl enable $SERVICE_NAME"
  echo "Disable at boot: sudo systemctl disable $SERVICE_NAME"
  echo ""
else
  USER_UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
  UNIT_FILE="$USER_UNIT_DIR/$SERVICE_NAME.service"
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
  echo "On a headless Pi (no desktop), use system install instead: sudo ./install.sh --system"
  echo ""
fi
