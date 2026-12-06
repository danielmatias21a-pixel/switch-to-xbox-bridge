#!/usr/bin/env python3
"""
Servicio de Switch to Xbox Bridge (corre como root via systemd).

Switch Pro Controller (USB, evdev) -> mando Xbox Bluetooth emulado -> TV.
La app grafica (gui.py) lo controla por un socket Unix con mensajes JSON.
"""
import collections
import grp
import json
import os
import queue
import re
import secrets
import select
import shutil
import signal
import socket
import statistics
import struct
import subprocess
import sys
import threading
import time

import dbus
import evdev
from evdev import ecodes as ec
from evdev import ff

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import (APP_BUTTONS, APP_PORT, CONFIG_PATH, DEFAULT_CONFIG,  # noqa: E402
                    LAYOUT_VERSION, PRESET_POSITIONAL, PRESET_XBOX_HID, SOCKET_PATH,
                    XBOX_BUTTON_BITS, profile_for)

# Protocolo UDP con la app del telefono (ver android-app/README.md)
APP_MAGIC = b"XB1"
#  magic+tipo, token, secuencia, t_evento(ms), flags, botones, LX LY RX RY, LT RT, hatX hatY
APP_INPUT = struct.Struct("<4s8sIIBIhhhhHHbb")

PSM_CTRL = 0x11
PSM_INTR = 0x13
PROFILE_PATH = "/switch_to_xbox/hid"
HID_UUID = "00001124-0000-1000-8000-00805f9b34fb"
DROPIN = "/etc/systemd/system/bluetooth.service.d/xbox-bridge.conf"
BT_CONF = "/etc/bluetooth/xbox-bridge.conf"

BT_CONF_TEXT = """[General]
Name = Xbox Wireless Controller
Class = 0x000508
DeviceID = usb:045E:02FD:0903
DiscoverableTimeout = 0
AlwaysPairable = true
JustWorksRepairing = always
ControllerMode = bredr
[Policy]
AutoEnable = true
"""
DROPIN_TEXT = """[Service]
ExecStart=
ExecStart=/usr/libexec/bluetooth/bluetoothd --noplugin=input,hostname -f /etc/bluetooth/xbox-bridge.conf
"""

# Descriptor HID estilo Xbox One S Bluetooth (report 1 = 16 bytes de entrada,
# report 3 = 8 bytes de salida para vibracion).
REPORT_DESCRIPTOR = bytes([
    0x05, 0x01, 0x09, 0x05, 0xA1, 0x01, 0x85, 0x01,
    0x09, 0x01, 0xA1, 0x00, 0x09, 0x30, 0x09, 0x31,
    0x15, 0x00, 0x27, 0xFF, 0xFF, 0x00, 0x00, 0x95, 0x02, 0x75, 0x10, 0x81, 0x02, 0xC0,
    0x09, 0x01, 0xA1, 0x00, 0x09, 0x32, 0x09, 0x35,
    0x15, 0x00, 0x27, 0xFF, 0xFF, 0x00, 0x00, 0x95, 0x02, 0x75, 0x10, 0x81, 0x02, 0xC0,
    0x05, 0x02, 0x09, 0xC5, 0x15, 0x00, 0x26, 0xFF, 0x03, 0x95, 0x01, 0x75, 0x0A, 0x81, 0x02,
    0x15, 0x00, 0x25, 0x00, 0x75, 0x06, 0x95, 0x01, 0x81, 0x03,
    0x05, 0x02, 0x09, 0xC4, 0x15, 0x00, 0x26, 0xFF, 0x03, 0x95, 0x01, 0x75, 0x0A, 0x81, 0x02,
    0x15, 0x00, 0x25, 0x00, 0x75, 0x06, 0x95, 0x01, 0x81, 0x03,
    0x05, 0x01, 0x09, 0x39, 0x15, 0x01, 0x25, 0x08, 0x35, 0x00, 0x46, 0x3B, 0x01,
    0x66, 0x14, 0x00, 0x75, 0x04, 0x95, 0x01, 0x81, 0x42,
    0x75, 0x04, 0x95, 0x01, 0x15, 0x00, 0x25, 0x00, 0x35, 0x00, 0x45, 0x00, 0x65, 0x00, 0x81, 0x03,
    0x05, 0x09, 0x19, 0x01, 0x29, 0x10, 0x15, 0x00, 0x25, 0x01, 0x75, 0x01, 0x95, 0x10, 0x81, 0x02,
    # View = Consumer "AC Back", como en el Xbox One S original por Bluetooth
    0x05, 0x0C, 0x0A, 0x24, 0x02, 0x15, 0x00, 0x25, 0x01, 0x95, 0x01, 0x75, 0x01, 0x81, 0x02,
    0x15, 0x00, 0x25, 0x00, 0x75, 0x07, 0x95, 0x01, 0x81, 0x03,
    0x06, 0x00, 0xFF, 0x09, 0x01, 0x85, 0x03, 0x15, 0x00, 0x26, 0xFF, 0x00,
    0x75, 0x08, 0x95, 0x08, 0x91, 0x02,
    0xC0,
])

SDP_RECORD = f"""<?xml version="1.0" encoding="UTF-8" ?>
<record>
  <attribute id="0x0001"><sequence><uuid value="0x1124"/></sequence></attribute>
  <attribute id="0x0004"><sequence>
    <sequence><uuid value="0x0100"/><uint16 value="0x{PSM_CTRL:04x}"/></sequence>
    <sequence><uuid value="0x0011"/></sequence>
  </sequence></attribute>
  <attribute id="0x0005"><sequence><uuid value="0x1002"/></sequence></attribute>
  <attribute id="0x0006"><sequence>
    <uint16 value="0x656e"/><uint16 value="0x006a"/><uint16 value="0x0100"/>
  </sequence></attribute>
  <attribute id="0x0009"><sequence>
    <sequence><uuid value="0x1124"/><uint16 value="0x0101"/></sequence>
  </sequence></attribute>
  <attribute id="0x000d"><sequence><sequence>
    <sequence><uuid value="0x0100"/><uint16 value="0x{PSM_INTR:04x}"/></sequence>
    <sequence><uuid value="0x0011"/></sequence>
  </sequence></sequence></attribute>
  <attribute id="0x0100"><text value="Xbox Wireless Controller"/></attribute>
  <attribute id="0x0101"><text value="Game Controller"/></attribute>
  <attribute id="0x0102"><text value="Microsoft"/></attribute>
  <attribute id="0x0201"><uint16 value="0x0111"/></attribute>
  <attribute id="0x0202"><uint8 value="0x08"/></attribute>
  <attribute id="0x0203"><uint8 value="0x00"/></attribute>
  <attribute id="0x0204"><boolean value="true"/></attribute>
  <attribute id="0x0205"><boolean value="true"/></attribute>
  <attribute id="0x0206"><sequence><sequence>
    <uint8 value="0x22"/><text encoding="hex" value="{REPORT_DESCRIPTOR.hex()}"/>
  </sequence></sequence></attribute>
  <attribute id="0x0207"><sequence><sequence>
    <uint16 value="0x0409"/><uint16 value="0x0100"/>
  </sequence></sequence></attribute>
  <attribute id="0x020b"><uint16 value="0x0100"/></attribute>
  <attribute id="0x020c"><uint16 value="0x0c80"/></attribute>
  <attribute id="0x020d"><boolean value="false"/></attribute>
  <attribute id="0x020e"><boolean value="false"/></attribute>
</record>
"""

HAT_TABLE = {(0, -1): 1, (1, -1): 2, (1, 0): 3, (1, 1): 4,
             (0, 1): 5, (-1, 1): 6, (-1, 0): 7, (-1, -1): 8}


ADB_ENV = dict(os.environ, HOME=os.environ.get("HOME") or "/root")


def run(cmd, timeout=20, env=None):
    """Ejecuta un comando sin terminal y sin poder quedarse colgado."""
    try:
        return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        print("Tiempo agotado:", " ".join(cmd), flush=True)
        return None


def code_name(code):
    """Nombre canonico de un boton evdev (p.ej. 304 -> 'BTN_SOUTH')."""
    name = ec.BTN.get(code) or ec.KEY.get(code)
    if isinstance(name, (list, tuple)):
        for n in name:  # preferimos nombres posicionales
            if n in ("BTN_SOUTH", "BTN_EAST", "BTN_NORTH", "BTN_WEST"):
                return n
        return name[0]
    return name


class PhoneEvent:
    """Evento leido del telefono con 'getevent' (misma interfaz que un evento evdev)."""
    __slots__ = ("type", "code", "value", "ts", "arrival")

    def __init__(self, type_, code, value, ts, arrival):
        self.type, self.code, self.value, self.ts, self.arrival = type_, code, value, ts, arrival

    def timestamp(self):
        return self.ts


GETEVENT_LINE = re.compile(
    r"\[\s*([\d.]+)\]\s+([0-9a-f]{4})\s+([0-9a-f]{4})\s+([0-9a-f]{8})")
ABS_INFO = re.compile(r"([0-9a-f]{4})\s*:\s*value -?\d+, min (-?\d+), max (-?\d+)")
PHONE_HELPER = "/data/local/tmp/padgrab"
HERE = os.path.dirname(os.path.abspath(__file__))


def local_helper():
    """Ruta del binario padgrab (instalado en /opt o en el repo)."""
    for path in (os.path.join(HERE, "padgrab"), os.path.join(HERE, "..", "android", "padgrab")):
        if os.path.isfile(path):
            return path
    return None


def parse_getevent_devices(text):
    """Dispositivos de 'getevent -p': [{'path', 'name', 'keys': {codigos}, 'abs': {codigo: (min, max)}}]."""
    devices, cur, section = [], None, None
    for line in text.splitlines():
        m = re.match(r"add device \d+: (\S+)", line)
        if m:
            cur = {"path": m.group(1), "name": "", "keys": set(), "abs": {}}
            devices.append(cur)
            section = None
            continue
        if cur is None:
            continue
        m = re.search(r'name:\s+"(.*)"', line)
        if m:
            cur["name"] = m.group(1)
            continue
        m = re.match(r"\s+([A-Z]+) \([0-9a-f]{4}\):(.*)", line)
        if m:
            section, line = m.group(1), m.group(2)
        elif not line.startswith("        "):
            section = None
        if section == "KEY":
            cur["keys"].update(int(tok, 16) for tok in re.findall(r"\b[0-9a-f]{4}\b", line))
        for m in ABS_INFO.finditer(line):
            cur["abs"][int(m.group(1), 16)] = (int(m.group(2)), int(m.group(3)))
    return devices


def scale_axis(value, lo, hi):
    """Lleva un eje con rango [lo, hi] al rango del Pro Controller por USB (+-32767)."""
    if (lo, hi) == (-32767, 32767) or hi <= lo:
        return value
    mid, half = (lo + hi) / 2, (hi - lo) / 2
    return int(max(-32767, min(32767, (value - mid) / half * 32767)))


def wifi_warning():
    """En laptops con chip WiFi+Bluetooth combinado (p.ej. Realtek RTL8723BE) el driver WiFi
    controla la antena compartida: con el WiFi apagado o desconectado el Bluetooth se queda sordo."""
    try:
        for dev in os.listdir("/sys/class/net"):
            if os.path.isdir(f"/sys/class/net/{dev}/wireless"):
                with open(f"/sys/class/net/{dev}/operstate") as f:
                    return f.read().strip() != "up"
    except OSError:
        pass
    return False


class PadState:
    def __init__(self):
        self.axes = {ec.ABS_X: 0, ec.ABS_Y: 0, ec.ABS_RX: 0, ec.ABS_RY: 0}
        self.triggers = {ec.ABS_BRAKE: 0, ec.ABS_GAS: 0}   # gatillos analogicos 0..1023
        self.hat_x = self.hat_y = 0
        self.pressed = set()

    def update(self, e):
        if e.type == ec.EV_KEY:
            name = code_name(e.code)
            if e.value:
                self.pressed.add(name)
            else:
                self.pressed.discard(name)
            return True
        if e.type == ec.EV_ABS:
            if e.code in self.axes:
                self.axes[e.code] = e.value
            elif e.code in self.triggers:
                self.triggers[e.code] = e.value
            elif e.code == ec.ABS_HAT0X:
                self.hat_x = e.value
            elif e.code == ec.ABS_HAT0Y:
                self.hat_y = e.value
            else:
                return False
            return True
        return False

    def report(self, mapping, bits=XBOX_BUTTON_BITS, test=None):
        buttons, lt, rt, back = 0, False, False, False
        for src in self.pressed:
            target = mapping.get(src, "NONE")
            if target == "VIEW" and "VIEW" not in bits:
                back = True
            elif target in bits:
                buttons |= 1 << (bits[target] - 1)
            elif target == "LT":
                lt = True
            elif target == "RT":
                rt = True
        hat = HAT_TABLE.get((self.hat_x, self.hat_y), 0)
        if test:  # panel de diagnostico: forzar un boton/direccion concreta
            if "bit" in test:
                buttons |= 1 << (test["bit"] - 1)
            if "hat" in test:
                hat = test["hat"]
            back = back or bool(test.get("back"))
            lt = lt or test.get("trigger") == "LT"
            rt = rt or test.get("trigger") == "RT"
        r = bytearray()
        for code in (ec.ABS_X, ec.ABS_Y, ec.ABS_RX, ec.ABS_RY):
            r += max(0, min(65535, self.axes[code] + 32768)).to_bytes(2, "little")
        r += (1023 if lt else self.triggers[ec.ABS_BRAKE]).to_bytes(2, "little")
        r += (1023 if rt else self.triggers[ec.ABS_GAS]).to_bytes(2, "little")
        r.append(hat)
        r += buttons.to_bytes(2, "little")
        r.append(1 if back else 0)
        return bytes(r)


class Bridge:
    def __init__(self):
        self.pending_save = False
        self.cfg = self.load_config()
        self.logs = collections.deque(maxlen=200)
        self.state = PadState()
        self.active = False
        self.bus = None
        self.agent = None
        self.ctrl_srv = self.intr_srv = None
        self.ctrl = self.intr = None
        self.host_addr = None
        self.pad = None
        self.pad_rescan_at = 0
        self.ff_id = None
        self.pairing_until = 0
        self.connecting = False
        self.reconnect_tries = 0
        self.next_reconnect = 0
        self.results = queue.Queue()
        self.wake_r, self.wake_w = os.pipe()
        os.set_blocking(self.wake_r, False)
        self.running = True
        # Latencia
        self.lat_bridge = collections.deque(maxlen=300)   # ms: evento USB -> enviado
        self.pad_syn_times = collections.deque(maxlen=120)
        self.bt_rtt = collections.deque(maxlen=20)        # ms: ida y vuelta Bluetooth
        self.bt_last_sample = 0
        self.sent_times = collections.deque(maxlen=500)
        self.last_rumble = None
        self.test = None          # diagnostico: {"bit"/"hat"/"trigger", "until"}
        self.pad_last_event = 0
        self.phone_q = queue.Queue()
        self.phone_status = {"state": "off"}
        self.unknown_keys = set()
        self.phone_serial = None
        self.phone_proc = None
        self.wifi_rtt = collections.deque(maxlen=50)      # ms: ping laptop <-> telefono
        self.wifi_last_sample = 0
        self.app = {}                 # ultima app vista: addr, last, device, rtt...
        self.app_last_report = None
        self.app_pair_attempts = []
        self.dropped_reports = 0
        self.report_pending = False
        self.app_sock = self.open_app_socket()
        self.ipc = self.open_ipc()

    # ---------------------------------------------------------------- utilidades
    def log(self, *a):
        line = time.strftime("%H:%M:%S ") + " ".join(str(x) for x in a)
        self.logs.append(line)
        print(line, flush=True)

    def load_config(self):
        cfg = json.loads(json.dumps(DEFAULT_CONFIG))
        try:
            with open(CONFIG_PATH) as f:
                saved = json.load(f)
            cfg.update(saved)
            cfg["mapping"] = dict(DEFAULT_CONFIG["mapping"], **saved.get("mapping", {}))
            cfg["mapping_xbox"] = dict(PRESET_XBOX_HID, **saved.get("mapping_xbox", {}))
        except (OSError, ValueError):
            pass
        if cfg.get("layout_version", 0) < LAYOUT_VERSION:
            # Cambio la posicion de los botones: el mapeo anterior (con parches
            # para compensar) ya no aplica, volvemos al preset posicional.
            cfg["mapping"] = dict(PRESET_POSITIONAL)
            cfg["button_bits"] = {}
            cfg["layout_version"] = LAYOUT_VERSION
            self.pending_save = True
        return cfg

    def save_config(self):
        os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.cfg, f, indent=2)
        os.replace(tmp, CONFIG_PATH)

    def wake(self):
        try:
            os.write(self.wake_w, b"x")
        except OSError:
            pass

    def open_ipc(self):
        os.makedirs(os.path.dirname(SOCKET_PATH), exist_ok=True)
        try:
            os.unlink(SOCKET_PATH)
        except FileNotFoundError:
            pass
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(SOCKET_PATH)
        mode = 0o666
        if self.cfg.get("gui_group"):
            try:
                os.chown(SOCKET_PATH, 0, grp.getgrnam(self.cfg["gui_group"]).gr_gid)
                mode = 0o660
            except (KeyError, PermissionError):
                pass
        os.chmod(SOCKET_PATH, mode)
        s.listen(8)
        return s

    # ---------------------------------------------------------------- Bluetooth
    def adapter_props(self):
        adapter = self.bus.get_object("org.bluez", "/org/bluez/hci0")
        return dbus.Interface(adapter, "org.freedesktop.DBus.Properties")

    def set_adapter(self, prop, value):
        self.adapter_props().Set("org.bluez.Adapter1", prop, value)

    def retry(self, fn, tries=25, delay=0.4):
        """Reintenta mientras BlueZ responda Busy / NotReady / InProgress."""
        for i in range(tries):
            try:
                return fn()
            except dbus.DBusException as err:
                name = err.get_dbus_name() or ""
                if i == tries - 1 or not name.endswith(("Busy", "NotReady", "InProgress")):
                    raise
                time.sleep(delay)

    def write_if_changed(self, path, text):
        try:
            with open(path) as f:
                if f.read() == text:
                    return False
        except OSError:
            pass
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        return True

    def activate(self):
        if self.active:
            return
        self.log("Activando modo mando...")
        changed = self.write_if_changed(BT_CONF, BT_CONF_TEXT)
        changed |= self.write_if_changed(DROPIN, DROPIN_TEXT)
        run(["systemctl", "daemon-reload"])
        # Reiniciamos bluetoothd siempre: asi arranca limpio con nuestra configuracion
        run(["systemctl", "restart", "bluetooth"])
        self.bus = dbus.SystemBus()
        for _ in range(50):
            try:
                self.adapter_props().Get("org.bluez.Adapter1", "Address")
                break
            except dbus.DBusException:
                time.sleep(0.2)
        else:
            self.log("ERROR: el adaptador Bluetooth no aparecio.")
            return
        # Tras reiniciar, bluetoothd tarda un poco en encender el adaptador y
        # responde "Busy" mientras tanto: esperamos y reintentamos.
        self.retry(lambda: self.set_adapter("Powered", dbus.Boolean(True)))
        for _ in range(50):
            if bool(self.adapter_props().Get("org.bluez.Adapter1", "Powered")):
                break
            time.sleep(0.2)
        self.retry(lambda: self.set_adapter("Alias", dbus.String("Xbox Wireless Controller")))
        self.retry(lambda: self.set_adapter("Pairable", dbus.Boolean(True)))
        self.retry(lambda: self.set_adapter("Discoverable", dbus.Boolean(False)))
        manager = dbus.Interface(self.bus.get_object("org.bluez", "/org/bluez"),
                                 "org.bluez.ProfileManager1")
        self.retry(lambda: manager.RegisterProfile(PROFILE_PATH, HID_UUID, {
            "ServiceRecord": SDP_RECORD, "Role": "server",
            "RequireAuthentication": dbus.Boolean(False),
            "RequireAuthorization": dbus.Boolean(False),
        }))
        self.ensure_class()
        # Sin modos de ahorro (sniff/hold/park): anaden decenas de ms de latencia.
        run(["hciconfig", "hci0", "lp", "RSWITCH"], timeout=5)
        try:
            with open("/sys/kernel/debug/bluetooth/hci0/idle_timeout", "w") as f:
                f.write("0")  # que el kernel no entre solo en sniff al estar inactivo
        except OSError:
            pass
        self.agent = subprocess.Popen(["bt-agent", "-c", "NoInputNoOutput"],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.ctrl_srv = self.listen(PSM_CTRL)
        self.intr_srv = self.listen(PSM_INTR)
        self.active = True
        self.log("Modo mando ACTIVO.")
        if self.cfg.get("host"):
            self.schedule_reconnect(tries=3, delay=1)

    def cleanup_partial(self):
        """Deshace una activacion que fallo a medias (sin tocar la config de bluetoothd)."""
        for s in (self.ctrl_srv, self.intr_srv):
            if s:
                s.close()
        self.ctrl_srv = self.intr_srv = None
        if self.agent:
            self.agent.terminate()
            self.agent = None
        try:
            dbus.Interface(self.bus.get_object("org.bluez", "/org/bluez"),
                           "org.bluez.ProfileManager1").UnregisterProfile(PROFILE_PATH)
        except Exception:
            pass

    def deactivate(self):
        if not self.active:
            return
        self.log("Desactivando modo mando...")
        self.close_session()
        for s in (self.ctrl_srv, self.intr_srv):
            if s:
                s.close()
        self.ctrl_srv = self.intr_srv = None
        try:
            dbus.Interface(self.bus.get_object("org.bluez", "/org/bluez"),
                           "org.bluez.ProfileManager1").UnregisterProfile(PROFILE_PATH)
        except dbus.DBusException:
            pass
        if self.agent:
            self.agent.terminate()
            self.agent = None
        for path in (DROPIN, BT_CONF):
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
        run(["systemctl", "daemon-reload"])
        run(["systemctl", "restart", "bluetooth"])
        self.active = False
        self.pairing_until = 0
        self.reconnect_tries = 0
        self.log("Bluetooth restaurado a la normalidad.")

    def ensure_class(self):
        """Comprueba que el adaptador se anuncia como gamepad (0x__0508)."""
        out = run(["hciconfig", "hci0", "class"], timeout=5)
        m = re.search(r"Class: 0x([0-9a-fA-F]{6})", out.stdout if out else "")
        if m and m.group(1)[2:].lower() == "0508":
            self.log(f"Clase Bluetooth: 0x{m.group(1)} (gamepad)")
            return
        run(["hciconfig", "hci0", "class", "0x002508"], timeout=5)
        out = run(["hciconfig", "hci0", "class"], timeout=5)
        m = re.search(r"Class: 0x([0-9a-fA-F]{6})", out.stdout if out else "")
        self.log("Clase Bluetooth:", "0x" + m.group(1) if m else "desconocida")

    def tune_link(self, addr):
        """Mantiene el enlace con la TV siempre 'despierto' para minimizar la latencia."""
        run(["hcitool", "lp", addr, "RSWITCH"], timeout=5)
        out = run(["hcitool", "con"], timeout=5)
        m = re.search(addr + r" handle (\d+)", out.stdout if out else "")
        if m:
            h = int(m.group(1))
            # HCI Exit Sniff Mode (OGF 0x02, OCF 0x0004); si no estaba en sniff, no hace nada
            run(["hcitool", "cmd", "0x02", "0x0004", f"0x{h & 0xFF:02x}", f"0x{h >> 8:02x}"],
                timeout=5)
            if self.cfg.get("bt_qos", True):
                # HCI QoS Setup (OGF 0x02, OCF 0x0007): servicio garantizado con latencia de
                # 1250 us -> el chip atiende este enlace lo antes posible (mismo truco que usan
                # los mandos/ratones de juego). Si el chip no lo admite, no pasa nada.
                le32 = lambda v: [f"0x{(v >> (8 * i)) & 0xFF:02x}" for i in range(4)]
                run(["hcitool", "cmd", "0x02", "0x0007", f"0x{h & 0xFF:02x}", f"0x{h >> 8:02x}",
                     "0x00", "0x02"] + le32(2000) + le32(0xFFFFFFFF) + le32(1250) + le32(0xFFFFFFFF),
                    timeout=5)
        lp = run(["hcitool", "lp", addr], timeout=5)
        role = re.search(addr + r".*?lm (\w+)", out.stdout if out else "")
        self.log("Enlace optimizado:",
                 (lp.stdout.strip() if lp and lp.stdout.strip() else "?"),
                 f"(rol: {role.group(1).lower()})" if role else "")

    def listen(self, psm):
        s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET, socket.BTPROTO_L2CAP)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((socket.BDADDR_ANY, psm))
        s.listen(1)
        return s

    def start_pairing(self):
        if not self.active:
            self.activate()
        self.pairing_until = time.time() + 180
        p = self.adapter_props()
        p.Set("org.bluez.Adapter1", "Pairable", dbus.Boolean(True))
        p.Set("org.bluez.Adapter1", "Discoverable", dbus.Boolean(True))
        self.log("Modo emparejamiento (3 min): en la TV busca 'Xbox Wireless Controller'.")

    def stop_pairing(self):
        self.pairing_until = 0
        if self.active:
            try:
                self.adapter_props().Set("org.bluez.Adapter1", "Discoverable", dbus.Boolean(False))
            except dbus.DBusException:
                pass

    def device_name(self, addr):
        try:
            path = "/org/bluez/hci0/dev_" + addr.replace(":", "_")
            props = dbus.Interface(self.bus.get_object("org.bluez", path),
                                   "org.freedesktop.DBus.Properties")
            return str(props.Get("org.bluez.Device1", "Alias"))
        except dbus.DBusException:
            return addr

    # ---------------------------------------------------------------- sesion con la TV
    def session_started(self, ctrl, intr, addr):
        self.close_session(quiet=True)
        self.ctrl, self.intr, self.host_addr = ctrl, intr, addr
        self.reconnect_tries = 0
        self.bt_rtt.clear()
        name = self.device_name(addr)
        self.cfg["host"] = {"addr": addr, "name": name}
        self.save_config()
        if self.pairing_until:
            self.stop_pairing()
        self.log(f"Conectado a {name} ({addr}).")
        self.tune_link(addr)
        self.send_report()

    def close_session(self, quiet=False, unplug=False):
        if not self.ctrl and not self.intr:
            return
        if unplug and self.ctrl:
            try:
                self.ctrl.send(b"\x15")  # HID_CONTROL: VIRTUAL_CABLE_UNPLUG
            except OSError:
                pass
        for s in (self.ctrl, self.intr):
            try:
                s.close()
            except Exception:
                pass
        self.ctrl = self.intr = None
        self.rumble(0, 0, 0)
        if not quiet:
            self.log("Sesion con la TV cerrada.")

    def schedule_reconnect(self, tries=3, delay=0):
        if not self.active or not self.cfg.get("host") or self.ctrl:
            return
        self.reconnect_tries = tries
        self.next_reconnect = time.time() + delay

    def connect_thread(self, addr):
        def attempt():
            ctrl = intr = None
            try:
                ctrl = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET,
                                     socket.BTPROTO_L2CAP)
                ctrl.settimeout(10)
                ctrl.connect((addr, PSM_CTRL))
                intr = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET,
                                     socket.BTPROTO_L2CAP)
                intr.settimeout(10)
                intr.connect((addr, PSM_INTR))
                ctrl.settimeout(None)
                intr.settimeout(None)
                self.results.put(("connected", ctrl, intr, addr))
            except OSError as err:
                for s in (ctrl, intr):
                    if s:
                        s.close()
                self.results.put(("failed", str(err)))
            self.wake()
        self.connecting = True
        threading.Thread(target=attempt, daemon=True).start()

    def disconnect_device(self, addr):
        try:
            path = "/org/bluez/hci0/dev_" + addr.replace(":", "_")
            dbus.Interface(self.bus.get_object("org.bluez", path),
                           "org.bluez.Device1").Disconnect()
        except dbus.DBusException:
            pass

    def forget(self):
        host = self.cfg.get("host")
        self.close_session(unplug=True)
        if host and self.bus:
            try:
                adapter = dbus.Interface(self.bus.get_object("org.bluez", "/org/bluez/hci0"),
                                         "org.bluez.Adapter1")
                adapter.RemoveDevice("/org/bluez/hci0/dev_" + host["addr"].replace(":", "_"))
            except dbus.DBusException:
                pass
        self.cfg["host"] = None
        self.reconnect_tries = 0
        self.save_config()
        self.log("TV olvidada.")

    def handle_control(self, data):
        msg_type, param = data[0] >> 4, data[0] & 0x0F
        if msg_type == 0x1:
            if param == 0x5:
                self.log("La TV pidio desemparejar (virtual cable unplug).")
                return False
            return True
        if msg_type == 0x4:
            self.ctrl.send(b"\xa1\x01" + self.make_report())
        elif msg_type == 0x5:
            if param & 0x3 == 0x2:     # SET_REPORT de salida = vibracion
                self.handle_output(data[1:])
            self.ctrl.send(b"\x00")
        elif msg_type == 0x6:
            self.ctrl.send(b"\xa0\x01")
        elif msg_type == 0x8:
            self.ctrl.send(b"\xa0\x00")
        elif msg_type in (0x7, 0x9):
            self.ctrl.send(b"\x00")
        else:
            self.ctrl.send(b"\x03")
        return True

    def handle_output(self, payload):
        """Report de salida 3 del Xbox: enable, LT, RT, fuerte, debil, duracion, retardo, repetir."""
        if len(payload) < 7 or payload[0] != 0x03:
            return
        enable, _lt, _rt, strong, weak, duration = payload[1:7]
        loops = payload[8] if len(payload) > 8 else 0
        if enable == 0:
            strong = weak = 0
        ms = 30000 if duration == 255 else max(50, duration * 10 * (loops + 1))
        self.last_rumble = {"strong": strong, "weak": weak, "time": time.time()}
        self.rumble(strong, weak, ms)

    def rumble(self, strong, weak, ms):
        """strong/weak en 0..100."""
        if self.source() == "app":
            # El Kishi no tiene motor: vibra el telefono
            on = self.cfg.get("rumble", True)
            k = self.cfg.get("rumble_strength", 100) / 100
            self.app_send(APP_MAGIC + b"V" + struct.pack(
                "<BBH", int(min(strong, 100) * k) if on else 0,
                int(min(weak, 100) * k) if on else 0, min(ms, 65535)))
            return
        if not self.pad or self.source() != "usb":
            return
        try:
            if self.ff_id is not None:
                self.pad.erase_effect(self.ff_id)
                self.ff_id = None
            if not self.cfg.get("rumble", True) or (strong == 0 and weak == 0):
                return
            k = 0xFFFF * self.cfg.get("rumble_strength", 100) / 10000
            effect = ff.Effect(
                ec.FF_RUMBLE, -1, 0, ff.Trigger(0, 0), ff.Replay(min(ms, 65535), 0),
                ff.EffectType(ff_rumble_effect=ff.Rumble(
                    strong_magnitude=int(min(strong, 100) * k),
                    weak_magnitude=int(min(weak, 100) * k))))
            self.ff_id = self.pad.upload_effect(effect)
            self.pad.write(ec.EV_FF, self.ff_id, 1)
        except OSError as err:
            self.log("No se pudo hacer vibrar el control:", err)

    def bits(self):
        return dict(XBOX_BUTTON_BITS, **self.cfg.get("button_bits", {}))

    def profile(self):
        if self.source() == "app":
            return "xbox"
        if self.source() == "phone":
            return self.phone_status.get("profile", "pro")
        return "pro"

    def mapping(self, profile=None):
        return self.cfg["mapping_xbox" if (profile or self.profile()) == "xbox" else "mapping"]

    def make_report(self):
        return self.state.report(self.mapping(), self.bits(), self.test)

    def send_report(self, event_time=None):
        if not self.intr:
            self.report_pending = False
            return
        try:
            self.intr.send(b"\xa1\x01" + self.make_report(), socket.MSG_DONTWAIT)
        except BlockingIOError:
            # El enlace va atascado (interferencia): descartar este report en vez de
            # bloquear todo el servicio; el siguiente lleva el estado completo.
            self.dropped_reports += 1
            self.report_pending = True   # reintentar en unos ms (no perder un boton soltado)
            return
        except OSError as err:
            self.log("Error enviando a la TV:", err)
            self.close_session()
            self.schedule_reconnect(tries=3, delay=2)
            return
        self.report_pending = False
        now = time.time()
        self.sent_times.append(now)
        if event_time:
            self.lat_bridge.append((now - event_time) * 1000)

    # ---------------------------------------------------------------- Pro Controller
    def find_pad(self):
        for path in evdev.list_devices():
            try:
                d = evdev.InputDevice(path)
            except OSError:
                continue
            if "Pro Controller" in d.name and "IMU" not in d.name:
                self.log(f"Pro Controller detectado ({d.path}).")
                self.ff_id = None
                return d
            d.close()
        return None

    def read_pad(self):
        try:
            events = list(self.pad.read())
        except OSError:
            self.log("Pro Controller desconectado.")
            self.pad = None
            self.state = PadState()
            self.send_report()
            return
        self.process_events(events)

    def source(self):
        return self.cfg.get("source", "usb")

    def process_events(self, events, phone=False):
        """Aplica eventos del control (USB o telefono) y manda el report a la TV."""
        changed = False
        home_pressed = False
        self.pad_last_event = time.time()
        for e in events:
            if e.type == ec.EV_SYN and e.code == ec.SYN_REPORT:
                self.pad_syn_times.append(e.timestamp())
                if changed:
                    # Por telefono el reloj es otro: medimos desde que llego a la laptop
                    self.send_report(e.arrival if phone else e.timestamp())
                    changed = False
            elif self.state.update(e):
                changed = True
                if e.type == ec.EV_KEY:
                    name = code_name(e.code)
                    if name not in self.mapping() and name not in self.unknown_keys:
                        self.unknown_keys.add(name)
                        self.log(f"Boton sin mapear recibido: {name} (codigo {e.code})")
                if e.type == ec.EV_KEY and e.code == ec.BTN_MODE and e.value == 1:
                    home_pressed = True
        if changed:
            self.send_report()
        # HOME con la TV desconectada = intentar reconectar (como un mando de verdad)
        if home_pressed and self.active and not self.ctrl and not self.connecting:
            self.log("HOME pulsado: intentando reconectar con la TV...")
            self.schedule_reconnect(tries=2)

    # ---------------------------------------------------------------- telefono (ADB)
    def pad_name(self):
        if self.source() == "app":
            a = self.app
            if a.get("last") and time.time() - a["last"] < 2:
                return f"{a.get('pad') or 'Mando'} vía app ({a.get('model') or a.get('device')}, WiFi)"
            return None
        if self.source() == "phone":
            ph = self.phone_status
            if ph["state"] != "ok":
                return None
            via = "WiFi" if ph.get("transport") == "wifi" else "USB"
            return f"{ph.get('device', 'Mando')} vía {ph.get('model', 'teléfono')} ({via})"
        return self.pad.name if self.pad else None

    def adb(self, *args, timeout=10, serial=None):
        serial = serial or self.phone_serial
        return run(["adb", *(["-s", serial] if serial else []), *args],
                   timeout=timeout, env=ADB_ENV)

    def set_phone(self, state, **extra):
        if self.phone_status.get("state") != state:
            msgs = {"no_adb": "ADB no esta instalado.",
                    "no_device": "Esperando al telefono (USB, o WiFi si esta activado).",
                    "unauthorized": "Acepta 'Permitir depuracion USB' en el telefono.",
                    "no_controller": "Telefono listo; conecta o empareja un mando al telefono.",
                    "ok": "Leyendo el mando desde el telefono."}
            if state in msgs:
                self.log("Telefono:", msgs[state])
        self.phone_status = {"state": state, **extra}

    def ensure_phone_helper(self):
        """Copia padgrab al telefono si falta o cambio. Devuelve True si esta listo."""
        local = local_helper()
        if not local:
            return False
        import hashlib
        with open(local, "rb") as f:
            want = hashlib.sha1(f.read()).hexdigest()
        out = self.adb("shell", "sha1sum", PHONE_HELPER)
        if out and out.stdout.split()[:1] == [want]:
            return True
        push = self.adb("push", local, PHONE_HELPER, timeout=30)
        chmod = self.adb("shell", "chmod", "755", PHONE_HELPER)
        if push and push.returncode == 0 and chmod and chmod.returncode == 0:
            self.log("Telefono: programa auxiliar instalado en el telefono.")
            return True
        self.log("Telefono: no se pudo copiar el programa auxiliar; uso getevent.")
        return False

    def adb_devices(self):
        out = run(["adb", "devices"], timeout=10, env=ADB_ENV)
        return [ln.split("\t") for ln in (out.stdout if out else "").splitlines()[1:]
                if "\t" in ln]

    def pick_phone(self):
        """Elige el telefono: por USB si esta enchufado; si no, por WiFi. -> (serial, estado, via)"""
        rows = self.adb_devices()
        usb = [r for r in rows if ":" not in r[0]]
        ip = self.cfg.get("phone_wifi_ip")
        wifi_serial = f"{ip}:5555" if ip else None
        if usb:
            return usb[0][0], usb[0][1], "usb"
        wifi = [r for r in rows if r[0] == wifi_serial]
        if not wifi and wifi_serial:
            run(["adb", "connect", wifi_serial], timeout=6, env=ADB_ENV)
            wifi = [r for r in self.adb_devices() if r[0] == wifi_serial]
        if wifi:
            return wifi[0][0], wifi[0][1], "wifi"
        return None, None, None

    def enable_phone_wifi(self):
        """Con el telefono por USB: activa ADB por WiFi (puerto 5555) y guarda su IP."""
        usb = [r for r in self.adb_devices() if ":" not in r[0] and r[1] == "device"]
        if not usb:
            raise RuntimeError("Conecta el teléfono por USB (con la Depuración USB activada) "
                               "para activar el WiFi.")
        serial = usb[0][0]
        out = self.adb("shell", "ip", "-4", "addr", "show", "wlan0", serial=serial)
        m = re.search(r"inet (\d+\.\d+\.\d+\.\d+)", out.stdout if out else "")
        if not m:
            raise RuntimeError("El teléfono no está conectado a ninguna red WiFi.")
        ip = m.group(1)
        self.adb("tcpip", "5555", serial=serial)
        self.cfg["phone_wifi_ip"] = ip
        self.save_config()
        self.log(f"Telefono: ADB por WiFi activado en {ip}. Ya puedes desenchufar el cable.")
        self.restart_phone_stream()

    def restart_phone_stream(self):
        proc = self.phone_proc
        if proc and proc.poll() is None:
            proc.terminate()

    @staticmethod
    def axis_plan(abs_info):
        """Como llevar los ejes de un mando a los del report: {codigo: (canonico, tipo, min, max)}.

        Sticks -> ABS_X/Y (izq.) y ABS_RX/RY (der.); gatillos -> ABS_BRAKE (LT) / ABS_GAS (RT).
        Mandos Android tipicos (Kishi) usan Z/RZ para el stick derecho y BRAKE/GAS para gatillos;
        otros (xpad) usan RX/RY para el stick y Z/RZ para los gatillos.
        """
        plan = {}

        def add(src, canon, kind):
            if src in abs_info:
                plan[src] = (canon, kind) + tuple(abs_info[src])

        add(ec.ABS_X, ec.ABS_X, "stick")
        add(ec.ABS_Y, ec.ABS_Y, "stick")
        if ec.ABS_RX in abs_info and ec.ABS_RY in abs_info:
            add(ec.ABS_RX, ec.ABS_RX, "stick")
            add(ec.ABS_RY, ec.ABS_RY, "stick")
            lt, rt = ((ec.ABS_Z, ec.ABS_RZ) if ec.ABS_Z in abs_info
                      else (ec.ABS_BRAKE, ec.ABS_GAS))
        else:
            add(ec.ABS_Z, ec.ABS_RX, "stick")
            add(ec.ABS_RZ, ec.ABS_RY, "stick")
            lt, rt = ec.ABS_BRAKE, ec.ABS_GAS
        add(lt, ec.ABS_BRAKE, "trigger")
        add(rt, ec.ABS_GAS, "trigger")
        return plan

    def phone_loop(self):
        """Lee el mando conectado al telefono (USB o WiFi) via ADB."""
        while self.running:
            if self.source() != "phone":
                if self.phone_status["state"] != "off":
                    self.phone_status = {"state": "off"}
                time.sleep(1)
                continue
            if not shutil.which("adb"):
                self.set_phone("no_adb")
                time.sleep(5)
                continue
            serial, state, via = self.pick_phone()
            if not serial:
                self.set_phone("no_device")
                time.sleep(2)
                continue
            if state != "device":
                self.set_phone("unauthorized" if state == "unauthorized" else "no_device")
                time.sleep(2)
                continue
            self.phone_serial = serial
            mo = self.adb("shell", "getprop", "ro.product.model")
            model = (mo.stdout.strip() if mo else "") or "teléfono"
            info = self.adb("shell", "getevent", "-p")
            devs = parse_getevent_devices(info.stdout if info else "")
            pads = [d for d in devs if d["keys"] & {0x130, 0x131} and "IMU" not in d["name"]]
            names = [d["name"] for d in pads]
            if not pads:
                self.set_phone("no_controller", model=model, transport=via, controllers=[])
                time.sleep(2)
                continue
            wanted = self.cfg.get("phone_controller")
            dev = next((d for d in pads if d["name"] == wanted), pads[0])
            # Botones de sistema del mismo mando (p.ej. Captura del Kishi = Encendido+Volumen):
            # tambien se reservan para que no apaguen la pantalla ni hagan capturas.
            extra = [d for d in devs if d["name"] == dev["name"] + " Consumer Control"]
            paths = [dev["path"]] + [d["path"] for d in extra]
            plan = self.axis_plan(dev["abs"])
            if self.ensure_phone_helper():
                # padgrab agarra el mando en exclusiva: Android deja de recibir sus botones
                cmd = ["adb", "-s", serial, "shell", PHONE_HELPER, *paths]
            else:
                # Plan B: getevent (el telefono tambien reaccionara a los botones).
                # -tt fuerza una terminal: asi getevent entrega cada linea al instante
                cmd = ["adb", "-s", serial, "shell", "-tt", "getevent", "-t", dev["path"]]
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, env=ADB_ENV)
            self.phone_proc = proc
            self.set_phone("ok", model=model, device=dev["name"], grabbed=False, transport=via,
                           controllers=names, profile=profile_for(dev["name"]),
                           ip=serial.split(":")[0] if via == "wifi" else None)
            self.log(f"Telefono: usando '{dev['name']}' por {via.upper()}.")
            batch, grabs = [], []
            for line in proc.stdout:
                if (self.source() != "phone" or not self.running
                        or self.cfg.get("phone_controller") != wanted):
                    break
                if line.startswith("GRAB "):
                    grabs.append(line.startswith("GRAB ok"))
                    ok = all(grabs)
                    self.phone_status["grabbed"] = ok
                    if len(grabs) == len(paths):
                        self.log("Telefono: mando reservado en exclusiva (el telefono ya no "
                                 "reacciona a sus botones)." if ok else
                                 "Telefono: no se pudo reservar el mando del todo.")
                    continue
                m = GETEVENT_LINE.search(line)
                if not m:
                    continue
                t, c, v = int(m.group(2), 16), int(m.group(3), 16), int(m.group(4), 16)
                if v >= 1 << 31:
                    v -= 1 << 32
                if t == ec.EV_ABS:
                    if c in plan:
                        canon, kind, lo, hi = plan[c]
                        if kind == "stick":
                            v = scale_axis(v, lo, hi)
                        else:
                            v = int(max(0, min(1023, (v - lo) * 1023 / max(1, hi - lo))))
                        c = canon
                    elif c not in (ec.ABS_HAT0X, ec.ABS_HAT0Y):
                        continue
                batch.append(PhoneEvent(t, c, v, float(m.group(1)), time.time()))
                if t == ec.EV_SYN and c == ec.SYN_REPORT:
                    self.phone_q.put(batch)
                    batch = []
                    self.wake()
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
            self.phone_q.put("reset")   # el bucle principal suelta todos los botones
            self.wake()
            if self.source() == "phone" and self.running:
                if self.cfg.get("phone_controller") == wanted:
                    self.log("Telefono: se perdio la conexion con el mando o el telefono.")
                    self.phone_status = {"state": "lost"}
                time.sleep(1)

    def phone_ping_loop(self):
        """Por WiFi: ping al telefono (5 por segundo). Mide la red y evita que el WiFi del
        telefono entre en ahorro de energia, que provoca picos de latencia."""
        while self.running:
            ph = self.phone_status
            ip = ph.get("ip") if ph.get("state") == "ok" and ph.get("transport") == "wifi" else None
            if not ip or self.source() != "phone":
                time.sleep(1)
                continue
            try:
                proc = subprocess.Popen(["stdbuf", "-oL", "ping", "-n", "-i", "0.2", ip],
                                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, text=True)
            except OSError:
                time.sleep(10)
                continue
            for line in proc.stdout:
                m = re.search(r"time=([\d.]+) ms", line)
                if m:
                    self.wifi_rtt.append(float(m.group(1)))
                    self.wifi_last_sample = time.time()
                cur = self.phone_status
                if cur.get("ip") != ip or cur.get("state") != "ok" or not self.running:
                    break
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()

    # ---------------------------------------------------------------- app del telefono (UDP)
    def open_app_socket(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", APP_PORT))
        s.setblocking(False)
        if not self.cfg.get("app_pair_code"):
            self.cfg["app_pair_code"] = f"{secrets.randbelow(10**6):06d}"
            self.pending_save = True
        return s

    def app_send(self, payload, addr=None):
        addr = addr or self.app.get("addr")
        if addr:
            try:
                self.app_sock.sendto(payload, addr)
            except OSError:
                pass

    def app_reply_json(self, kind, obj, addr):
        self.app_send(APP_MAGIC + kind + json.dumps(obj, separators=(",", ":")).encode(), addr)

    def handle_app_packet(self):
        try:
            data, addr = self.app_sock.recvfrom(2048)
        except (BlockingIOError, OSError):
            return
        if len(data) < 4 or data[:3] != APP_MAGIC:
            return
        kind, now = data[3:4], time.time()
        if kind == b"D":   # descubrimiento: la app busca la laptop en la red
            self.app_reply_json(b"H", {"name": socket.gethostname(), "v": 1}, addr)
            return
        if kind == b"P":   # emparejar con el codigo de 6 digitos
            self.app_pair_attempts = [t for t in self.app_pair_attempts if now - t < 60]
            if len(self.app_pair_attempts) >= 8:
                self.app_reply_json(b"A", {"ok": False, "error": "Demasiados intentos; "
                                           "espera un minuto."}, addr)
                return
            self.app_pair_attempts.append(now)
            try:
                req = json.loads(data[4:])
            except ValueError:
                return
            if str(req.get("code", "")).strip() != self.cfg.get("app_pair_code"):
                self.app_reply_json(b"A", {"ok": False, "error": "Código incorrecto."}, addr)
                return
            token = secrets.token_hex(8)
            self.cfg.setdefault("app_tokens", []).append(
                {"token": token, "device": str(req.get("device", "teléfono"))[:60],
                 "added": time.strftime("%Y-%m-%d")})
            self.save_config()
            self.log(f"App emparejada: {req.get('device', 'teléfono')} ({addr[0]}).")
            self.app_reply_json(b"A", {"ok": True, "token": token,
                                       "name": socket.gethostname()}, addr)
            return
        tok = data[4:12].hex()
        entry = next((t for t in self.cfg.get("app_tokens", []) if t["token"] == tok), None)
        if not entry:
            self.app_send(APP_MAGIC + b"E", addr)    # no emparejada (o se revoco)
            return
        if kind == b"Q":   # ping de la app: responder al instante con lo mismo
            self.app_send(APP_MAGIC + b"R" + data[12:], addr)
            return
        self.app.update(addr=addr, last=now, device=entry["device"])
        if kind == b"I" and len(data) >= APP_INPUT.size:
            self.apply_app_input(APP_INPUT.unpack_from(data), now)
        elif kind == b"J":
            try:
                req = json.loads(data[12:])
            except ValueError:
                return
            self.app_reply_json(b"K", self.handle_app_json(req), addr)

    def handle_app_json(self, req):
        cmd = req.get("cmd")
        if "android" in req:   # retraso medido dentro del telefono (kernel -> app)
            self.app.update(android=req["android"], android_p95=req.get("android_p95"))
        if "rtt" in req:   # la app nos cuenta su ping medido
            self.app.update(rtt=req.get("rtt"), rtt_p95=req.get("rtt_p95"), rtt_time=time.time())
        if req.get("model"):
            self.app["model"] = str(req["model"])[:60]
        if req.get("pad"):
            self.app["pad"] = str(req["pad"])[:60]
        if cmd == "set_mapping":
            self.cfg["mapping_xbox"] = {str(k): str(v) for k, v in req["mapping"].items()}
            self.save_config()
            self.send_report()
        elif cmd == "use_app":
            self.cfg["source"] = "app"
            self.save_config()
            self.log("Fuente del control: app del telefono (pedido desde la app).")
            self.restart_phone_stream()
            self.state = PadState()
            self.send_report()
        elif cmd == "test_rumble":
            self.rumble(80, 80, 600)
        elif cmd == "set_rumble":
            self.cfg["rumble"] = bool(req.get("on", True))
            self.save_config()
        lat = self.latency()
        host = self.cfg.get("host")
        return {
            "tv": "off" if not self.active else "connected" if self.ctrl else "waiting",
            "tv_name": host["name"] if host else None,
            "source": self.source(),
            "mapping": self.cfg["mapping_xbox"],
            "rumble": self.cfg.get("rumble", True),
            "latency": {k: round(v, 1) for k, v in lat.items() if isinstance(v, (int, float))},
        }

    def apply_app_input(self, f, arrival):
        _magic, _tok, _seq, t_event, flags, buttons, lx, ly, rx, ry, lt, rt, hx, hy = f
        if self.source() != "app":
            return
        names = {n for i, n in enumerate(APP_BUTTONS) if buttons >> i & 1}
        if ("BTN_MODE" in names and "BTN_MODE" not in self.state.pressed
                and self.active and not self.ctrl and not self.connecting):
            self.log("HOME pulsado: intentando reconectar con la TV...")
            self.schedule_reconnect(tries=2)
        st = self.state
        st.pressed = names
        st.axes.update({ec.ABS_X: lx, ec.ABS_Y: ly, ec.ABS_RX: rx, ec.ABS_RY: ry})
        st.triggers.update({ec.ABS_BRAKE: min(lt, 1023), ec.ABS_GAS: min(rt, 1023)})
        st.hat_x, st.hat_y = max(-1, min(1, hx)), max(-1, min(1, hy))
        self.pad_last_event = arrival
        report = self.make_report()
        if flags & 1:   # paquete provocado por un cambio real del mando
            self.pad_syn_times.append(t_event / 1000)
        if report != self.app_last_report or flags & 1:
            self.app_last_report = report
            self.send_report(arrival)

    # ---------------------------------------------------------------- latencia
    def ping_loop(self):
        """Ping L2CAP continuo a la TV mientras haya conexion (1 por segundo)."""
        while self.running:
            addr = self.host_addr if self.ctrl else None
            if not addr:
                time.sleep(1)
                continue
            try:
                proc = subprocess.Popen(["stdbuf", "-oL", "l2ping", "-s", "16", "-d", "1", "-t", "3", addr],
                                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, text=True)
            except OSError as err:
                self.log("No se pudo medir el Bluetooth:", err)
                time.sleep(10)
                continue
            fails = 0
            for line in proc.stdout:
                m = re.search(r"time ([\d.]+)ms", line)
                if m:
                    self.bt_rtt.append(float(m.group(1)))
                    self.bt_last_sample = time.time()
                elif "no response" in line.lower() or "error" in line.lower():
                    fails += 1
                    if fails <= 2:
                        self.log("Ping Bluetooth:", line.strip())
                if not self.ctrl or self.host_addr != addr or not self.running:
                    break
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
            time.sleep(2)

    def latency(self):
        lat = {}
        if self.lat_bridge:
            vals = sorted(self.lat_bridge)
            lat["bridge_avg"] = statistics.fmean(vals)
            lat["bridge_p95"] = vals[int(len(vals) * 0.95) - 1] if len(vals) > 1 else vals[0]
        syn = list(self.pad_syn_times)
        if len(syn) > 10 and time.time() - self.pad_last_event < 2:
            gaps = [b - a for a, b in zip(syn, syn[1:]) if 0 < b - a < 0.1]
            if gaps:
                lat["pad_interval"] = statistics.median(gaps) * 1000
        if self.bt_rtt and self.ctrl and time.time() - self.bt_last_sample < 10:
            lat["bt_rtt"] = statistics.median(self.bt_rtt)
            lat["bt_rtt_min"] = min(self.bt_rtt)
        now = time.time()
        lat["send_rate"] = sum(1 for t in self.sent_times if now - t < 1)
        if self.source() == "app":
            a = self.app
            # Kishi -> telefono por USB (~1 ms) + Android hasta la app (medido por la app)
            est = 1.0 + float(a.get("android") or 0)
            if a.get("android") is not None:
                lat["android"] = float(a["android"])
                lat["android_p95"] = float(a.get("android_p95") or a["android"])
            if a.get("rtt") is not None and now - a.get("rtt_time", 0) < 5:
                lat["wifi_rtt"] = float(a["rtt"])
                lat["wifi_rtt_p95"] = float(a.get("rtt_p95") or a["rtt"])
                est += lat["wifi_rtt"] / 2
            else:
                est += 3.0
            lat["phone_est"] = est
        elif self.source() == "phone":
            ph = self.phone_status
            # Mando -> telefono: Bluetooth (~3 ms, Pro Controller) o USB (~1 ms, Kishi)
            est = 3.0 if ph.get("profile", "pro") == "pro" else 1.0
            if (ph.get("transport") == "wifi" and self.wifi_rtt
                    and time.time() - self.wifi_last_sample < 5):
                vals = sorted(self.wifi_rtt)
                lat["wifi_rtt"] = statistics.median(vals)
                lat["wifi_rtt_p95"] = vals[max(0, int(len(vals) * 0.95) - 1)]
                est += lat["wifi_rtt"] / 2
            else:
                est += 1.5   # ADB por cable USB
            lat["phone_est"] = est
        if "pad_interval" in lat and "bridge_avg" in lat and "bt_rtt" in lat:
            lat["total"] = (lat["pad_interval"] / 2 + lat["bridge_avg"] + lat["bt_rtt"] / 2
                            + lat.get("phone_est", 0))
        return lat

    # ---------------------------------------------------------------- IPC con la app
    def status(self):
        host = self.cfg.get("host")
        if not self.active:
            state = "off"
        elif self.ctrl:
            state = "connected"
        elif self.pairing_until:
            state = "pairing"
        elif self.connecting:
            state = "connecting"
        else:
            state = "waiting"
        return {
            "state": state,
            "active": self.active,
            "host": host,
            "pad": self.pad_name(),
            "source": self.source(),
            "profile": self.profile(),
            "phone": self.phone_status,
            "app": {"connected": bool(self.app.get("last") and time.time() - self.app["last"] < 2),
                    "device": self.app.get("model") or self.app.get("device"),
                    "ip": self.app["addr"][0] if self.app.get("addr") else None,
                    "paired": [t["device"] for t in self.cfg.get("app_tokens", [])],
                    "code": self.cfg.get("app_pair_code")},
            "pressed": sorted(self.state.pressed),
            "pairing_left": max(0, int(self.pairing_until - time.time())) if self.pairing_until else 0,
            "config": {k: self.cfg.get(k) for k in ("mapping", "mapping_xbox", "auto_start",
                                                     "rumble", "rumble_strength", "source",
                                                     "phone_wifi_ip", "phone_controller")},
            "bits": self.bits(),
            "wifi_warning": wifi_warning(),
            "latency": self.latency(),
            "last_rumble": self.last_rumble,
            "log": list(self.logs)[-60:],
        }

    def handle_ipc(self, conn):
        try:
            conn.settimeout(2)
            data = b""
            while not data.endswith(b"\n"):
                chunk = conn.recv(65536)
                if not chunk:
                    break
                data += chunk
            req = json.loads(data or b"{}")
            cmd = req.get("cmd")
            if cmd == "activate":
                try:
                    self.activate()
                except Exception:
                    self.cleanup_partial()
                    raise
            elif cmd == "deactivate":
                self.deactivate()
            elif cmd == "pair":
                self.start_pairing()
            elif cmd == "stop_pairing":
                self.stop_pairing()
            elif cmd == "connect":
                if not self.active:
                    self.activate()
                self.schedule_reconnect(tries=2)
            elif cmd == "disconnect":
                addr = self.host_addr
                self.reconnect_tries = 0
                self.close_session()
                if addr:
                    self.disconnect_device(addr)
            elif cmd == "forget":
                self.forget()
            elif cmd == "set_mapping":
                key = "mapping_xbox" if req.get("profile", self.profile()) == "xbox" else "mapping"
                self.cfg[key] = {str(k): str(v) for k, v in req["mapping"].items()}
                self.save_config()
                self.send_report()
            elif cmd == "set_option":
                if req["key"] in ("auto_start", "rumble", "rumble_strength", "source", "bt_qos",
                                  "phone_wifi_ip", "phone_controller"):
                    self.cfg[req["key"]] = req["value"]
                    self.save_config()
                    if req["key"] in ("phone_wifi_ip", "phone_controller", "source"):
                        self.restart_phone_stream()   # suelta el mando del telefono si lo tenia
                    if req["key"] == "source":
                        self.log("Fuente del control:", req["value"])
                        self.state = PadState()   # soltar todo al cambiar de fuente
                        self.send_report()
            elif cmd == "phone_enable_wifi":
                self.enable_phone_wifi()
            elif cmd == "app_new_code":
                self.cfg["app_pair_code"] = f"{secrets.randbelow(10**6):06d}"
                self.save_config()
            elif cmd == "app_forget_all":
                self.cfg["app_tokens"] = []
                self.save_config()
                self.log("Se olvidaron todos los telefonos emparejados con la app.")
            elif cmd == "phone_rescan":
                self.restart_phone_stream()
            elif cmd == "test_input":
                t = {k: req[k] for k in ("bit", "hat", "trigger", "back") if k in req}
                t["until"] = time.time() + float(req.get("seconds", 0.6))
                self.test = t
                self.log("Diagnostico: enviando", {k: v for k, v in t.items() if k != "until"})
                self.send_report()
            elif cmd == "set_button_bit":
                bb = self.cfg.setdefault("button_bits", {})
                if req.get("bit"):
                    bb[req["target"]] = int(req["bit"])
                else:
                    bb.pop(req["target"], None)
                self.save_config()
            elif cmd == "reset_button_bits":
                self.cfg["button_bits"] = {}
                self.save_config()
            elif cmd == "test_rumble":
                self.rumble(80, 80, 600)
            resp = self.status() if cmd in (None, "status") else {"ok": True}
        except Exception as err:  # la app nunca debe tumbar el servicio
            self.log("Error en comando:", err)
            resp = {"ok": False, "error": str(err)}
        try:
            conn.sendall(json.dumps(resp).encode() + b"\n")
        except OSError:
            pass
        conn.close()

    # ---------------------------------------------------------------- bucle principal
    def run(self):
        if self.pending_save:
            self.save_config()
        threading.Thread(target=self.ping_loop, daemon=True).start()
        threading.Thread(target=self.phone_loop, daemon=True).start()
        threading.Thread(target=self.phone_ping_loop, daemon=True).start()
        if self.cfg.get("auto_start"):
            try:
                self.activate()
            except Exception as err:
                self.log("No se pudo activar al inicio:", err)
                self.cleanup_partial()
        while self.running:
            now = time.time()
            if not self.pad and now >= self.pad_rescan_at:
                self.pad = self.find_pad()
                self.pad_rescan_at = now + 2
            if self.test and now > self.test["until"]:
                self.test = None
                self.send_report()
            if self.pairing_until and now > self.pairing_until:
                self.log("Fin del modo emparejamiento.")
                self.stop_pairing()
            if (self.reconnect_tries > 0 and not self.connecting and not self.ctrl
                    and now >= self.next_reconnect and self.cfg.get("host")):
                self.reconnect_tries -= 1
                self.log(f"Conectando con {self.cfg['host']['name']}...")
                self.connect_thread(self.cfg["host"]["addr"])

            watch = [self.ipc, self.wake_r, self.app_sock]
            for s in (self.ctrl_srv, self.ctrl, self.intr,
                      self.pad if self.source() == "usb" else None):
                if s:
                    watch.append(s)
            ready, _, _ = select.select(watch, [], [], 0.005 if self.report_pending
                                        else 0.1 if self.test else 0.5)
            if self.report_pending:
                self.send_report()

            for src in ready:
                if src is self.ipc:
                    conn, _ = self.ipc.accept()
                    self.handle_ipc(conn)
                elif src is self.wake_r:
                    try:
                        os.read(self.wake_r, 64)
                    except BlockingIOError:
                        pass
                elif src is self.ctrl_srv:
                    ctrl, addr = self.ctrl_srv.accept()
                    self.log(f"La TV ({addr[0]}) abrio el canal de control.")
                    self.intr_srv.settimeout(10)
                    try:
                        intr, _ = self.intr_srv.accept()
                        self.session_started(ctrl, intr, addr[0])
                    except OSError:
                        self.log("La TV no abrio el canal de datos.")
                        ctrl.close()
                elif src is self.ctrl and self.ctrl:
                    try:
                        data = self.ctrl.recv(64)
                    except OSError:
                        data = b""
                    if not data or not self.handle_control(data):
                        self.close_session()
                        if data:   # la TV pidio desemparejar
                            self.cfg["host"] = None
                            self.save_config()
                        else:
                            self.schedule_reconnect(tries=3, delay=2)
                elif src is self.intr and self.intr:
                    try:
                        data = self.intr.recv(64)
                    except OSError:
                        data = b""
                    if not data:
                        self.close_session()
                        self.schedule_reconnect(tries=3, delay=2)
                    elif data[0] == 0xA2:
                        self.handle_output(data[1:])
                elif src is self.pad and self.pad:
                    self.read_pad()
                elif src is self.app_sock:
                    for _ in range(64):   # vaciar todo lo que haya llegado
                        self.handle_app_packet()

            if (self.source() == "app" and self.app_last_report is not None
                    and time.time() - self.app.get("last", 0) > 0.5):
                # La app dejo de enviar (WiFi caido, pantalla apagada...): soltar todo
                self.app_last_report = None
                self.state = PadState()
                self.send_report()

            while not self.phone_q.empty():
                batch = self.phone_q.get()
                if batch == "reset":
                    self.state = PadState()
                    self.send_report()
                elif self.source() == "phone":
                    self.process_events(batch, phone=True)

            while not self.results.empty():
                res = self.results.get()
                self.connecting = False
                if res[0] == "connected" and self.active:
                    self.session_started(res[1], res[2], res[3])
                elif res[0] == "connected":
                    res[1].close()
                    res[2].close()
                else:
                    self.log("No se pudo conectar:", res[1])
                    self.next_reconnect = time.time() + 5

    def shutdown(self, *_):
        self.running = False
        try:
            self.deactivate()
        finally:
            sys.exit(0)


def main():
    if os.geteuid() != 0:
        sys.exit("El servicio debe ejecutarse como root (lo hace systemd).")
    bridge = Bridge()
    signal.signal(signal.SIGTERM, bridge.shutdown)
    signal.signal(signal.SIGINT, bridge.shutdown)
    bridge.run()


if __name__ == "__main__":
    main()
