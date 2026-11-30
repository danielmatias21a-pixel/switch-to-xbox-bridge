#!/bin/bash
# Desinstala Switch to Xbox Bridge y devuelve el Bluetooth a la normalidad.
set -e
if [ "$EUID" -ne 0 ]; then echo "Ejecuta: sudo ./uninstall.sh"; exit 1; fi
USER_NAME="${SUDO_USER:-$(logname)}"
systemctl disable --now xbox-bridge 2>/dev/null || true
rm -f /etc/systemd/system/xbox-bridge.service
rm -f /etc/systemd/system/bluetooth.service.d/xbox-bridge.conf /etc/bluetooth/xbox-bridge.conf
rm -rf /opt/xbox-bridge
rm -f /usr/share/applications/xbox-bridge.desktop
DESKTOP_DIR=$(sudo -u "$USER_NAME" xdg-user-dir DESKTOP 2>/dev/null || true)
[ -n "$DESKTOP_DIR" ] && rm -f "$DESKTOP_DIR/xbox-bridge.desktop"
systemctl daemon-reload
systemctl restart bluetooth
echo "Desinstalado. (La configuracion sigue en /etc/xbox-bridge por si reinstalas.)"
