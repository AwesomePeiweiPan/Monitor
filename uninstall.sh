#!/usr/bin/env bash
set -euo pipefail

APP_DIR="${HOME}/.local/share/desktop-hardware-monitor"
CONFIG_DIR="${HOME}/.config/desktop-hardware-monitor"
USER_SERVICE_DIR="${HOME}/.config/systemd/user"
APPLICATION_DIR="${HOME}/.local/share/applications"
ICON_DIR="${HOME}/.local/share/icons/hicolor/scalable/apps"
DESKTOP_ID="io.github.AwesomePeiweiPan.Monitor"
USER_SERVICE="desktop-hardware-monitor.service"
FAN_SERVICE="desktop-hardware-monitor-fan.service"
PURGE=false

if [[ ${1:-} == --purge ]]; then
    PURGE=true
elif (($#)); then
    printf '用法：./uninstall.sh [--purge]\n' >&2
    exit 2
fi

systemctl --user disable --now "$USER_SERVICE" >/dev/null 2>&1 || true
rm -f "$USER_SERVICE_DIR/$USER_SERVICE"
rm -f "$APPLICATION_DIR/${DESKTOP_ID}.desktop"
rm -f "$ICON_DIR/${DESKTOP_ID}.svg"
rm -f "$APP_DIR/monitor.py"
rmdir "$APP_DIR" >/dev/null 2>&1 || true
systemctl --user daemon-reload

if [[ -e "/etc/systemd/system/$FAN_SERVICE" || \
      -e /usr/local/libexec/desktop-hardware-monitor-fan.py ]]; then
    sudo systemctl disable --now "$FAN_SERVICE" >/dev/null 2>&1 || true
    sudo rm -f "/etc/systemd/system/$FAN_SERVICE"
    sudo rm -f /usr/local/libexec/desktop-hardware-monitor-fan.py
    sudo rm -f /etc/default/desktop-hardware-monitor
    sudo systemctl daemon-reload
fi

if "$PURGE"; then
    rm -f "$CONFIG_DIR/settings.json"
    rmdir "$CONFIG_DIR" >/dev/null 2>&1 || true
    printf '程序和个人设置已移除。\n'
else
    printf '程序已移除；个人设置保留在 %s。\n' "$CONFIG_DIR"
fi
