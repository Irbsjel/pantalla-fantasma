# pantalla-fantasma

Dos computadoras Linux (X11) con **un solo cursor, un solo teclado lógico y un portapapeles**,
donde las ventanas de una se pueden arrastrar a la pantalla de la otra: siguen corriendo en la
primera y la segunda las muestra **encima de su propio escritorio real**, que sigue usable.

*English summary: two X11 Linux machines share one cursor, keyboard and clipboard. Windows of
machine 1 can be dragged onto machine 2's screen: they keep running on machine 1 and are shown
on top of machine 2's own live desktop (VNC view clipped with XShape to those windows only).
Input goes to whichever machine owns what is under the cursor. MIT licensed.*

```
 M1 (corre las ventanas)                               M2 (las muestra)
 ┌──── pantalla de M1 ───┬──── monitor fantasma ─────┐   ┌──────────────────────────┐
 │                       │ salida de video libre,    │ ⇄ │ escritorio real de M2    │
 │                       │ sin monitor conectado     │   │ + encima solo lo que M1   │
 │                       │ (mismo tamaño que M2)     │   │ tiene en el fantasma      │
 └───────────────────────┴───────────────────────────┘   └──────────────────────────┘
```

## Qué existía y qué agrega esto

Por separado, las piezas ya existían:

- **Monitor virtual compartido por VNC** (`xrandr` sobre una salida libre + `x11vnc -clip`):
  [VirtScreen](https://github.com/kbumsik/VirtScreen),
  [linux-extend-screen](https://github.com/santiagofdezg/linux-extend-screen) y otras recetas;
  el otro equipo ve ese monitor a pantalla completa, como un monitor más.
- **Mouse y teclado compartidos**: [Barrier](https://github.com/debauchee/barrier),
  [Input Leap](https://github.com/input-leap/input-leap), [Deskflow](https://github.com/deskflow/deskflow).
- **Ventanas remotas sueltas**: [Xpra](https://github.com/Xpra-org/xpra) (modo seamless).

Lo nuevo es juntarlas de modo que M2 **no pierda su escritorio**:

- La vista VNC del fantasma se recorta con **XShape** a los rectángulos de las ventanas y menús
  de M1 (el resto es "agujero"): debajo se ve y se usa el escritorio real de M2.
- Un **director** decide en cada cuadro quién recibe mouse y teclado: sobre una ventana o menú
  de M1, M1; sobre cualquier otra cosa, M2 (por `XGrabPointer`/`XGrabKeyboard` + XTest).
- **Un solo cursor real**, sin el salto de borde de un KVM por software, y el mouse/teclado de
  M2 también lo manejan (uno a la vez).
- Un **shim `LD_PRELOAD`** para que GTK y Chromium/Brave acepten el monitor fantasma
  (descartan las salidas "disconnected"): menús, listas y diálogos aparecen donde está la
  ventana, y maximizar en el fantasma usa su tamaño.

## Piezas

| Archivo | Máquina | Qué hace |
|---|---|---|
| `monitor-fantasma` | M1 | crea el monitor fantasma (salida libre, a la derecha); `vigilar` es la guardia que lo repone si Xfce lo pone en espejo o lo quita (`reponer` reinicia también x11vnc); `off` lo quita a mano. Al detener el servicio ya no apaga la salida |
| `randr_actual.py` | M1 | geometría de salidas con `XRRGetScreenResourcesCurrent` (ctypes), sin sondear el hardware; `--guardia` repone el fantasma a la derecha en ~2 s |
| `director_m1.py` | M1 | árbol de ventanas → rectángulos a M2; decide el dueño de la entrada. Si la zona fantasma desaparece con M2 al mando, M1 recupera mouse y teclado; `xdotool` con timeout de 1 s en el hilo GTK |
| `vista_extension.py` | M2 | visor VNC a pantalla completa, siempre encima, recortado con XShape; inyecta la entrada que manda el director. Corta tras 8 s sin geometría (el director manda `r` cada ≤5 s) y reinicia el visor; `vista-ok` se escribe atómico |
| `entrada_unica.py` | ambas | M2 desacopla su mouse/teclado (`xinput float`) y los manda crudos (XI2) a M1, que los inyecta; si algo cae, M2 los recupera en segundos (tolera lectura vacía de `vista-ok` y margen de 5 s). Tecla o botón de M1 sin suelta caduca a 10 s; cachea el tipo de los dispositivos flotados (1 proceso `xinput` por vuelta en M2, antes 5) |
| `portapapeles.py` | ambas | portapapeles de texto en los dos sentidos |
| `audio_sigue.py` / `audio-receptor` | M1 / M2 | el audio de cada app suena donde está su ventana: en el fantasma, por las bocinas de M2 (túnel PulseAudio por la VPN) |
| `fantasma.py` | ambas | franja en el borde: archivos soltados ahí se copian a la otra máquina |
| `cursor_grande.py` | ambas | el cursor crece al sacudir el mouse muy rápido (no al arrastrar) |
| `shim/monitores_activos.c` | M1 | `LD_PRELOAD` para xfwm4 y las apps (Xlib y XCB) |
| `vigia-vnc` | M1 | cada minuto: reinicia x11vnc si no responde al saludo RFB o si se atora (CPU alta sin enviar) |
| `espera-grafica` | ambas | antes de cada servicio gráfico: espera, sin límite, la sesión X11 activa del usuario (logind) |
| `config.py` / `red.env.ejemplo` | ambas | configuración local (IPs, salidas de video, tamaños, rutas de secretos), fuera del código; `vivo_tcp()` (`SO_KEEPALIVE` + `TCP_USER_TIMEOUT` 4 s) y `escribir_atomico()` |
| `cairo_local.py` | ambas | usa una copia local de pycairo si el sistema no la trae (sin root) |
| `sostener_cursores.py` | M1 | remedio de emergencia si los cursores quedaron dañados (ver Trampas) |
| `compositor-seguro` | M2 | compositor XRender de xfwm4 con guardia contra congelamientos |

Puertos (TCP, en las IPs de `red.env`): 5904 VNC (M1), 5905 director→vista (M2),
5906 entrada (M1), 5908 portapapeles (M2), 4713 audio (M2). Los canales 5905/5906 usan `config.vivo_tcp()` en ambos extremos: un par muerto se detecta en ~4 s (antes hasta ~15 min; se vio una conexión muerta 3 h 15 min). El video (5904) puede ir por una ruta LAN directa si `red.env` la define; con el puerto abierto en el firewall de M1 para M2, la vista pasa sola a ella.

## Requisitos

X11 (no Wayland), probado con Xfce/xfwm4 en Ubuntu. En M1: `x11vnc`, `xdotool`, `gcc`,
`python3-gi` (Gtk 3) y una salida de video libre que `xrandr` acepte (con el driver
`modesetting` casi siempre la hay). En M2: `xtigervncviewer`, `xdotool`, `xinput`,
`python3-gi`, `gcc`, `libx11-dev` y `libxext-dev` para compilar el recorte inicial del visor. En ambas: `xprop` (x11-utils), systemd con logind y, para el audio,
PipeWire o PulseAudio con `pactl`. Sin root.

## Instalar

1. En las dos máquinas: clonar este repo y copiar `red.env.ejemplo` a
   `~/.config/pantalla-fantasma/red.env`; llenarlo (IPs, salidas, tamaños, rutas de secretos).
2. Secretos (chmod 600, fuera del repo): una clave compartida de una línea en ambas
   (`CLAVE`), `x11vnc -storepasswd` en M1 (`VNC_PASSWD_SERVIDOR`) y `vncpasswd` en M2
   (`VNC_PASSWD_VISOR`) con la misma contraseña.
3. `./instalar.sh m1` en M1 y `./instalar.sh m2` en M2. Todo queda como servicios
   `systemd --user` habilitados (sobrevive a reinicios). En M1, cerrar sesión y volver a
   entrar para que las apps carguen el shim.

## Al reiniciar

Los servicios arrancan solos con la máquina (`loginctl enable-linger` recomendado) y **esperan**
(`espera-grafica`) a que el usuario tenga su sesión gráfica: tras reiniciar suele quedar la
pantalla de inicio de sesión. Sin límite de tiempo ni de reintentos (`StartLimitIntervalSec=0`),
así no quedan muertos antes de entrar. `fantasma-vnc` lleva `TimeoutStopSec=2` y `RestartSec=1` (x11vnc ignora SIGTERM; systemd esperaba 90 s con la imagen congelada). Verificado en un reinicio real de M1: todas las unidades activas y el fantasma en su sitio a la derecha. Cada lado reintenta conectar con el otro sin fin: cuando
las dos máquinas tienen su escritorio, se vinculan solas, en cualquier orden. Al cerrar sesión
los servicios caen y vuelven a esperar.

## Seguridad y uso remoto

Los canales se **autentican** (clave compartida, contraseña VNC) pero **no se cifran**.
Úsalo solo dentro de una VPN (Tailscale, WireGuard…) con sus IPs en `red.env`; nunca abras
estos puertos a internet. Dentro de una VPN funciona también entre redes distintas; con poco
ancho de banda conviene `FANTASMA_VISOR_EXTRA` (Tight + JPEG, ver `red.env.ejemplo`).

## Mediciones (dos equipos modestos, LAN Wi-Fi)

| Configuración | Cuadros/s que llegan a M2 (contador a 60 Hz en el fantasma) |
|---|---|
| picom en M1 + x11vnc `-wait 8 -defer 8` | 3.5–4 |
| sin compositor en M1 + `-wait 2 -defer 2 -nonap -threads` | ~30, pero el visor se cae ~1 vez/min |
| sin compositor en M1 + `-wait 2 -defer 2 -nonap` (sin hilos) | 26–28, estable |

x11vnc con picom: 1.6 actualizaciones/s; sin picom: 46. **M1 va sin compositor.**

## Video: límites medidos

Prueba del 2026-12-06: video 1280x720@30 en el fantasma, marcador por cuadro capturado en M2.

- x11vnc entrega 9–10 cuadros/s en M2 con ~28 trabones/min aun con M1 recién arrancada; usa solo 5–6 Mbit/s y ~20 % de CPU, el visor de M2 ~10 %.
- Ninguna palanca ganó fuera del ruido: `-wait/-defer`, `-nap/-nonap`, `-xd_area 0`, `-fs`, calidad JPEG del visor.
- `x0vncserver` de TigerVNC (probado sin instalar): 5–7 cuadros/s, peor.
- Captura H.264 con `ffmpeg x11grab` en M1: ~12 cuadros/s con 37 % de CPU.
- Causa dominante: M1 se estrangula térmicamente (85–95 °C en el primer minuto de video, `intel_powerclamp` inyectando ~25 % de inactividad por núcleo) y compite con builds pesados (Gradle). Sin limpieza térmica del equipo (ventilador, pasta) no hay protocolo que dé video fluido.
- La tabla anterior (26–30 cuadros/s) es con contador a 60 Hz y escritorio casi quieto; no representa video de pantalla completa.

## Trampas aprendidas

- **`xrandr` bloquea X**: incluso `--current --listmonitors` hace que Xorg relea el EDID del laptop por DDC y detenga X decenas de ms. El bucle anterior hacía ~18 relecturas cada 30 s → tirones periódicos. Usar `randr_actual.py` (lee el estado actual sin sondear): ahora 0.
- **Espejo del fantasma**: si Xfce lo pone en espejo (+0+0), el escritorio de M1 crece más allá de su pantalla física y el recorte de x11vnc queda fuera → imagen congelada en M2. `monitor-fantasma vigilar` lo corrige; además `xfconf displays /Notify=0` en M1 (el diálogo automático de pantallas de Xfce es el sospechoso; Super+P y la tecla de pantalla también pueden provocarlo).
- **No apagar la salida al detener `fantasma-monitor`**: un reinicio mandaba las ventanas del fantasma al laptop. Quitarlo a mano: `monitor-fantasma off`.

- **x11vnc sin `-threads`**: con hilos manda a veces un rectángulo de tamaño negativo
  (`Rect too big: 65535x65528`) que desconecta al visor, y con `-allow` se congela al rechazar
  conexiones (quedan en CLOSE-WAIT). El filtrado por IP lo hace el firewall.
- **Estado de cada segundo en `/run/user`**: en un disco lento escribirlo tardaba >3 s.
- **Audio**: Brave reproduce desde un proceso hijo; la ventana se busca subiendo por los
  procesos padre. Con varias ventanas de la app manda la que tuvo el foco al último.
- **No usar `XFixesChangeCursorByName`** para agrandar cursores: las ventanas quedan apuntando
  al cursor de origen; al liberarlo quedan colgando (no se dibujan y x11vnc cae con señal 11).
  Si ya pasó: `systemd-run --user --unit=fantasma-cursores-sostener python3 sostener_cursores.py`.
- **Sin compositor, no pedir `XCompositeGetOverlayWindow` en bucle**: nadie la retiene, así que
  pedirla y soltarla crea y destruye una ventana de pantalla completa; a 30 Hz eran ~23
  entradas/salidas del puntero por segundo en todas las ventanas y los menús se cerraban solos.
- GTK y Chromium descartan salidas RandR "disconnected": sin el shim, los menús de una ventana
  en el fantasma aparecen en la otra pantalla. Chromium habla XCB directo, por eso el shim
  intercepta también `xcb_send_request`/`xcb_wait_for_reply`/`xcb_poll_for_reply`.
- `~/.xsessionrc` se lee con `set -e`: una línea final `[ … ] && export …` que falle aborta el
  inicio de sesión; usar `if … fi`.
- Recompilar el `.so` en su sitio tumba a los procesos que lo tienen cargado: compilar a otro
  archivo y `mv`.
- Un Chromium/Brave abierto con compositor y que sigue abierto tras apagarlo pinta ventanas
  nuevas en blanco (`No suitable EGL configs`): reiniciarlo. Sin compositor, Chromium sin GPU
  (`--disable-gpu`) no pinta.
- En M2, el visor arranca con el recorte vacío y sin tomar el foco. Así, al reconectar el
  video, el panel superior sigue activando las ventanas locales y el visor queda fuera de la
  lista de tareas.
- El grab de GDK (`Gdk.Seat.grab`) no entregó botones en estas pruebas: el director usa Xlib.
- `xdotool getwindowgeometry` da la Y del cliente con la decoración sumada dos veces;
  `windowmove` absoluto coloca el marco. `xdotool click` (~1 ms) a veces no activa botones
  GTK; `mousedown`, 120 ms, `mouseup` sí.
- `tile_on_move` de xfwm4 apagado en M1: si no, al cruzar el borde la ventana quedaba en
  mosaico en la pantalla de M1.
- Un compositor de xfwm4 en OpenGL congeló un equipo con GPU Intel antigua: M2 usa XRender
  con guardia (`compositor-seguro` + `fantasma-compositor-guardia`, servicio de sistema).

## Licencia

MIT (ver `LICENSE`). La estructura `XRROutputInfo` del shim se copia de `Xrandr.h`
(licencia MIT/X11) para compilar sin el paquete de desarrollo.
