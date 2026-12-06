"""Constantes compartidas entre el servicio (daemon.py) y la app (gui.py)."""

import os

SOCKET_PATH = os.environ.get("XBOX_BRIDGE_SOCKET", "/run/xbox-bridge/control.sock")
CONFIG_PATH = os.environ.get("XBOX_BRIDGE_CONFIG", "/etc/xbox-bridge/config.json")

# Botones del Pro Controller tal como los entrega hid-nintendo (codigos posicionales).
# (codigo evdev, nombre para mostrar)
PRO_BUTTONS = [
    ("BTN_SOUTH", "B  (abajo)"),
    ("BTN_EAST", "A  (derecha)"),
    ("BTN_WEST", "Y  (izquierda)"),
    ("BTN_NORTH", "X  (arriba)"),
    ("BTN_TL", "L"),
    ("BTN_TR", "R"),
    ("BTN_TL2", "ZL"),
    ("BTN_TR2", "ZR"),
    ("BTN_SELECT", "−  (menos)"),
    ("BTN_START", "+  (más)"),
    ("BTN_MODE", "HOME"),
    ("BTN_Z", "Captura"),
    ("BTN_THUMBL", "Clic stick izquierdo"),
    ("BTN_THUMBR", "Clic stick derecho"),
]

# Botones del mando Xbox emulado. Valor = numero de boton HID (1..16).
# La TV (LG webOS 6 + GeForce NOW) espera la disposicion del Xbox One S original
# por Bluetooth, con "huecos": A B _ X Y _ LB RB _ _ View Menu Xbox L3 R3.
# Verificado con hardwaretester.com/gamepad en la TV. Se puede sobrescribir con
# "button_bits" en config.json o desde el panel de diagnostico de la app.
# View no es un boton de mando: va como tecla Consumer "AC Back" (bit aparte).
XBOX_BUTTON_BITS = {
    "A": 1, "B": 2, "X": 4, "Y": 5, "LB": 7, "RB": 8,
    "MENU": 12, "XBOX": 13, "LS": 14, "RS": 15, "SHARE": 16,
}
LAYOUT_VERSION = 3
XBOX_TRIGGERS = ("LT", "RT")

# Etiquetas para la app
XBOX_TARGETS = [
    ("A", "A"), ("B", "B"), ("X", "X"), ("Y", "Y"),
    ("LB", "LB"), ("RB", "RB"), ("LT", "LT (gatillo)"), ("RT", "RT (gatillo)"),
    ("VIEW", "View  ⧉"), ("MENU", "Menú  ☰"), ("XBOX", "Botón Xbox"), ("SHARE", "Compartir"),
    ("LS", "Clic stick izq. (LS)"), ("RS", "Clic stick der. (RS)"),
    ("NONE", "— Nada —"),
]

# Posicional: cada boton del Switch hace lo que haria el boton en ESA posicion en un Xbox.
PRESET_POSITIONAL = {
    "BTN_SOUTH": "A", "BTN_EAST": "B", "BTN_WEST": "X", "BTN_NORTH": "Y",
    "BTN_TL": "LB", "BTN_TR": "RB", "BTN_TL2": "LT", "BTN_TR2": "RT",
    "BTN_SELECT": "VIEW", "BTN_START": "MENU", "BTN_MODE": "XBOX", "BTN_Z": "SHARE",
    "BTN_THUMBL": "LS", "BTN_THUMBR": "RS",
}

# Por letra: la A del Switch es la A de Xbox, aunque esten en sitios distintos.
PRESET_BY_LABEL = dict(PRESET_POSITIONAL, **{
    "BTN_SOUTH": "B", "BTN_EAST": "A", "BTN_WEST": "Y", "BTN_NORTH": "X",
})

# Mandos HID con disposicion Xbox que no son el Pro Controller (Razer Kishi V2 y similares,
# leidos desde el telefono con hid-generic). OJO: hid-generic numera los botones HID en
# orden, asi que el boton "X" (izquierda) llega como BTN_NORTH (0x133) y el "Y" (arriba)
# como BTN_WEST (0x134): los nombres posicionales de Linux no aplican aqui.
XBOX_HID_BUTTONS = [
    ("BTN_SOUTH", "A  (abajo)"),
    ("BTN_EAST", "B  (derecha)"),
    ("BTN_NORTH", "X  (izquierda)"),
    ("BTN_WEST", "Y  (arriba)"),
    ("BTN_TL", "LB"),
    ("BTN_TR", "RB"),
    ("BTN_SELECT", "View  ⧉"),
    ("BTN_START", "Menú  ☰"),
    ("BTN_MODE", "Botón Razer / Inicio"),
    ("BTN_THUMBL", "Clic stick izquierdo"),
    ("BTN_THUMBR", "Clic stick derecho"),
    ("BTN_C", "Botón extra 1"),
    ("BTN_Z", "Botón extra 2"),
    ("KEY_POWER", "Captura (envía Encendido)"),
]

PRESET_XBOX_HID = {
    "BTN_SOUTH": "A", "BTN_EAST": "B", "BTN_NORTH": "X", "BTN_WEST": "Y",
    "BTN_TL": "LB", "BTN_TR": "RB", "BTN_SELECT": "VIEW", "BTN_START": "MENU",
    "BTN_MODE": "XBOX", "BTN_THUMBL": "LS", "BTN_THUMBR": "RS",
    "BTN_C": "NONE", "BTN_Z": "NONE", "KEY_POWER": "NONE",
    # Los gatillos van por sus ejes analogicos; los botones digitales que tambien
    # mandan (BTN_TL2/BTN_TR2) se ignoran para no "saltar" a fondo.
    "BTN_TL2": "NONE", "BTN_TR2": "NONE",
}

PROFILES = {
    "pro": {"name": "Pro Controller", "buttons": PRO_BUTTONS, "preset": PRESET_POSITIONAL},
    "xbox": {"name": "Mando estilo Xbox (Kishi)", "buttons": XBOX_HID_BUTTONS,
             "preset": PRESET_XBOX_HID},
}


def profile_for(device_name):
    return "pro" if "Pro Controller" in (device_name or "") else "xbox"


# App del telefono (companion): puerto UDP y orden de los bits de botones del paquete.
APP_PORT = 39393
APP_BUTTONS = ["BTN_SOUTH", "BTN_EAST", "BTN_NORTH", "BTN_WEST", "BTN_TL", "BTN_TR",
               "BTN_TL2", "BTN_TR2", "BTN_SELECT", "BTN_START", "BTN_MODE",
               "BTN_THUMBL", "BTN_THUMBR", "BTN_C", "BTN_Z"]

DEFAULT_CONFIG = {
    "mapping": dict(PRESET_POSITIONAL),
    "auto_start": True,      # activar el modo mando al encender la laptop
    "rumble": True,          # reenviar la vibracion de la TV al Pro Controller
    "rumble_strength": 100,  # %
    "source": "usb",         # "usb" (cable) o "phone" (mando conectado al telefono, via ADB)
    "mapping_xbox": dict(PRESET_XBOX_HID),  # mapeo del perfil "xbox" (Kishi, etc.)
    "phone_wifi_ip": None,   # IP del telefono para ADB por WiFi (puerto 5555)
    "phone_controller": None,  # nombre del mando a usar en el telefono (None = el primero)
    "app_pair_code": None,   # codigo de 6 digitos para emparejar la app del telefono
    "app_tokens": [],        # telefonos emparejados con la app
    "host": None,            # {"addr": "...", "name": "..."} ultima TV emparejada
    "gui_group": None,       # grupo con permiso para usar la app
    "button_bits": {},       # correcciones de posicion de boton HID para la TV
    "layout_version": 0,
}
