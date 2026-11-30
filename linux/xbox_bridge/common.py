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
XBOX_BUTTON_BITS = {
    "A": 1, "B": 2, "X": 3, "Y": 4, "LB": 5, "RB": 6,
    "VIEW": 7, "MENU": 8, "LS": 9, "RS": 10, "XBOX": 11, "SHARE": 12,
}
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

DEFAULT_CONFIG = {
    "mapping": dict(PRESET_POSITIONAL),
    "auto_start": True,      # activar el modo mando al encender la laptop
    "rumble": True,          # reenviar la vibracion de la TV al Pro Controller
    "rumble_strength": 100,  # %
    "host": None,            # {"addr": "...", "name": "..."} ultima TV emparejada
    "gui_group": None,       # grupo con permiso para usar la app
}
