#!/usr/bin/env python3
"""M1: director del cursor único entre M1 y M2 (reemplaza a Barrier).

Universo de un solo cursor: la pantalla del laptop (LVDS-1) y, a su derecha, el monitor
fantasma (VGA-1, mismo tamaño que la pantalla de M2). M2 muestra su escritorio real y,
encima, solo las ventanas de M1 que hay en el fantasma (vista_extension.py).

Con el cursor en el fantasma, lo que hay debajo decide quién recibe mouse y teclado:
  * sobre una ventana (o menú) de M1  → M1, nativo;
  * sobre cualquier otra cosa         → M2: el director toma (grab) mouse y teclado de M1
                                         y los manda a M2, que los inyecta con XTest.
Mientras haya un botón o tecla abajo no se cambia de dueño (arrastres y atajos enteros).
El mouse y el teclado físicos de M2 llegan a M1 por entrada_unica.py, así que cualquiera
de los dos maneja el mismo cursor, uno a la vez.

Además: al soltar una ventana de M1 a caballo entre las dos pantallas, se acomoda entera
del lado donde quedó la mayor parte.

Protocolo hacia M2 (TCP, dentro de una VPN; primera línea = clave compartida):
  {"r": [[x,y,w,h],...]}  ventanas de M1 en el fantasma, coordenadas del fantasma
  {"p": [x,y] | null}     cursor en el fantasma (null: está en el laptop)
  {"b": [boton, 1|0]}     botón (4-7 = rueda) para inyectar en M2
  {"k": [keycode, 1|0]}   tecla (mismo mapa latam/pc105 en las dos)
"""
import ctypes as C
import json
import select
import socket
import subprocess
import sys
import threading
import time

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkX11", "3.0")
from gi.repository import Gdk, GdkX11, GLib, Gtk  # noqa: E402

import config  # noqa: E402
from randr_actual import Randr  # noqa: E402

DESTINO = (config.M2_IP, config.PUERTO_DIRECTOR)
CLAVE = config.CLAVE
SALIDA = config.SALIDA_FANTASMA
BOTONES = Gdk.ModifierType.BUTTON1_MASK | Gdk.ModifierType.BUTTON2_MASK | Gdk.ModifierType.BUTTON3_MASK


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# ------------------------------------------------------------------ árbol de ventanas (Xlib)
class XWindowAttributes(C.Structure):
    _fields_ = [("x", C.c_int), ("y", C.c_int), ("width", C.c_int), ("height", C.c_int),
                ("border_width", C.c_int), ("depth", C.c_int), ("visual", C.c_void_p), ("root", C.c_ulong),
                ("class_", C.c_int), ("bit_gravity", C.c_int), ("win_gravity", C.c_int),
                ("backing_store", C.c_int), ("backing_planes", C.c_ulong), ("backing_pixel", C.c_ulong),
                ("save_under", C.c_int), ("colormap", C.c_ulong), ("map_installed", C.c_int),
                ("map_state", C.c_int), ("all_event_masks", C.c_long), ("your_event_mask", C.c_long),
                ("do_not_propagate_mask", C.c_long), ("override_redirect", C.c_int), ("screen", C.c_void_p)]


IsViewable, InputOutput = 2, 1


class Arbol:
    """Rectángulos de lo que M1 dibuja en el fantasma: marcos de ventanas administradas y
    ventanas override-redirect (menús, tooltips, listas desplegables)."""

    def __init__(self):
        self.x = C.CDLL("libX11.so.6")
        self.xc = C.CDLL("libXcomposite.so.1")
        self.x.XOpenDisplay.restype = C.c_void_p
        self.x.XOpenDisplay.argtypes = [C.c_char_p]
        self.x.XDefaultRootWindow.restype = C.c_ulong
        self.x.XDefaultRootWindow.argtypes = [C.c_void_p]
        self.x.XSelectInput.argtypes = [C.c_void_p, C.c_ulong, C.c_long]
        self.x.XConnectionNumber.argtypes = [C.c_void_p]
        self.x.XPending.argtypes = [C.c_void_p]
        self.x.XNextEvent.argtypes = [C.c_void_p, C.POINTER(XEvento)]
        self.x.XQueryTree.argtypes = [C.c_void_p, C.c_ulong, C.POINTER(C.c_ulong), C.POINTER(C.c_ulong),
                                      C.POINTER(C.POINTER(C.c_ulong)), C.POINTER(C.c_uint)]
        self.x.XGetWindowAttributes.argtypes = [C.c_void_p, C.c_ulong, C.POINTER(XWindowAttributes)]
        self.x.XFree.argtypes = [C.c_void_p]
        self.x.XInternAtom.restype = C.c_ulong
        self.x.XInternAtom.argtypes = [C.c_void_p, C.c_char_p, C.c_int]
        self.x.XGetWindowProperty.argtypes = [C.c_void_p, C.c_ulong, C.c_ulong, C.c_long, C.c_long, C.c_int,
                                              C.c_ulong, C.POINTER(C.c_ulong), C.POINTER(C.c_int),
                                              C.POINTER(C.c_ulong), C.POINTER(C.c_ulong),
                                              C.POINTER(C.POINTER(C.c_ubyte))]
        self.x.XSetErrorHandler.argtypes = [C.c_void_p]
        self.xc.XCompositeGetOverlayWindow.restype = C.c_ulong
        self.xc.XCompositeGetOverlayWindow.argtypes = [C.c_void_p, C.c_ulong]
        self.xc.XCompositeReleaseOverlayWindow.argtypes = [C.c_void_p, C.c_ulong]
        # Una ventana que se cierra entre la consulta y sus atributos no debe tumbar el proceso.
        self._err = C.CFUNCTYPE(C.c_int, C.c_void_p, C.c_void_p)(lambda d, e: 0)
        self.x.XSetErrorHandler(C.cast(self._err, C.c_void_p))
        self.dpy = self.x.XOpenDisplay(None)
        self.root = self.x.XDefaultRootWindow(self.dpy)
        self.x.XSelectInput(self.dpy, self.root, 1 << 19)  # SubstructureNotifyMask
        self.fd = self.x.XConnectionNumber(self.dpy)
        self.a_tipo = self.x.XInternAtom(self.dpy, b"_NET_WM_WINDOW_TYPE", 0)
        self.a_desktop = self.x.XInternAtom(self.dpy, b"_NET_WM_WINDOW_TYPE_DESKTOP", 0)
        self.a_cm = self.x.XInternAtom(self.dpy, b"_NET_WM_CM_S0", 0)
        self.x.XGetSelectionOwner.restype = C.c_ulong
        self.x.XGetSelectionOwner.argtypes = [C.c_void_p, C.c_ulong]
        self.xe = C.CDLL("libXext.so.6")
        self.xe.XShapeGetRectangles.restype = C.c_void_p
        self.xe.XShapeGetRectangles.argtypes = [C.c_void_p, C.c_ulong, C.c_int, C.POINTER(C.c_int), C.POINTER(C.c_int)]
        self.excluir_cache = {}
        self.propias = set()

    def esperar_cambios(self, plazo):
        """Despierta al mapear, ocultar o mover ventanas hijas de la raíz."""
        if not self.x.XPending(self.dpy):
            select.select([self.fd], [], [], plazo)
        evento = XEvento()
        pendientes = self.x.XPending(self.dpy)
        for _ in range(pendientes):
            self.x.XNextEvent(self.dpy, C.byref(evento))

    def overlay(self):
        """Ventana de composición (picom): cubre todo y no es una ventana de M1.
        Sin compositor nadie la retiene: pedirla la crea y soltarla la destruye, y a 30 Hz
        eso manda entradas/salidas del puntero a todas las ventanas (cerraba los menús)."""
        if not self.x.XGetSelectionOwner(self.dpy, self.a_cm):
            return 0
        w = self.xc.XCompositeGetOverlayWindow(self.dpy, self.root)
        self.xc.XCompositeReleaseOverlayWindow(self.dpy, self.root)
        return w

    def es_escritorio(self, w):
        if w not in self.excluir_cache:
            tipo, fmt, n, resto = C.c_ulong(), C.c_int(), C.c_ulong(), C.c_ulong()
            datos = C.POINTER(C.c_ubyte)()
            es = False
            if self.x.XGetWindowProperty(self.dpy, w, self.a_tipo, 0, 8, 0, 4, C.byref(tipo), C.byref(fmt),
                                         C.byref(n), C.byref(resto), C.byref(datos)) == 0 and datos:
                atomos = C.cast(datos, C.POINTER(C.c_ulong))
                es = any(atomos[i] == self.a_desktop for i in range(n.value))
                self.x.XFree(datos)
            self.excluir_cache[w] = es
        return self.excluir_cache[w]

    def sin_entrada(self, w):
        """Ventanas que no aceptan clics (forma de entrada vacía), como la capa del cursor
        gigante: no son de M1 para el clic ni deben verse en M2."""
        n, orden = C.c_int(), C.c_int()
        r = self.xe.XShapeGetRectangles(self.dpy, w, 2, C.byref(n), C.byref(orden))  # 2 = ShapeInput
        if r:
            self.x.XFree(r)
        return n.value == 0

    def rects(self, z):
        raiz, padre = C.c_ulong(), C.c_ulong()
        hijos, n = C.POINTER(C.c_ulong)(), C.c_uint()
        if not self.x.XQueryTree(self.dpy, self.root, C.byref(raiz), C.byref(padre), C.byref(hijos), C.byref(n)):
            return []
        ids = [hijos[i] for i in range(n.value)]
        if hijos:
            self.x.XFree(hijos)
        if len(self.excluir_cache) > 2000:
            self.excluir_cache.clear()
        ov = self.overlay()
        res = []
        at = XWindowAttributes()
        for w in ids:
            if w == ov or w in self.propias:
                continue
            if not self.x.XGetWindowAttributes(self.dpy, w, C.byref(at)):
                continue
            if at.map_state != IsViewable or at.class_ != InputOutput:
                continue
            b = at.border_width
            x0, y0 = max(at.x, z[0]), max(at.y, z[1])
            x1 = min(at.x + at.width + 2 * b, z[0] + z[2])
            y1 = min(at.y + at.height + 2 * b, z[1] + z[3])
            if x1 <= x0 or y1 <= y0:
                continue
            if self.es_escritorio(w) or self.sin_entrada(w):
                continue
            res.append([x0 - z[0], y0 - z[1], x1 - x0, y1 - y0])
        return res


# ------------------------------------------------------------------ captura (Xlib)
class XButtonEvent(C.Structure):
    _fields_ = [("type", C.c_int), ("serial", C.c_ulong), ("send_event", C.c_int), ("display", C.c_void_p),
                ("window", C.c_ulong), ("root", C.c_ulong), ("subwindow", C.c_ulong), ("time", C.c_ulong),
                ("x", C.c_int), ("y", C.c_int), ("x_root", C.c_int), ("y_root", C.c_int),
                ("state", C.c_uint), ("button", C.c_uint), ("same_screen", C.c_int)]


class XEvento(C.Union):
    _fields_ = [("type", C.c_int), ("xbutton", XButtonEvent), ("pad", C.c_long * 24)]


KeyPress, KeyRelease, ButtonPress, ButtonRelease = 2, 3, 4, 5


class Captura:
    """Toma mouse y teclado de M1 con XGrabPointer/XGrabKeyboard sobre la raíz, en su propia
    conexión. (El grab de GDK no entrega los botones; este sí, y la rueda llega como 4-7.)"""

    def __init__(self, al_evento):
        self.x = C.CDLL("libX11.so.6")
        self.x.XInitThreads()
        self.x.XOpenDisplay.restype = C.c_void_p
        self.x.XOpenDisplay.argtypes = [C.c_char_p]
        self.x.XDefaultRootWindow.restype = C.c_ulong
        self.x.XDefaultRootWindow.argtypes = [C.c_void_p]
        self.x.XGrabPointer.argtypes = [C.c_void_p, C.c_ulong, C.c_int, C.c_uint, C.c_int, C.c_int,
                                        C.c_ulong, C.c_ulong, C.c_ulong]
        self.x.XGrabKeyboard.argtypes = [C.c_void_p, C.c_ulong, C.c_int, C.c_int, C.c_int, C.c_ulong]
        self.x.XUngrabPointer.argtypes = [C.c_void_p, C.c_ulong]
        self.x.XUngrabKeyboard.argtypes = [C.c_void_p, C.c_ulong]
        self.x.XFlush.argtypes = [C.c_void_p]
        self.x.XNextEvent.argtypes = [C.c_void_p, C.POINTER(XEvento)]
        self.x.XkbSetDetectableAutoRepeat.argtypes = [C.c_void_p, C.c_int, C.c_void_p]
        self.dpy = self.x.XOpenDisplay(None)
        self.root = self.x.XDefaultRootWindow(self.dpy)
        # Autorrepetición sin pares falsos de soltar/apretar: M2 repite por su cuenta.
        self.x.XkbSetDetectableAutoRepeat(self.dpy, 1, None)
        self.al_evento = al_evento
        self.activa = False
        threading.Thread(target=self.leer, daemon=True).start()

    def tomar(self):
        mask = (1 << 2) | (1 << 3)  # ButtonPressMask | ButtonReleaseMask
        p = self.x.XGrabPointer(self.dpy, self.root, 0, mask, 1, 1, 0, 0, 0)
        if p != 0:
            self.x.XFlush(self.dpy)
            return False  # un menú u otro programa tiene el mouse
        k = self.x.XGrabKeyboard(self.dpy, self.root, 0, 1, 1, 0)
        if k != 0:
            self.x.XUngrabPointer(self.dpy, 0)
            self.x.XFlush(self.dpy)
            return False
        self.x.XFlush(self.dpy)
        self.activa = True
        return True

    def soltar(self):
        self.activa = False
        self.x.XUngrabPointer(self.dpy, 0)
        self.x.XUngrabKeyboard(self.dpy, 0)
        self.x.XFlush(self.dpy)

    def leer(self):
        ev = XEvento()
        while True:
            self.x.XNextEvent(self.dpy, C.byref(ev))
            t = ev.type
            if t in (ButtonPress, ButtonRelease):
                b = ev.xbutton
                GLib.idle_add(self.al_evento, "b", b.button, 1 if t == ButtonPress else 0, b.x_root, b.y_root)
            elif t in (KeyPress, KeyRelease):
                b = ev.xbutton  # XKeyEvent tiene la misma disposición; keycode ocupa el lugar de button
                GLib.idle_add(self.al_evento, "k", b.button, 1 if t == KeyPress else 0, b.x_root, b.y_root)


# ------------------------------------------------------------------ director
class Director:
    def __init__(self):
        self.dpy = Gdk.Display.get_default()
        self.seat = self.dpy.get_default_seat()
        self.puntero = self.seat.get_pointer()
        self.raiz = Gdk.get_default_root_window()
        self.sock = None
        self.ult_intento = 0.0
        self.ult_r = None
        self.ult_p = "x"
        self.ult_envio_r = 0.0
        self.geometria = (None, [])
        self.rects = []
        self.modo = "m1"
        self.abajo = set()  # ('b'|'k', código) mandados a M2 y aún abajo
        self.b_antes = False
        self.arrastre = None  # (xid, marco) de la ventana activa al apretar, para acomodarla al soltar

        self.cap = Captura(self.al_evento)
        self._puntero_ms = 8
        self._ult_xy = None
        self._quieto_desde = time.monotonic()

        GLib.timeout_add(self._puntero_ms, self.tick_puntero)
        GLib.timeout_add(40, self.tick_ventanas)
        threading.Thread(target=self.leer_geometria, daemon=True).start()

    # ---------- geometría ----------
    def zona(self):
        return self.geometria[0]

    def leer_geometria(self):
        """Las consultas del árbol y RandR pueden tardar con X ocupado."""
        arbol = Arbol()
        zona, revisar, randr = None, 0.0, None
        while True:
            ahora = time.monotonic()
            if ahora >= revisar:
                # Sin `xrandr`: hace que Xorg relea el EDID por DDC y congela X (tirones en el
                # video). La consulta «current» no toca el hardware y es barata: cada 2 s.
                revisar = ahora + 2.0
                try:
                    randr = randr or Randr()
                    zona = randr.salidas().get(SALIDA)
                except OSError:
                    randr = None  # X no disponible: conservar la última geometría conocida.
            self.geometria = (zona, arbol.rects(zona) if zona else [])
            time.sleep(max(0.01, 0.04 - (time.monotonic() - ahora)))
            # El sondeo de respaldo cubre las formas de entrada y el compositor,
            # que pueden cambiar sin una notificación de la raíz.
            arbol.esperar_cambios(min(0.5, max(0, revisar - time.monotonic())))

    def sobre_m1(self, fx, fy):
        return any(r[0] <= fx < r[0] + r[2] and r[1] <= fy < r[1] + r[3] for r in self.rects)

    # ---------- envío ----------
    def enviar(self, obj):
        if self.sock is None:
            ahora = time.time()
            if ahora - self.ult_intento < 2:
                return False  # sin esto, con M2 apagado cada cuadro esperaría 2 s a conectar
            self.ult_intento = ahora
            try:
                s = socket.create_connection(DESTINO, timeout=0.15)
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                config.vivo_tcp(s)  # M2 caído sin cerrar: el kernel corta en ~4 s y se suelta el grab
                s.settimeout(0.08)
                s.sendall((CLAVE + "\n").encode())
                self.sock = s
                self.ult_r, self.ult_p = None, "x"
                # M2 no manda nada: si el socket se vuelve legible es que lo cerró (reinicio de la vista).
                GLib.io_add_watch(s.fileno(), GLib.PRIORITY_DEFAULT, GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR,
                                  self.socket_cerrado, s)
                log("conectado a M2")
            except OSError:
                return False
        try:
            self.sock.sendall((json.dumps(obj, separators=(",", ":")) + "\n").encode())
            return True
        except OSError:
            log("conexión con M2 perdida")
            self.sock.close()
            self.sock = None
            if self.modo == "m2":
                self.cambiar("m1")
            return False

    def socket_cerrado(self, _fd, _cond, s):
        if self.sock is s:
            log("M2 cerró la conexión")
            s.close()
            self.sock = None
            self.ult_intento = 0.0  # reconectar en el siguiente cuadro
            if self.modo == "m2":
                self.cambiar("m1")
        return False

    # ---------- bucles ----------
    def tick_puntero(self):
        z = self.zona()
        _w, x, y, mask = self.raiz.get_device_position(self.puntero)
        botones = bool(mask & BOTONES)
        p = None
        if z:
            dentro = z[0] <= x < z[0] + z[2] and z[1] <= y < z[1] + z[3]
            fx, fy = x - z[0], y - z[1]
            if dentro:
                p = [fx, fy]
            elif self.modo == "m2":
                # Arrastre empezado en M2 que se sale hacia el laptop: el cursor de M2 se queda en el borde.
                p = [min(max(fx, 0), z[2] - 1), min(max(fy, 0), z[3] - 1)]
            deseado = "m2" if dentro and not self.sobre_m1(fx, fy) and self.sock is not None else "m1"
            if deseado != self.modo and not botones and not self.abajo:
                log(f"cambio {self.modo}->{deseado} en ({x},{y}) dentro={dentro} sobre_m1={self.sobre_m1(fx, fy)} "
                    f"sock={self.sock is not None} rects={len(self.rects)}")
                self.cambiar(deseado)
        elif self.modo == "m2":
            # El fantasma desapareció (Xfce lo quitó o lo movió): M1 recupera su mouse y teclado
            # en vez de seguir mandándolos a M2 con el cursor oculto.
            log("sin zona fantasma: M1 recupera la entrada")
            self.cambiar("m1")
        if p != self.ult_p:
            self.ult_p = p
            self.enviar({"p": p})
        self.vigilar_arrastre(botones)
        ahora = time.monotonic()
        xy = (x, y)
        if xy != self._ult_xy or botones:
            self._ult_xy = xy
            self._quieto_desde = ahora
            deseado_ms = 8
        elif ahora - self._quieto_desde > 0.4:
            deseado_ms = 32
        else:
            deseado_ms = 8
        if deseado_ms != self._puntero_ms:
            self._puntero_ms = deseado_ms
            GLib.timeout_add(deseado_ms, self.tick_puntero)
            return False
        return True

    def tick_ventanas(self):
        _, self.rects = self.geometria
        ahora = time.time()
        if self.rects != self.ult_r or ahora - self.ult_envio_r > 5:
            self.ult_r = self.rects
            self.ult_envio_r = ahora
            self.enviar({"r": self.rects})
        return True

    # ---------- dueño del mouse/teclado ----------
    def cambiar(self, modo):
        if modo == "m2":
            if not self.cap.tomar():
                return  # se reintenta en el siguiente cuadro
            self.modo = "m2"
            log("manda M2 (cursor sobre algo de M2)")
        else:
            self.cap.soltar()
            self.modo = "m1"
            log("manda M1")
            for tipo, cod in list(self.abajo):
                self.enviar({tipo: [cod, 0]})
            self.abajo.clear()

    def al_evento(self, tipo, cod, abajo, xr, yr):
        """Botón o tecla capturados mientras manda M2: se mandan a M2 (en el hilo de GLib)."""
        if self.modo != "m2":
            return False
        if tipo == "k" and abajo and ("k", cod) in self.abajo:
            return False  # autorrepetición: M2 repite por su cuenta
        if tipo == "b":
            z = self.zona()
            if z:  # posición exacta del clic antes del botón
                self.ult_p = [xr - z[0], yr - z[1]]
                self.enviar({"p": self.ult_p})
        ok = self.enviar({tipo: [cod, abajo]})
        (self.abajo.add if abajo else self.abajo.discard)((tipo, cod))
        if tipo == "b":
            log("botón", cod, "abajo" if abajo else "arriba", "→ M2", self.ult_p, "enviado" if ok else "FALLÓ")
        return False

    # ---------- ventanas enteras ----------
    def vigilar_arrastre(self, botones):
        """Al soltar una ventana de M1 a caballo entre laptop y fantasma, se acomoda entera."""
        if self.modo != "m1":
            self.b_antes = botones
            return
        if botones and not self.b_antes:
            try:  # hilo de GTK: un xdotool colgado congelaría el director entero
                r = subprocess.run(["xdotool", "getactivewindow"], capture_output=True, text=True, timeout=1)
                xid = r.stdout.strip()
            except subprocess.TimeoutExpired:
                xid = ""
            self.arrastre = (xid, self.marco(xid)) if xid else None
        elif not botones and self.b_antes and self.arrastre:
            xid, antes = self.arrastre
            self.arrastre = None
            GLib.timeout_add(120, self.acomodar, xid, antes)
        self.b_antes = botones

    def marco(self, xid):
        try:
            w = GdkX11.X11Window.foreign_new_for_display(self.dpy, int(xid))
        except Exception:  # noqa: BLE001
            return None
        if not w:
            return None
        f = w.get_frame_extents()
        estado = w.get_state()
        return (f.x, f.y, f.width, f.height, bool(estado & (Gdk.WindowState.MAXIMIZED | Gdk.WindowState.FULLSCREEN)))

    def acomodar(self, xid, antes):
        z = self.zona()
        ahora = self.marco(xid)
        if not z or not ahora or ahora == antes or ahora[4]:
            return False
        x, y, w, h, _max = ahora
        borde = z[0]
        if not (x < borde < x + w):
            return False
        en_fantasma = (x + w - borde) > (borde - x)
        if en_fantasma:
            nx = borde
            nh_max = z[3]
            ny = min(max(y, z[1]), z[1] + max(0, nh_max - h))
        else:
            nx = max(0, borde - w)
            alto_laptop = self.dpy.get_monitor(0).get_geometry().height
            ny = min(max(y, 0), max(0, alto_laptop - h))
        # windowmove absoluto coloca el MARCO en (nx, ny) (medido); --relative arrastra el desfase de la decoración.
        try:
            subprocess.run(["xdotool", "windowmove", xid, str(nx), str(ny)], capture_output=True, timeout=1)
        except subprocess.TimeoutExpired:
            return False
        log("ventana acomodada entera en", "el fantasma (M2)" if en_fantasma else "el laptop (M1)")
        return False


def main():
    Director()
    Gtk.main()


if __name__ == "__main__":
    sys.exit(main())
