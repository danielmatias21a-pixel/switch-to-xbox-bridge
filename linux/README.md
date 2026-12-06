# Switch to Xbox Bridge — versión Linux

Usa un **Nintendo Switch Pro Controller** en una TV (probado: LG OLED48A1, webOS 6,
GeForce NOW) haciendo que una laptop Linux se haga pasar por un **mando Xbox Bluetooth**.

```
Pro Controller ──USB──▶ Laptop Linux ──Bluetooth (HID, "Xbox Wireless Controller")──▶ TV
```

## Instalar

```bash
sudo ./install.sh
```

Luego abre **Switch → Xbox Bridge** desde el escritorio o el menú.

## Qué hace

- **Conexión**: activar/desactivar el modo mando, emparejar una TV nueva, conectar,
  desconectar y olvidar. Pulsar **HOME** en el control reconecta con la TV guardada.
- **Botones**: remapeo con vista en vivo (la fila del botón pulsado se ilumina).
  Presets *posicional* y *por letra*.
- **Latencia**: intervalo del control USB, procesamiento del puente y Bluetooth
  (ping L2CAP), con un total estimado en ms.
- **Vibración**: reenvía la vibración que pide la TV al Pro Controller.
- **Diagnóstico**: envía cada posición de botón a la TV por separado (para comprobar
  con hardwaretester.com/gamepad en el navegador de la TV) y permite corregir posiciones.

## Cómo funciona

- `xbox_bridge/daemon.py` — servicio systemd (root). Arranca `bluetoothd` sin el plugin
  `input` y con clase de dispositivo gamepad (`0x000508`) e ID `045E:02FD`, registra un
  registro SDP HID por D-Bus y atiende los canales L2CAP 17 (control) y 19 (interrupt).
  Lee el Pro Controller con evdev y manda reports HID de 16 bytes con la disposición del
  Xbox One S original por Bluetooth (`A B _ X Y _ LB RB _ _ _ Menú Xbox L3 R3`, View como
  tecla Consumer "AC Back"), verificada en LG webOS 6 + GeForce NOW.
- `xbox_bridge/gui.py` — app GTK 3; habla con el servicio por `/run/xbox-bridge/control.sock`.
- Configuración en `/etc/xbox-bridge/config.json`.

El control va por **USB** para que el único adaptador Bluetooth quede libre para la TV.

### Modo inalámbrico: control vía teléfono

```
Pro Controller ──Bluetooth──▶ Teléfono Android ──USB (ADB)──▶ Laptop ──Bluetooth──▶ TV
```

En la app, *Fuente del control → Teléfono por USB*. El control se empareja con el teléfono
y el servicio lee sus eventos por ADB (solo hace falta activar la **Depuración USB**).
Añade unos 8–11 ms frente al cable y no hay vibración. Probado con un Samsung Galaxy (Android 12+).

Para que el teléfono no reaccione a los botones (mover la pantalla, encenderse), el servicio
copia al teléfono `android/padgrab`, un lector que reserva el mando en exclusiva con
`EVIOCGRAB`. Si no se puede usar, vuelve a `getevent`. Para recompilarlo:

```bash
aarch64-linux-gnu-gcc -static -O2 -o linux/android/padgrab linux/android/padgrab.c
```

Por **WiFi** (sin cable): con el teléfono enchufado una vez, pulsa *Activar WiFi* en la app
(usa `adb tcpip`; hay que repetirlo si el teléfono se reinicia). Funciona también con mandos
estilo Xbox conectados al teléfono, como el **Razer Kishi V2** (perfil de botones propio).

### Modo app del teléfono (Razer Kishi y otros), por WiFi

```
Kishi ──USB-C──▶ Teléfono (app Xbox Bridge) ──WiFi/UDP──▶ Laptop ──Bluetooth──▶ TV
```

La app Android de [`companion/`](../companion) lee el mando y envía su estado por UDP
(puerto 39393) a la laptop: menos de 2 ms extra de media con la laptop por cable al router.
Además permite mapear botones, ver la latencia y **vibra el teléfono** (el Kishi no tiene motor).

1. Compila e instala la app: `companion/build.sh` (necesita JDK 17 y el SDK de Android en
   `~/Android/Sdk`) y `adb install companion/build/xbox-bridge.apk`.
2. En la app de la laptop: *Fuente del control → App del teléfono por WiFi*. Aparece un código.
3. Abre la app en el teléfono: encuentra la laptop sola; escribe el código.
4. Deja la app abierta en pantalla mientras juegas (*Atenuar pantalla* ahorra batería).

Notas del Kishi V2: el botón Razer no llega a Android (se usa **View + Menú = botón Xbox**);
los botones extra envían lo mismo que los clics de los sticks (cámbialos en Razer Nexus);
el botón Captura apaga la pantalla del teléfono.

### Latencia: consejos

- Laptop y TV **por cable** al router si se puede: el WiFi de la TV compite con su Bluetooth.
- En laptops con chip WiFi+Bluetooth combinado (p. ej. Realtek RTL8723BE) **no apagues ni
  desconectes el WiFi**: el driver WiFi controla la antena compartida y el Bluetooth se queda
  sordo (la app avisa). Si pasa, conéctalo de nuevo o reinicia.

## Desinstalar

```bash
sudo ./uninstall.sh
```
