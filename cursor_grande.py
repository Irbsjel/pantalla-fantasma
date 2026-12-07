#!/usr/bin/env python3
"""El cursor real crece al moverlo muy rápido, para ubicarlo de un vistazo.

No hay un segundo cursor: al empezar a crecer se oculta el cursor del sistema
(XFixesHideCursor) y en su lugar se dibuja su misma imagen (la forma actual:
flecha, I de texto, mano…) cargada del tema en alta resolución, anclada a su
punto activo. Al calmarse vuelve a su tamaño con ease-out y se devuelve el
cursor del sistema en el mismo cuadro en que la copia llega a 1x.

A velocidad normal no hace nada. La copia no recibe clics.
"""
import argparse
import atexit
import ctypes as C
import math
import signal
import sys
import time
from pathlib import Path

import cairo_local  # noqa: F401
import cairo  # noqa: E402
import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

UMBRAL = 2600.0     # px/s: debajo de esto el cursor ni se inmuta
SOSTEN = 0.07       # s por encima del umbral antes de empezar a crecer
CRECE = 0.11        # crecimiento exponencial por cuadro (proporcional al exceso)
CALMA = 0.20        # s ya lento antes de empezar a encogerse
ENCOGE = 0.18       # fracción del excedente que se pierde por cuadro (ease-out)
TOPE_PANTALLA = 0.62  # tamaño máximo: fracción de la altura de pantalla
HIRES = 256         # tamaño pedido al tema (se usa el mayor disponible)
CUADRO_MS = 16
SALTO_PX = 180      # un salto de escritorio o una ráfaga acumulada no es una sacudida
REPOSO_MAX = 0.55  # límite aun cuando se pierdan cuadros de la animación
ARRASTRE = Gdk.ModifierType.BUTTON1_MASK | Gdk.ModifierType.BUTTON2_MASK | Gdk.ModifierType.BUTTON3_MASK


# ---------- X11 por ctypes (sin python-xlib) ----------
class XFixesCursorImage(C.Structure):
    _fields_ = [("x", C.c_short), ("y", C.c_short), ("width", C.c_ushort), ("height", C.c_ushort),
                ("xhot", C.c_ushort), ("yhot", C.c_ushort), ("cursor_serial", C.c_ulong),
                ("pixels", C.POINTER(C.c_ulong)), ("atom", C.c_ulong), ("name", C.c_char_p)]


class XcursorImage(C.Structure):
    _fields_ = [("version", C.c_uint), ("size", C.c_uint), ("width", C.c_uint), ("height", C.c_uint),
                ("xhot", C.c_uint), ("yhot", C.c_uint), ("delay", C.c_uint), ("pixels", C.POINTER(C.c_uint32))]


X = C.CDLL("libX11.so.6")
XF = C.CDLL("libXfixes.so.3")
XC = C.CDLL("libXcursor.so.1")
X.XOpenDisplay.restype = C.c_void_p
X.XOpenDisplay.argtypes = [C.c_char_p]
X.XDefaultRootWindow.restype = C.c_ulong
X.XDefaultRootWindow.argtypes = [C.c_void_p]
X.XPending.argtypes = [C.c_void_p]
X.XNextEvent.argtypes = [C.c_void_p, C.c_void_p]
X.XFlush.argtypes = [C.c_void_p]
X.XFree.argtypes = [C.c_void_p]
XF.XFixesGetCursorImage.restype = C.POINTER(XFixesCursorImage)
XF.XFixesGetCursorImage.argtypes = [C.c_void_p]
XF.XFixesSelectCursorInput.argtypes = [C.c_void_p, C.c_ulong, C.c_ulong]
XF.XFixesHideCursor.argtypes = [C.c_void_p, C.c_ulong]
XF.XFixesShowCursor.argtypes = [C.c_void_p, C.c_ulong]
XC.XcursorGetTheme.restype = C.c_char_p
XC.XcursorGetTheme.argtypes = [C.c_void_p]
XC.XcursorLibraryLoadImage.restype = C.POINTER(XcursorImage)
XC.XcursorLibraryLoadImage.argtypes = [C.c_char_p, C.c_char_p, C.c_int]
XC.XcursorImageDestroy.argtypes = [C.POINTER(XcursorImage)]
XC.XcursorGetDefaultSize.argtypes = [C.c_void_p]
XC.XcursorLibraryLoadCursor.restype = C.c_ulong
XC.XcursorLibraryLoadCursor.argtypes = [C.c_void_p, C.c_char_p]
XF.XFixesChangeCursorByName.argtypes = [C.c_void_p, C.c_ulong, C.c_char_p]
X.XFreeCursor.argtypes = [C.c_void_p, C.c_ulong]


class Imagen:
    """Cursor en mapa de bits del tema; `escala` 1 = tamaño real en pantalla."""

    def __init__(self, superficie, hx, hy, ancho_1x):
        self.sup, self.hx, self.hy = superficie, hx, hy
        self.k = ancho_1x / max(superficie.get_width(), superficie.get_height())
        self.ancho_1x = ancho_1x

    def caja(self, e):
        f = e * self.k
        return int(math.ceil(self.sup.get_width() * f)) + 2, int(math.ceil(self.sup.get_height() * f)) + 2

    def punta(self, e):
        f = e * self.k
        return self.hx * f, self.hy * f

    def dibujar(self, cr, e):
        f = e * self.k
        cr.scale(f, f)
        cr.set_source_surface(self.sup, 0, 0)
        cr.get_source().set_filter(cairo.FILTER_GOOD)
        cr.paint()


# Flecha clásica, punta en (0,0), alto 20.6 unidades.
FLECHA = [(0, 0), (0, 17.5), (4.4, 13.6), (7.6, 20.6), (10.6, 19.3), (7.5, 12.5), (13, 12.5)]
NOMBRES_FLECHA = {b"left_ptr", b"default", b"arrow", b"top_left_arrow", b""}


class Flecha:
    """La flecha se dibuja en vector (nítida a cualquier tamaño), ajustada al alto
    y al punto activo de la flecha real del tema para que el relevo no se note."""

    def __init__(self, alto_1x, ancho_1x):
        self.u = alto_1x / 20.6
        self.ancho_1x = ancho_1x
        self.borde = 1.15

    def caja(self, e):
        u = self.u * e
        m = self.borde * u * 2 + 2
        return int(math.ceil(13 * u + 2 * m)), int(math.ceil(20.6 * u + 2 * m))

    def punta(self, e):
        m = self.borde * self.u * e * 2 + 2
        return m, m

    def _trazo(self, cr, e):
        u = self.u * e
        mx, my = self.punta(e)
        for i, (x, y) in enumerate(FLECHA):
            (cr.move_to if i == 0 else cr.line_to)(mx + x * u, my + y * u)
        cr.close_path()

    def dibujar(self, cr, e):
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        self._trazo(cr, e)
        cr.set_source_rgb(1, 1, 1)
        cr.set_line_width(self.borde * self.u * e * 2)
        cr.stroke_preserve()
        cr.set_source_rgb(0.03, 0.03, 0.04)
        cr.fill()


def superficie_desde(pixels, w, h):
    """Pixeles ARGB premultiplicados (como los da X) → ImageSurface ARGB32."""
    sup = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
    stride = sup.get_stride()
    buf = sup.get_data()
    fila = bytearray(stride * h)
    for y in range(h):
        for x in range(w):
            v = pixels[y * w + x] & 0xFFFFFFFF
            o = y * stride + x * 4
            fila[o:o + 4] = v.to_bytes(4, "little")
    buf[:] = bytes(fila)
    sup.mark_dirty()
    return sup


class Sistema:
    def __init__(self):
        self.dpy = X.XOpenDisplay(None)
        if not self.dpy:
            sys.exit("sin DISPLAY")
        self.root = X.XDefaultRootWindow(self.dpy)
        self.tema = XC.XcursorGetTheme(self.dpy) or b"default"
        self.oculto = False
        self.cache = {}
        self.tam_normal = XC.XcursorGetDefaultSize(self.dpy) or 24
        self.cursor_evento = (C.c_long * 24)()
        self.revisar_cursor = True
        self.desproporcionado = False
        self.normal_desde = None
        XF.XFixesSelectCursorInput(self.dpy, self.root, 1)  # DisplayCursorNotifyMask
        X.XFlush(self.dpy)

    def nativo_excesivo(self, ahora):
        while X.XPending(self.dpy):
            X.XNextEvent(self.dpy, C.byref(self.cursor_evento))
            self.revisar_cursor = True
        if self.revisar_cursor or (self.normal_desde is not None and ahora - self.normal_desde >= 0.15):
            self.revisar_cursor = False
            img = XF.XFixesGetCursorImage(self.dpy)
            if img:
                ci = img.contents
                excesivo = max(ci.width, ci.height) > max(128, 3 * self.tam_normal)
                X.XFree(img)
                if excesivo:
                    self.desproporcionado = True
                    self.normal_desde = None
                elif self.desproporcionado:
                    # Mapear la capa cambia transitoriamente el cursor bajo X11.
                    self.normal_desde = self.normal_desde or ahora
                    if ahora - self.normal_desde >= 0.15:
                        self.desproporcionado = False
                        self.normal_desde = None
        return self.desproporcionado

    def ocultar(self, si):
        if si == self.oculto:
            return
        (XF.XFixesHideCursor if si else XF.XFixesShowCursor)(self.dpy, self.root)
        X.XFlush(self.dpy)
        self.oculto = si

    def flecha_del_tema(self):
        tam = XC.XcursorGetDefaultSize(self.dpy) or 24
        hi = XC.XcursorLibraryLoadImage(b"left_ptr", self.tema, tam)
        if not hi:
            return Flecha(tam * 0.65, tam)
        h = hi.contents
        ys = [y for y in range(h.height) for x in range(h.width) if (h.pixels[y * h.width + x] >> 24) & 0xFF > 40]
        res = Flecha((max(ys) - h.yhot) if ys else tam * 0.65, max(h.width, h.height))
        XC.XcursorImageDestroy(hi)
        return res

    def imagen_actual(self):
        img = XF.XFixesGetCursorImage(self.dpy)
        if not img:
            return None
        ci = img.contents
        nombre = ci.name or b""
        clave = (nombre, ci.cursor_serial if not nombre else 0)
        if clave in self.cache:
            X.XFree(img)
            return self.cache[clave]
        ancho_1x = max(ci.width, ci.height)
        res = None
        ys = [y for y in range(ci.height) for x in range(ci.width) if (ci.pixels[y * ci.width + x] >> 24) & 0xFF > 40]
        if ancho_1x < 8 or not ys:
            # Cursor vacío (Barrier o un visor VNC sin forma): se usa la flecha del tema.
            X.XFree(img)
            res = self.flecha_del_tema()
            self.cache[clave] = res
            return res
        if nombre in NOMBRES_FLECHA:
            res = Flecha(max(ys) - ci.yhot, ancho_1x)
        if res is None and nombre:
            hi = XC.XcursorLibraryLoadImage(nombre, self.tema, HIRES)
            if hi:
                h = hi.contents
                res = Imagen(superficie_desde(h.pixels, h.width, h.height), h.xhot, h.yhot, ancho_1x)
                XC.XcursorImageDestroy(hi)
        if res is None:
            sup = superficie_desde(ci.pixels, ci.width, ci.height)
            res = Imagen(sup, ci.xhot, ci.yhot, ancho_1x)
        X.XFree(img)
        self.cache[clave] = res
        return res


# Nombres de cursor del tema que usan las apps; los usa sostener_cursores.py.
# Ojo: XFixesChangeCursorByName deja las ventanas apuntando al cursor de origen; si se libera,
# los cursores quedan colgando (x11vnc cae con señal 11). Por eso aquí no se cambian cursores.
NOMBRES_COMUNES = [b"left_ptr", b"default", b"arrow", b"top_left_arrow", b"xterm", b"text", b"hand2",
                   b"hand1", b"pointer", b"watch", b"wait", b"progress", b"left_ptr_watch", b"fleur",
                   b"crosshair", b"col-resize", b"row-resize", b"grabbing", b"grab"]


class Cursor:
    def __init__(self, args):
        self.args = args
        self.sis = Sistema()
        atexit.register(self.limpiar)
        for s in (signal.SIGTERM, signal.SIGINT):
            signal.signal(s, lambda *_: (self.limpiar(), sys.exit(0)))
        self.dpy = Gdk.Display.get_default()
        self.puntero = self.dpy.get_default_seat().get_pointer()
        self.root = self.dpy.get_default_screen().get_root_window()
        self.win = Gtk.Window(type=Gtk.WindowType.POPUP)
        self.win.set_app_paintable(True)
        self.compuesto = self.win.get_screen().is_composited()
        if self.compuesto and self.win.get_screen().get_rgba_visual():
            self.win.set_visual(self.win.get_screen().get_rgba_visual())
        self.win.set_keep_above(True)
        self.win.set_accept_focus(False)
        self.win.connect("draw", self.pintar)
        # Si el compositor se enciende o apaga, se reinicia (systemd lo levanta) con el modo correcto.
        self.win.get_screen().connect("composited-changed", lambda *_: (self.limpiar(), Gtk.main_quit()))
        self.win.connect("realize", lambda w: w.get_window().input_shape_combine_region(cairo.Region(), 0, 0))
        self.escala = 1.0
        self.vel = 0.0
        self.prev = None
        self.rapido_desde = None
        self.lento_desde = None
        self.visible = False
        self.img = None
        self.lado_actual = None
        self.revisado = 0.0
        self.movio = None
        self.corrigiendo = False
        self._intervalo_ms = CUADRO_MS
        self._tope = None
        GLib.timeout_add(self._intervalo_ms, self.tick)

    def limpiar(self):
        """Nunca dejar el cursor del sistema oculto."""
        self.sis.ocultar(False)

    # ---------- geometría ----------
    def pintar(self, _w, cr):
        if not self.img:
            return False
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)
        self.img.dibujar(cr, self.escala)
        return False

    def forma(self, w, h):
        if self.compuesto:
            return
        mask = cairo.ImageSurface(cairo.FORMAT_A1, w, h)
        cr = cairo.Context(mask)
        self.img.dibujar(cr, self.escala)
        self.win.get_window().shape_combine_region(Gdk.cairo_region_create_from_surface(mask), 0, 0)

    def _reprogramar(self, ms):
        if ms != self._intervalo_ms:
            self._intervalo_ms = ms
            GLib.timeout_add(ms, self.tick)
            return False
        return True

    # ---------- bucle ----------
    def tick(self):
        ahora = time.monotonic()
        dt = self._intervalo_ms / 1000
        _w, x, y, mods = self.root.get_device_position(self.puntero)
        movido = False
        if self.prev:
            px, py, pt = self.prev
            dt = max(ahora - pt, 1e-3)
            distancia = math.hypot(x - px, y - py)
            if distancia:
                self.movio = ahora
                movido = True
            if distancia > SALTO_PX:
                self.vel = 0.0
                self.rapido_desde = None
            else:
                self.vel += (distancia / dt - self.vel) * (1 - math.exp(-dt / 0.05))
        self.prev = (x, y, ahora)
        if self.args.hasta_x and x >= self.args.hasta_x:
            self.vel, self.escala = 0.0, 1.0
            self.rapido_desde = None
            self.corrigiendo = False
            self.actualizar_capa(x, y, ahora)
            reposo = not movido and self.movio is not None and ahora - self.movio >= REPOSO_MAX
            return self._reprogramar(60 if reposo else CUADRO_MS)

        # Una aplicación puede dejar un cursor nativo enorme aunque no haya animación.
        # En ese caso se usa la flecha del tema con el mismo punto activo.
        excesivo = self.sis.nativo_excesivo(ahora)
        if excesivo != self.corrigiendo:
            self.corrigiendo = excesivo
            self.img = self.sis.flecha_del_tema() if excesivo else None
            self.lado_actual = None
            self.escala = 1.0

        if self.movio is not None and ahora - self.movio >= REPOSO_MAX:
            self.vel, self.escala = 0.0, 1.0
            self.rapido_desde = None
        # Arrastrando (barra de scroll, ventanas, selección) uno sabe dónde está el cursor:
        # ir rápido con un botón abajo no es buscarlo.
        if mods & ARRASTRE:
            self.vel = 0.0

        if movido or self._tope is None:
            self._tope = TOPE_PANTALLA * self.dpy.get_monitor_at_point(x, y).get_geometry().height
        tope = self._tope
        if self.vel > UMBRAL:
            self.lento_desde = None
            self.rapido_desde = self.rapido_desde or ahora
            if ahora - self.rapido_desde >= SOSTEN:
                if self.escala == 1.0 and not self.corrigiendo:
                    self.img = self.sis.imagen_actual()
                if self.img:
                    tope_esc = max(1.0, tope / max(1, self.img.ancho_1x))
                    exceso = min(self.vel / UMBRAL - 1.0, 2.5)
                    self.escala = min(tope_esc, self.escala * (1 + CRECE * (0.4 + exceso)))
        else:
            self.rapido_desde = None
            self.lento_desde = self.lento_desde or ahora
            if ahora - self.lento_desde >= CALMA and self.escala > 1.0:
                self.escala = 1.0 + (self.escala - 1.0) * (1 - ENCOGE) ** (dt * 1000 / CUADRO_MS)
                if self.escala < 1.03:
                    self.escala = 1.0

        self.actualizar_capa(x, y, ahora)
        reposo = (not self.visible and not self.corrigiendo and self.vel == 0.0
                  and not movido and self.movio is not None and ahora - self.movio >= REPOSO_MAX)
        return self._reprogramar(60 if reposo else CUADRO_MS)

    def actualizar_capa(self, x, y, ahora):
        if self.escala > 1.0 and self.img and self.visible and not self.corrigiendo and ahora - self.revisado > 0.1:
            self.revisado = ahora
            nueva = self.sis.imagen_actual()
            if nueva is not None and nueva is not self.img:
                self.img = nueva
                self.lado_actual = None
        if (self.escala > 1.0 or self.corrigiendo) and self.img:
            w, h = self.img.caja(self.escala)
            px, py = self.img.punta(self.escala)
            if not self.visible:
                self.win.resize(w, h)
                self.win.show_all()
                self.visible = True
            if (w, h) != self.lado_actual:
                self.win.resize(w, h)
                self.forma(w, h)
                self.lado_actual = (w, h)
                self.win.queue_draw()
            self.win.move(int(round(x - px)), int(round(y - py)))
            self.sis.ocultar(True)
        elif self.visible:
            self.sis.ocultar(False)
            self.win.hide()
            self.visible = False
            self.lado_actual = None
            self.img = None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hasta-x", type=int, default=0,
                    help="no crecer a la derecha de esta x (M1: el monitor fantasma lo dibuja M2)")
    Cursor(ap.parse_args())
    Gtk.main()


if __name__ == "__main__":
    main()
