# Xbox Bridge — app del teléfono

App Android (Java, sin Gradle) que lee el mando conectado al teléfono (Razer Kishi V2 u otro)
y lo envía por WiFi al servicio de la laptop (`linux/xbox_bridge/daemon.py`).

```bash
ANDROID_HOME=~/Android/Sdk ./build.sh        # -> build/xbox-bridge.apk
adb install -r build/xbox-bridge.apk
```

## Protocolo (UDP, puerto 39393)

Todo paquete empieza por `XB1` + una letra:

| Tipo | Sentido | Contenido |
|---|---|---|
| `D` | app → broadcast | búsqueda; respuesta `H {"name"}` |
| `P` | app → laptop | `{"code","device"}` emparejar; respuesta `A {"ok","token"}` |
| `I` | app → laptop | token(8) seq(u32) t_evento_ms(u32) flags(u8) botones(u32) LX LY RX RY(i16) LT RT(u16, 0..1023) hatX hatY(i8) — little endian, 39 bytes |
| `Q`/`R` | app ↔ laptop | ping (eco de 8 bytes) |
| `J`/`K` | app ↔ laptop | órdenes/estado en JSON (mapeo, vibración, latencia) |
| `V` | laptop → app | vibración: fuerte, débil (0..100), ms (u16) |
| `E` | laptop → app | token no válido: volver a emparejar |

Bits de botones: orden de `APP_BUTTONS` en `linux/xbox_bridge/common.py`.
La app envía cada cambio al instante (desde el hilo principal, sin agrupar por fotograma)
y un latido cada 40 ms; si la laptop deja de recibirlos durante 0,5 s, suelta todos los botones.
