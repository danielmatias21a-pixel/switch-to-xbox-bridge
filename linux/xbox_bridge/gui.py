#!/usr/bin/env python3
"""App de escritorio de Switch to Xbox Bridge (GTK 3)."""
import json
import os
import socket
import sys
import threading

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import (PRESET_BY_LABEL, PRESET_POSITIONAL, PROFILES,  # noqa: E402
                    SOCKET_PATH, XBOX_TARGETS)

CSS = b"""
.status-big { font-size: 20px; font-weight: bold; }
.lat-big { font-size: 34px; font-weight: bold; }
.btn-label { padding: 4px 10px; border-radius: 6px; }
.pressed { background-color: #2e9e4f; color: white; }
.good { color: #2e9e4f; }
.warn { color: #c98a00; }
.bad { color: #c0392b; }
.dim { opacity: 0.7; }
"""

STATE_TEXT = {
    "off": ("⏻  Modo mando apagado", "dim"),
    "waiting": ("◌  Esperando a la TV", "warn"),
    "connecting": ("⟳  Conectando con la TV...", "warn"),
    "pairing": ("📡  Emparejando: busca «Xbox Wireless Controller» en la TV", "warn"),
    "connected": ("●  Conectado a la TV", "good"),
}


def call(cmd=None, timeout=15, **kw):
    req = dict(kw)
    if cmd:
        req["cmd"] = cmd
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(SOCKET_PATH)
        s.sendall(json.dumps(req).encode() + b"\n")
        data = b""
        while not data.endswith(b"\n"):
            chunk = s.recv(1 << 20)
            if not chunk:
                break
            data += chunk
        return json.loads(data)
    finally:
        s.close()


def wheel_scrolls_page(widget):
    """Que la rueda del raton desplace la pagina en vez de cambiar el valor del widget."""
    def on_scroll(w, event):
        parent = w.get_parent()
        while parent and not isinstance(parent, Gtk.ScrolledWindow):
            parent = parent.get_parent()
        if parent:
            adj = parent.get_vadjustment()
            ok, _dx, dy = event.get_scroll_deltas()
            if not ok:
                dy = {Gdk.ScrollDirection.UP: -1, Gdk.ScrollDirection.DOWN: 1}.get(event.direction, 0)
            adj.set_value(adj.get_value() + dy * adj.get_step_increment() * 3)
        return True  # el widget nunca recibe la rueda
    widget.connect("scroll-event", on_scroll)


def set_class(widget, cls, on=True):
    ctx = widget.get_style_context()
    (ctx.add_class if on else ctx.remove_class)(cls)


class App(Gtk.Window):
    def __init__(self):
        super().__init__(title="Switch → Xbox Bridge")
        self.set_default_size(560, 620)
        self.set_icon_name("input-gaming")
        self.set_border_width(12)
        prov = Gtk.CssProvider()
        prov.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(self.get_screen(), prov,
                                                 Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.busy = False
        self.updating = False
        self.last_log = None
        self.last_state = None

        nb = Gtk.Notebook()
        self.add(nb)
        nb.append_page(self.build_connection(), Gtk.Label(label="Conexión"))
        nb.append_page(self.build_mapping(), Gtk.Label(label="Botones"))
        nb.append_page(self.build_latency(), Gtk.Label(label="Latencia"))
        nb.append_page(self.build_diag(), Gtk.Label(label="Diagnóstico"))
        nb.append_page(self.build_log(), Gtk.Label(label="Registro"))

        self.connect("destroy", Gtk.main_quit)
        self.poll()
        GLib.timeout_add(150, self.poll)

    # ------------------------------------------------------------ pestaña Conexión
    def build_connection(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin=12)

        self.status_lbl = Gtk.Label(xalign=0, wrap=True)
        set_class(self.status_lbl, "status-big")
        box.pack_start(self.status_lbl, False, False, 0)
        self.wifi_warn = Gtk.Label(xalign=0, wrap=True)
        self.wifi_warn.set_markup("<b>⚠ El WiFi de la laptop está apagado o desconectado.</b> En esta "
                                  "laptop el WiFi y el Bluetooth comparten antena: sin WiFi la TV deja "
                                  "de recibir el mando. Conéctalo a tu red (aunque uses cable) y, si "
                                  "aun así falla, reinicia la laptop.")
        self.wifi_warn.set_no_show_all(True)
        box.pack_start(self.wifi_warn, False, False, 0)
        self.host_lbl = Gtk.Label(xalign=0, wrap=True)
        box.pack_start(self.host_lbl, False, False, 0)
        self.pad_lbl = Gtk.Label(xalign=0, wrap=True)
        box.pack_start(self.pad_lbl, False, False, 0)

        srow = Gtk.Box(spacing=12)
        srow.pack_start(Gtk.Label(label="Fuente del control", xalign=0), False, False, 0)
        self.source_combo = Gtk.ComboBoxText()
        self.source_combo.append("usb", "Pro Controller por cable USB (con vibración)")
        self.source_combo.append("app", "App del teléfono por WiFi (Kishi, con vibración)")
        self.source_combo.append("phone", "Mando en el teléfono por ADB (USB o WiFi)")
        self.source_combo.connect("changed", lambda w: self.set_option("source", w.get_active_id()))
        wheel_scrolls_page(self.source_combo)
        srow.pack_end(self.source_combo, False, False, 0)
        box.pack_start(srow, False, False, 0)

        # Panel del telefono (solo visible con la fuente "telefono")
        self.phone_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        crow = Gtk.Box(spacing=8)
        crow.pack_start(Gtk.Label(label="Mando en el teléfono", xalign=0), False, False, 0)
        self.phone_ctrl_combo = Gtk.ComboBoxText()
        self.phone_ctrl_combo.connect("changed", self.on_phone_ctrl_changed)
        wheel_scrolls_page(self.phone_ctrl_combo)
        rescan = Gtk.Button(label="🔄")
        rescan.set_tooltip_text("Buscar mandos de nuevo en el teléfono")
        rescan.connect("clicked", lambda *_: self.run_cmd("phone_rescan"))
        crow.pack_end(rescan, False, False, 0)
        crow.pack_end(self.phone_ctrl_combo, False, False, 0)
        self.phone_box.pack_start(crow, False, False, 0)

        wrow = Gtk.Box(spacing=8)
        wrow.pack_start(Gtk.Label(label="WiFi del teléfono (IP)", xalign=0), False, False, 0)
        self.wifi_entry = Gtk.Entry(placeholder_text="p. ej. 192.168.0.4", width_chars=15)
        self.wifi_entry.connect("activate", lambda w: self.set_option(
            "phone_wifi_ip", w.get_text().strip() or None))
        self.wifi_btn = Gtk.Button(label="📶 Activar WiFi")
        self.wifi_btn.set_tooltip_text("Con el teléfono conectado por USB: activa ADB por WiFi "
                                       "y guarda su IP. Después ya puedes desenchufarlo.")
        self.wifi_btn.connect("clicked", lambda *_: self.run_cmd("phone_enable_wifi"))
        wrow.pack_end(self.wifi_btn, False, False, 0)
        wrow.pack_end(self.wifi_entry, False, False, 0)
        self.phone_box.pack_start(wrow, False, False, 0)

        self.phone_lbl = Gtk.Label(xalign=0, wrap=True)
        set_class(self.phone_lbl, "dim")
        self.phone_box.pack_start(self.phone_lbl, False, False, 0)
        box.pack_start(self.phone_box, False, False, 0)

        # Panel de la app del telefono (fuente "app")
        self.app_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        arow = Gtk.Box(spacing=8)
        arow.pack_start(Gtk.Label(label="Código para emparejar la app", xalign=0), False, False, 0)
        self.app_code_lbl = Gtk.Label()
        arow.pack_start(self.app_code_lbl, False, False, 0)
        newc = Gtk.Button(label="Nuevo código")
        newc.connect("clicked", lambda *_: self.run_cmd("app_new_code"))
        forget = Gtk.Button(label="Olvidar teléfonos")
        forget.set_tooltip_text("Los teléfonos emparejados tendrán que volver a usar el código")
        forget.connect("clicked", lambda *_: self.run_cmd("app_forget_all"))
        arow.pack_end(forget, False, False, 0)
        arow.pack_end(newc, False, False, 0)
        self.app_box.pack_start(arow, False, False, 0)
        self.app_lbl = Gtk.Label(xalign=0, wrap=True)
        set_class(self.app_lbl, "dim")
        self.app_box.pack_start(self.app_lbl, False, False, 0)
        box.pack_start(self.app_box, False, False, 0)

        row = Gtk.Box(spacing=12)
        row.pack_start(Gtk.Label(label="Modo mando", xalign=0), False, False, 0)
        self.active_sw = Gtk.Switch()
        self.active_sw.connect("notify::active", self.on_active_toggled)
        row.pack_end(self.active_sw, False, False, 0)
        box.pack_start(row, False, False, 0)

        grid = Gtk.Grid(column_spacing=8, row_spacing=8, column_homogeneous=True)
        self.pair_btn = Gtk.Button(label="📡  Emparejar TV nueva")
        self.pair_btn.connect("clicked", lambda *_: self.run_cmd(
            "stop_pairing" if self.last_state == "pairing" else "pair"))
        self.connect_btn = Gtk.Button(label="🔗  Conectar")
        self.connect_btn.connect("clicked", lambda *_: self.run_cmd("connect"))
        self.disconnect_btn = Gtk.Button(label="⏏  Desconectar")
        self.disconnect_btn.connect("clicked", lambda *_: self.run_cmd("disconnect"))
        self.forget_btn = Gtk.Button(label="🗑  Olvidar TV")
        self.forget_btn.connect("clicked", self.on_forget)
        grid.attach(self.pair_btn, 0, 0, 1, 1)
        grid.attach(self.connect_btn, 1, 0, 1, 1)
        grid.attach(self.disconnect_btn, 0, 1, 1, 1)
        grid.attach(self.forget_btn, 1, 1, 1, 1)
        box.pack_start(grid, False, False, 0)

        box.pack_start(Gtk.Separator(), False, False, 4)

        self.autostart_chk = Gtk.CheckButton(label="Activar el modo mando al encender la laptop")
        self.autostart_chk.connect("toggled", lambda w: self.set_option("auto_start", w.get_active()))
        box.pack_start(self.autostart_chk, False, False, 0)

        rrow = Gtk.Box(spacing=8)
        self.rumble_chk = Gtk.CheckButton(label="Vibración")
        self.rumble_chk.connect("toggled", lambda w: self.set_option("rumble", w.get_active()))
        rrow.pack_start(self.rumble_chk, False, False, 0)
        self.rumble_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 10, 100, 10)
        self.rumble_scale.set_hexpand(True)
        self.rumble_scale.connect("scroll-event", lambda *_: True)
        self.rumble_scale.connect("value-changed",
                                  lambda w: self.set_option("rumble_strength", int(w.get_value())))
        rrow.pack_start(self.rumble_scale, True, True, 0)
        test = Gtk.Button(label="Probar")
        test.connect("clicked", lambda *_: self.run_cmd("test_rumble"))
        rrow.pack_start(test, False, False, 0)
        box.pack_start(rrow, False, False, 0)

        tip = Gtk.Label(xalign=0, wrap=True)
        tip.set_markup(
            "<small><b>Consejos</b>\n"
            "• La primera vez: pulsa <b>Emparejar TV nueva</b> y en la TV ve a "
            "Configuración → General → Dispositivos → Dispositivos externos y conecta "
            "«Xbox Wireless Controller».\n"
            "• Si la TV se apagó o se desconectó, pulsa <b>HOME</b> en el control para reconectar.\n"
            "• Con el modo mando encendido, la laptop no usa teclados ni ratones Bluetooth.</small>")
        set_class(tip, "dim")
        box.pack_end(tip, False, False, 0)
        return box

    def on_phone_ctrl_changed(self, combo):
        if not self.updating:
            cid = combo.get_active_id()
            self.set_option("phone_controller", None if cid in (None, "__auto__") else cid)

    def on_active_toggled(self, sw, _param):
        if self.updating:
            return
        self.run_cmd("activate" if sw.get_active() else "deactivate")

    def on_forget(self, *_):
        dlg = Gtk.MessageDialog(transient_for=self, modal=True,
                                message_type=Gtk.MessageType.QUESTION,
                                buttons=Gtk.ButtonsType.YES_NO,
                                text="¿Olvidar la TV?")
        dlg.format_secondary_text("Tendrás que volver a emparejarla desde el menú de la TV.")
        if dlg.run() == Gtk.ResponseType.YES:
            self.run_cmd("forget")
        dlg.destroy()

    # ------------------------------------------------------------ pestaña Botones
    def build_mapping(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin=12)
        self.map_title = Gtk.Label(xalign=0)
        outer.pack_start(self.map_title, False, False, 0)
        hint = Gtk.Label(xalign=0, wrap=True,
                         label="Pulsa un botón del mando: su fila se ilumina en verde. "
                               "Elige a la derecha qué botón de Xbox recibirá la TV. "
                               "Los cambios se aplican al momento.")
        outer.pack_start(hint, False, False, 0)

        self.presets_pro = presets = Gtk.Box(spacing=8)
        b1 = Gtk.Button(label="Posicional (recomendado)")
        b1.set_tooltip_text("El botón de abajo del Switch (B) actúa como la A de Xbox, etc.")
        b1.connect("clicked", lambda *_: self.apply_mapping(PRESET_POSITIONAL))
        b2 = Gtk.Button(label="Por letra (A = A)")
        b2.set_tooltip_text("La A del Switch es la A de Xbox, aunque esté en otra posición.")
        b2.connect("clicked", lambda *_: self.apply_mapping(PRESET_BY_LABEL))
        presets.pack_start(b1, True, True, 0)
        presets.pack_start(b2, True, True, 0)
        outer.pack_start(presets, False, False, 0)
        self.presets_xbox = Gtk.Box(spacing=8)
        b3 = Gtk.Button(label="Restablecer (cada botón a su igual de Xbox)")
        b3.connect("clicked", lambda *_: self.apply_mapping(PROFILES["xbox"]["preset"]))
        self.presets_xbox.pack_start(b3, True, True, 0)
        outer.pack_start(self.presets_xbox, False, False, 0)

        self.map_grid = Gtk.Grid(column_spacing=16, row_spacing=6)
        self.map_labels, self.map_combos = {}, {}
        self.map_profile = None
        self.build_mapping_rows("pro")
        self.map_foot = Gtk.Label(xalign=0, wrap=True)
        set_class(self.map_foot, "dim")

        scroll = Gtk.ScrolledWindow(vexpand=True)
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        inner.pack_start(self.map_grid, False, False, 0)
        foot = self.map_foot
        inner.pack_start(foot, False, False, 0)
        scroll.add(inner)
        outer.pack_start(scroll, True, True, 0)
        return outer

    def build_mapping_rows(self, profile):
        """(Re)construye las filas de la pestaña Botones para un perfil de mando."""
        if profile == self.map_profile:
            return
        self.map_profile = profile
        for child in self.map_grid.get_children():
            self.map_grid.remove(child)
        hdr1 = Gtk.Label(xalign=0)
        hdr1.set_markup(f"<b>{GLib.markup_escape_text(PROFILES[profile]['name'])}</b>")
        hdr2 = Gtk.Label(xalign=0)
        hdr2.set_markup("<b>Mando Xbox (TV)</b>")
        self.map_grid.attach(hdr1, 0, 0, 1, 1)
        self.map_grid.attach(hdr2, 1, 0, 1, 1)
        self.map_labels, self.map_combos = {}, {}
        was_updating, self.updating = self.updating, True
        for i, (code, label) in enumerate(PROFILES[profile]["buttons"], start=1):
            lbl = Gtk.Label(label=label, xalign=0)
            set_class(lbl, "btn-label")
            combo = Gtk.ComboBoxText()
            for tid, tlabel in XBOX_TARGETS:
                combo.append(tid, tlabel)
            combo.connect("changed", self.on_map_changed)
            wheel_scrolls_page(combo)
            self.map_grid.attach(lbl, 0, i, 1, 1)
            self.map_grid.attach(combo, 1, i, 1, 1)
            self.map_labels[code], self.map_combos[code] = lbl, combo
        self.map_grid.show_all()
        self.updating = was_updating

    def current_mapping(self):
        return {code: (c.get_active_id() or "NONE") for code, c in self.map_combos.items()}

    def on_map_changed(self, *_):
        if not self.updating:
            self.run_cmd("set_mapping", mapping=self.current_mapping(), profile=self.map_profile)

    def apply_mapping(self, mapping):
        self.updating = True
        for code, combo in self.map_combos.items():
            combo.set_active_id(mapping.get(code, "NONE"))
        self.updating = False
        self.run_cmd("set_mapping", mapping=dict(mapping), profile=self.map_profile)

    # ------------------------------------------------------------ pestaña Latencia
    def build_latency(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin=12)
        title = Gtk.Label(xalign=0)
        title.set_markup("<b>Latencia añadida por el mando</b>  (de tu dedo a la TV)")
        box.pack_start(title, False, False, 0)
        self.lat_total = Gtk.Label(label="— ms", xalign=0)
        set_class(self.lat_total, "lat-big")
        box.pack_start(self.lat_total, False, False, 0)

        grid = Gtk.Grid(column_spacing=20, row_spacing=10)
        self.lat_rows = {}
        rows = [
            ("pad", "Mando",
             "Cada cuánto envía el mando su estado. De media se espera la mitad."),
            ("wifi", "WiFi teléfono → laptop",
             "Solo con el mando en el teléfono por WiFi: mitad del ping (mediana) y picos."),
            ("bridge", "Puente (esta laptop)",
             "Desde que Linux recibe el botón hasta que sale por Bluetooth. Promedio y peor 5%."),
            ("bt", "Bluetooth hasta la TV",
             "Estimado: la mitad del ida y vuelta (ping L2CAP). Suele exagerar un poco: "
             "la respuesta de la TV espera turno, tus botones no."),
            ("rate", "Envíos por segundo", "Reports mandados a la TV en el último segundo."),
        ]
        for i, (key, name, tip) in enumerate(rows):
            n = Gtk.Label(label=name, xalign=0)
            n.set_tooltip_text(tip)
            v = Gtk.Label(label="—", xalign=1)
            v.set_hexpand(True)
            d = Gtk.Label(label=tip, xalign=0, wrap=True, max_width_chars=50)
            set_class(d, "dim")
            grid.attach(n, 0, i * 2, 1, 1)
            grid.attach(v, 1, i * 2, 1, 1)
            grid.attach(d, 0, i * 2 + 1, 2, 1)
            self.lat_rows[key] = v
        box.pack_start(grid, False, False, 0)

        note = Gtk.Label(xalign=0, wrap=True)
        note.set_markup(
            "<small>Mueve los sticks para que se actualice. El total no incluye lo que tarda la "
            "TV en procesar ni la red de GeForce NOW (esa la ves en las estadísticas del propio "
            "GeForce NOW). Un mando Xbox real por Bluetooth suele añadir unos 5–15 ms.</small>")
        set_class(note, "dim")
        box.pack_end(note, False, False, 0)
        return box

    def update_latency(self, lat):
        def fmt(v):
            return f"{v:.1f} ms"
        r = self.lat_rows
        if "pad_interval" in lat:
            r["pad"].set_text(f"{fmt(lat['pad_interval'] / 2)}  "
                              f"(cada {lat['pad_interval']:.0f} ms ≈ "
                              f"{1000 / lat['pad_interval']:.0f} Hz)")
        else:
            r["pad"].set_text("— (mueve un stick)")
        if "bridge_avg" in lat:
            r["bridge"].set_text(f"{fmt(lat['bridge_avg'])}  (peor: {fmt(lat['bridge_p95'])})")
        else:
            r["bridge"].set_text("— (conecta a la TV y pulsa algo)")
        r["bt"].set_text(fmt(lat["bt_rtt"] / 2) + f"  (ida y vuelta {fmt(lat['bt_rtt'])}, "
                         f"mín. {fmt(lat['bt_rtt_min'])})"
                         if "bt_rtt" in lat else "— (sin conexión o midiendo)")
        r["rate"].set_text(str(lat.get("send_rate", 0)))
        if "wifi_rtt" in lat:
            r["wifi"].set_text(f"{fmt(lat['wifi_rtt'] / 2)}  (ida y vuelta {fmt(lat['wifi_rtt'])}, "
                               f"picos {fmt(lat['wifi_rtt_p95'])})")
        else:
            r["wifi"].set_text("— (no se usa WiFi)")
        if "phone_est" in lat:
            r["pad"].set_text(r["pad"].get_text() + f"  + ~{lat['phone_est']:.0f} ms teléfono (estimado)")
        total = lat.get("total")
        for c in ("good", "warn", "bad"):
            set_class(self.lat_total, c, False)
        if total is None:
            self.lat_total.set_text("— ms")
        else:
            self.lat_total.set_text(f"≈ {total:.0f} ms")
            set_class(self.lat_total, "good" if total < 20 else "warn" if total < 40 else "bad")

    # ------------------------------------------------------------ pestaña Diagnóstico
    def build_diag(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin=12)
        intro = Gtk.Label(xalign=0, wrap=True, max_width_chars=60)
        intro.set_markup(
            "<b>¿Qué botón recibe la TV?</b>\n"
            "1. Con la TV conectada, abre el <b>navegador web de la TV</b> y entra en "
            "<b>hardwaretester.com/gamepad</b>.\n"
            "2. Pulsa aquí cada botón: durante medio segundo la TV recibirá esa posición. "
            "Mira qué se ilumina en la página (B0, B1… o la cruceta).\n"
            "3. Si algo está en otra posición, corrígelo abajo en <i>Posición de cada función</i>.")
        box.pack_start(intro, False, False, 0)

        grid = Gtk.Grid(column_spacing=6, row_spacing=6, column_homogeneous=True)
        self.diag_btns = {}
        for n in range(1, 17):
            b = Gtk.Button(label=str(n))
            b.connect("clicked", lambda _w, n=n: self.diag_send(bit=n))
            grid.attach(b, (n - 1) % 4, (n - 1) // 4, 1, 1)
            self.diag_btns[n] = b
        row = 4
        for i, (lbl, hat) in enumerate([("▲", 1), ("▼", 5), ("◀", 7), ("▶", 3)]):
            b = Gtk.Button(label=lbl)
            b.connect("clicked", lambda _w, h=hat: self.diag_send(hat=h))
            grid.attach(b, i, row, 1, 1)
        for i, trig in enumerate(("LT", "RT")):
            b = Gtk.Button(label=trig)
            b.connect("clicked", lambda _w, t=trig: self.diag_send(trigger=t))
            grid.attach(b, i, row + 1, 1, 1)
        back = Gtk.Button(label="View (Atrás)")
        back.connect("clicked", lambda _w: self.diag_send(back=True))
        grid.attach(back, 2, row + 1, 2, 1)
        box.pack_start(grid, False, False, 0)

        box.pack_start(Gtk.Separator(), False, False, 4)
        hdr = Gtk.Label(xalign=0, wrap=True)
        hdr.set_markup("<b>Posición de cada función</b>  (número de botón que se envía a la TV; "
                       "en View, 0 = tecla Atrás)")
        box.pack_start(hdr, False, False, 0)
        fgrid = Gtk.Grid(column_spacing=10, row_spacing=6)
        self.bit_spins = {}
        funcs = [("A", "A"), ("B", "B"), ("X", "X"), ("Y", "Y"), ("LB", "LB"), ("RB", "RB"),
                 ("VIEW", "View"), ("MENU", "Menú"), ("LS", "Clic stick izq. (L3)"),
                 ("RS", "Clic stick der. (R3)"), ("XBOX", "Botón Xbox"), ("SHARE", "Compartir")]
        for i, (key, label) in enumerate(funcs):
            lbl = Gtk.Label(label=label, xalign=0)
            spin = Gtk.SpinButton.new_with_range(0 if key == "VIEW" else 1, 16, 1)
            if key == "VIEW":
                spin.set_tooltip_text("0 = tecla Atrás (recomendado)")
            spin.connect("value-changed", lambda w, k=key: self.on_bit_changed(k, w))
            wheel_scrolls_page(spin)
            fgrid.attach(lbl, (i % 2) * 2, i // 2, 1, 1)
            fgrid.attach(spin, (i % 2) * 2 + 1, i // 2, 1, 1)
            self.bit_spins[key] = spin
        box.pack_start(fgrid, False, False, 0)
        reset = Gtk.Button(label="Restablecer posiciones de fábrica")
        reset.connect("clicked", lambda *_: self.run_cmd("reset_button_bits"))
        box.pack_start(reset, False, False, 0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.add(box)
        return scroll

    def diag_send(self, **kw):
        threading.Thread(target=lambda: call("test_input", timeout=5, **kw), daemon=True).start()

    def on_bit_changed(self, key, spin):
        if not self.updating:
            n = int(spin.get_value())
            threading.Thread(target=lambda: call("set_button_bit", timeout=5, target=key, bit=n),
                             daemon=True).start()

    # ------------------------------------------------------------ pestaña Registro
    def build_log(self):
        scroll = Gtk.ScrolledWindow(margin=12)
        self.log_view = Gtk.TextView(editable=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD)
        scroll.add(self.log_view)
        return scroll

    # ------------------------------------------------------------ comunicacion
    def run_cmd(self, cmd, **kw):
        if self.busy:
            return
        self.busy = True
        self.set_sensitive_all(False)

        def work():
            try:
                res = call(cmd, timeout=30, **kw)
                err = None if res.get("ok", True) else res.get("error")
            except (OSError, ValueError) as e:
                err = ("El servicio no responde. Espera unos segundos y vuelve a intentarlo.\n"
                       "Si sigue igual, reinicia la laptop.\n\nDetalle: " + str(e))
            GLib.idle_add(self.cmd_done, err)
        threading.Thread(target=work, daemon=True).start()

    def cmd_done(self, err):
        self.busy = False
        self.set_sensitive_all(True)
        if err:
            self.show_error(err)
        return False

    def set_option(self, key, value):
        # Sin bloquear la app: el deslizador manda muchos cambios seguidos
        if not self.updating:
            threading.Thread(target=lambda: call("set_option", timeout=5, key=key, value=value),
                             daemon=True).start()

    def set_sensitive_all(self, on):
        for w in (self.active_sw, self.pair_btn, self.connect_btn,
                  self.disconnect_btn, self.forget_btn):
            w.set_sensitive(on)

    def show_error(self, msg):
        dlg = Gtk.MessageDialog(transient_for=self, modal=True,
                                message_type=Gtk.MessageType.ERROR,
                                buttons=Gtk.ButtonsType.OK, text="Algo falló")
        dlg.format_secondary_text(msg)
        dlg.run()
        dlg.destroy()

    def poll(self):
        if self.busy:
            return True
        try:
            st = call(timeout=1)
        except (OSError, ValueError):
            self.status_lbl.set_text("⚠  El servicio no está funcionando")
            self.host_lbl.set_text("Prueba: sudo systemctl restart xbox-bridge")
            return True
        self.updating = True
        try:
            self.apply_status(st)
        finally:
            self.updating = False
        return True

    def apply_status(self, st):
        self.last_state = st["state"]
        text, cls = STATE_TEXT[st["state"]]
        if st["state"] == "pairing":
            text += f"  ({st['pairing_left']} s)"
        self.status_lbl.set_text(text)
        for c in ("good", "warn", "dim"):
            set_class(self.status_lbl, c, c == cls)

        host = st.get("host")
        self.wifi_warn.set_visible(bool(st.get("wifi_warning")))
        self.host_lbl.set_text(f"TV guardada: {host['name']}  ({host['addr']})" if host
                               else "TV guardada: ninguna")
        phone_mode = st.get("source") == "phone"
        if st["pad"]:
            self.pad_lbl.set_markup(f"Control: <b>{GLib.markup_escape_text(st['pad'])}</b> ✓")
        elif phone_mode:
            self.pad_lbl.set_markup("Control: <b>esperando al teléfono</b>")
        elif st.get("source") == "app":
            self.pad_lbl.set_markup("Control: <b>esperando a la app del teléfono</b>")
        else:
            self.pad_lbl.set_markup("Control: <b>no detectado</b> — conecta el Pro Controller por USB")
        if self.source_combo.get_active_id() != st.get("source", "usb"):
            self.source_combo.set_active_id(st.get("source", "usb"))
        ph = st.get("phone") or {}
        hints = {
            "no_adb": "⚠ Falta instalar ADB. Ejecuta de nuevo el instalador de la app.",
            "no_device": "1) En el teléfono activa Opciones de desarrollador → <b>Depuración USB</b>.\n"
                         "2) Conecta el teléfono a la laptop con un cable USB de datos.\n"
                         "Para WiFi: con el cable puesto pulsa <b>Activar WiFi</b>. Si el teléfono "
                         "se reinició, hay que repetirlo (conecta el cable un momento).",
            "unauthorized": "📱 Mira la pantalla del teléfono y pulsa <b>Permitir</b> "
                            "(marca «Permitir siempre desde este equipo»).",
            "no_controller": f"📱 {GLib.markup_escape_text(ph.get('model', 'Teléfono'))} listo. Ahora conecta "
                             "un mando al teléfono: pon el teléfono en el Kishi, o empareja el Pro "
                             "Controller (Ajustes → Bluetooth → botón SYNC del control).",
            "lost": "Se perdió el control o el teléfono; reintentando…",
            "ok": ("✓ Mando reservado: el teléfono ya no reacciona a sus botones. "
                   if ph.get("grabbed") else
                   "⚠ El teléfono también recibe los botones del mando. ")
                  + ("Conectado por <b>WiFi</b>. " if ph.get("transport") == "wifi"
                     else "Conectado por <b>USB</b>. ")
                  + "En este modo no hay vibración.",
        }
        self.phone_lbl.set_markup(f"<small>{hints.get(ph.get('state'), '')}</small>" if phone_mode else "")
        self.phone_box.set_visible(phone_mode)
        app = st.get("app") or {}
        app_mode = st["config"].get("source") == "app"
        self.app_box.set_visible(app_mode)
        self.app_code_lbl.set_markup(f"<big><b><tt>{app.get('code') or '------'}</tt></b></big>")
        if app.get("connected"):
            atext = f"✓ App conectada: {GLib.markup_escape_text(app.get('device') or '')} ({app.get('ip')})."
        elif app.get("paired"):
            atext = ("Abre la app <b>Xbox Bridge</b> en el teléfono (misma WiFi) y déjala en pantalla. "
                     f"Emparejados: {GLib.markup_escape_text(', '.join(app['paired']))}.")
        else:
            atext = ("Instala la app <b>Xbox Bridge</b> en el teléfono, ábrela y escribe este código. "
                     "La app debe quedar abierta en pantalla mientras juegas.")
        self.app_lbl.set_markup(f"<small>{atext}</small>")
        ctrls = ph.get("controllers") or []
        want_ids = ["__auto__"] + ctrls
        have_ids = [row[1] for row in self.phone_ctrl_combo.get_model()]
        if have_ids != want_ids:
            self.phone_ctrl_combo.remove_all()
            self.phone_ctrl_combo.append("__auto__", "Automático (el primero)")
            for name in ctrls:
                self.phone_ctrl_combo.append(name, name)
        sel = st["config"].get("phone_controller") or "__auto__"
        if self.phone_ctrl_combo.get_active_id() != sel:
            if not self.phone_ctrl_combo.set_active_id(sel):
                self.phone_ctrl_combo.set_active_id("__auto__")
        ip = st["config"].get("phone_wifi_ip") or ""
        if not self.wifi_entry.has_focus() and self.wifi_entry.get_text() != ip:
            self.wifi_entry.set_text(ip)
        self.rumble_chk.set_sensitive(not phone_mode)

        active, connected = st["active"], st["state"] == "connected"
        self.active_sw.set_active(active)
        self.pair_btn.set_label("✖  Cancelar emparejamiento" if st["state"] == "pairing"
                                else "📡  Emparejar TV nueva")
        self.connect_btn.set_sensitive(bool(host) and not connected)
        self.disconnect_btn.set_sensitive(connected)
        self.forget_btn.set_sensitive(bool(host))

        cfg = st["config"]
        self.autostart_chk.set_active(cfg["auto_start"])
        self.rumble_chk.set_active(cfg["rumble"])
        self.rumble_scale.set_value(cfg["rumble_strength"])
        self.rumble_scale.set_sensitive(cfg["rumble"])

        profile = st.get("profile", "pro")
        self.build_mapping_rows(profile)
        self.presets_pro.set_visible(profile == "pro")
        self.presets_xbox.set_visible(profile == "xbox")
        self.map_title.set_markup(f"Mapeo de: <b>{GLib.markup_escape_text(PROFILES[profile]['name'])}</b>")
        self.map_foot.set_text("Los sticks y la cruceta se envían tal cual."
                               + (" Los gatillos LT/RT son analógicos y van siempre a LT/RT."
                                  if profile == "xbox" else ""))
        prof_map = cfg["mapping_xbox"] if profile == "xbox" else cfg["mapping"]
        for code, combo in self.map_combos.items():
            want = prof_map.get(code, "NONE")
            if combo.get_active_id() != want:
                combo.set_active_id(want)
        pressed = set(st["pressed"])
        for code, lbl in self.map_labels.items():
            set_class(lbl, "pressed", code in pressed)

        self.update_latency(st["latency"])

        bits = st.get("bits", {})
        names = {v: k for k, v in bits.items()}
        for n, b in self.diag_btns.items():
            b.set_label(str(n) + (f" · {names[n]}" if n in names else ""))
        for key, spin in self.bit_spins.items():
            want = bits.get(key, 0)
            if not spin.has_focus() and int(spin.get_value()) != want:
                spin.set_value(want)

        log = "\n".join(st["log"])
        if log != self.last_log:
            self.last_log = log
            buf = self.log_view.get_buffer()
            buf.set_text(log)
            self.log_view.scroll_to_iter(buf.get_end_iter(), 0, False, 0, 0)



def main():
    win = App()
    win.show_all()
    Gtk.main()


if __name__ == "__main__":
    main()
