#!/bin/bash
# Instalador de Switch to Xbox Bridge. Ejecutar UNA vez:  sudo ./install.sh
set -e
if [ "$EUID" -ne 0 ]; then echo "Ejecuta: sudo ./install.sh  (o pkexec)"; exit 1; fi
if [ -n "$PKEXEC_UID" ]; then USER_NAME=$(id -nu "$PKEXEC_UID"); else USER_NAME="${SUDO_USER:-$(logname)}"; fi
USER_HOME=$(getent passwd "$USER_NAME" | cut -d: -f6)
USER_GROUP=$(id -gn "$USER_NAME")
HERE="$(cd "$(dirname "$0")" && pwd)"

echo "==> Instalando dependencias..."
apt-get install -y bluez bluez-tools python3-dbus python3-evdev python3-gi gir1.2-gtk-3.0 adb >/dev/null

echo "==> Deteniendo pruebas anteriores (si las hay)..."
systemctl stop xbox-bridge 2>/dev/null || true
rm -f /etc/systemd/system/bluetooth.service.d/xbox-bridge.conf /etc/bluetooth/xbox-bridge.conf

echo "==> Copiando programa a /opt/xbox-bridge..."
install -d /opt/xbox-bridge
install -m 755 "$HERE/xbox_bridge/daemon.py" "$HERE/xbox_bridge/gui.py" /opt/xbox-bridge/
install -m 644 "$HERE/xbox_bridge/common.py" /opt/xbox-bridge/
install -m 755 "$HERE/android/padgrab" /opt/xbox-bridge/padgrab

echo "==> Configuracion..."
install -d /etc/xbox-bridge
python3 - "$USER_GROUP" <<'PY'
import json, sys
p = "/etc/xbox-bridge/config.json"
try:
    cfg = json.load(open(p))
except Exception:
    cfg = {}
cfg["gui_group"] = sys.argv[1]
json.dump(cfg, open(p, "w"), indent=2)
PY

echo "==> Servicio del sistema..."
install -m 644 "$HERE/xbox-bridge.service" /etc/systemd/system/xbox-bridge.service
# App del telefono: dejar pasar su trafico UDP si el cortafuegos esta activo
if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
    ufw allow 39393/udp comment "xbox-bridge app del telefono" >/dev/null
fi

systemctl daemon-reload
systemctl enable --now xbox-bridge

echo "==> Icono en el menu y en el escritorio..."
install -m 644 "$HERE/xbox-bridge.desktop" /usr/share/applications/xbox-bridge.desktop
DESKTOP_DIR=$(sudo -u "$USER_NAME" xdg-user-dir DESKTOP 2>/dev/null || echo "$USER_HOME/Desktop")
if [ -d "$DESKTOP_DIR" ]; then
  install -m 755 -o "$USER_NAME" -g "$USER_GROUP" "$HERE/xbox-bridge.desktop" "$DESKTOP_DIR/xbox-bridge.desktop"
  sudo -u "$USER_NAME" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$(id -u "$USER_NAME")/bus" \
    gio set "$DESKTOP_DIR/xbox-bridge.desktop" metadata::trusted true 2>/dev/null || true
fi

echo
echo "Listo. Abre 'Switch → Xbox Bridge' desde el escritorio o el menu."
