#!/usr/bin/env python3
"""Geometría de las salidas sin sondear el hardware.

`xrandr` (incluso con --current --listmonitors) hace que Xorg relea el EDID del laptop por
DDC: medido en M1, cada llamada bloquea el servidor X decenas de ms y el sondeo cada pocos
segundos se veía como tirones periódicos en el video. XRRGetScreenResourcesCurrent devuelve
la configuración vigente sin tocar el hardware.

Uso: randr_actual.py            → «PANTALLA WxH» y una línea «SALIDA WxH+X+Y» por salida activa
     randr_actual.py SALIDA     → solo «WxH+X+Y» de esa salida (código 1 si no está activa,
                                  2 si no hay display)
     randr_actual.py --guardia SALIDA LOCAL W H orden…  → repone la salida si se mueve
"""
import ctypes as C
import sys


class _Recursos(C.Structure):
    _fields_ = [("timestamp", C.c_ulong), ("config_timestamp", C.c_ulong),
                ("ncrtc", C.c_int), ("crtcs", C.POINTER(C.c_ulong)),
                ("noutput", C.c_int), ("outputs", C.POINTER(C.c_ulong))]


class _Salida(C.Structure):
    _fields_ = [("timestamp", C.c_ulong), ("crtc", C.c_ulong),
                ("name", C.c_char_p), ("name_len", C.c_int)]


class _Crtc(C.Structure):
    _fields_ = [("timestamp", C.c_ulong), ("x", C.c_int), ("y", C.c_int),
                ("width", C.c_uint), ("height", C.c_uint)]


_x = C.CDLL("libX11.so.6")
_xr = C.CDLL("libXrandr.so.2")
_x.XOpenDisplay.restype = C.c_void_p
_x.XOpenDisplay.argtypes = [C.c_char_p]
_x.XDefaultRootWindow.restype = C.c_ulong
_x.XDefaultRootWindow.argtypes = [C.c_void_p]
_x.XDisplayWidth.argtypes = _x.XDisplayHeight.argtypes = [C.c_void_p, C.c_int]
_x.XDefaultScreen.argtypes = [C.c_void_p]
_x.XCloseDisplay.argtypes = [C.c_void_p]
_xr.XRRGetScreenResourcesCurrent.restype = C.POINTER(_Recursos)
_xr.XRRGetScreenResourcesCurrent.argtypes = [C.c_void_p, C.c_ulong]
_xr.XRRGetOutputInfo.restype = C.POINTER(_Salida)
_xr.XRRGetOutputInfo.argtypes = [C.c_void_p, C.POINTER(_Recursos), C.c_ulong]
_xr.XRRGetCrtcInfo.restype = C.POINTER(_Crtc)
_xr.XRRGetCrtcInfo.argtypes = [C.c_void_p, C.POINTER(_Recursos), C.c_ulong]
for _f in ("XRRFreeScreenResources", "XRRFreeOutputInfo", "XRRFreeCrtcInfo"):
    getattr(_xr, _f).argtypes = [C.c_void_p]


class Randr:
    def __init__(self, dpy=None):
        self.d = _x.XOpenDisplay(dpy)
        if not self.d:
            raise OSError("no abre el display")
        self.raiz = _x.XDefaultRootWindow(self.d)

    def pantalla(self):
        """(ancho, alto) actuales de la pantalla X. Con RandR XDisplayWidth se actualiza
        solo al procesar eventos, así que se calcula de las salidas."""
        sal = self.salidas()
        if not sal:
            n = _x.XDefaultScreen(self.d)
            return _x.XDisplayWidth(self.d, n), _x.XDisplayHeight(self.d, n)
        return (max(x + w for x, y, w, h in sal.values()), max(y + h for x, y, w, h in sal.values()))

    def salidas(self):
        """{nombre: (x, y, w, h)} de las salidas con CRTC (encendidas)."""
        res = _xr.XRRGetScreenResourcesCurrent(self.d, self.raiz)
        if not res:
            return {}
        try:
            r = res.contents
            fuera = {}
            for i in range(r.noutput):
                info = _xr.XRRGetOutputInfo(self.d, res, r.outputs[i])
                if not info:
                    continue
                try:
                    if info.contents.crtc:
                        c = _xr.XRRGetCrtcInfo(self.d, res, info.contents.crtc)
                        if c:
                            cc = c.contents
                            fuera[info.contents.name.decode()] = (cc.x, cc.y, cc.width, cc.height)
                            _xr.XRRFreeCrtcInfo(c)
                finally:
                    _xr.XRRFreeOutputInfo(info)
            return fuera
        finally:
            _xr.XRRFreeScreenResources(res)

    def cerrar(self):
        if self.d:
            _x.XCloseDisplay(self.d)
            self.d = None


def guardia(salida, local, ancho, alto, reponer, cada=1.0):
    """Mantiene la salida fantasma a la derecha de la local. Xfce (diálogo de pantallas,
    Super+P o la tecla de pantalla) puede ponerla en espejo en +0+0: el escritorio de M1 crece
    más allá de su pantalla física, el recorte de x11vnc queda fuera y M2 ve la imagen
    congelada. `reponer` se ejecuta cuando la geometría no es la esperada."""
    import subprocess
    import time
    r, malas = None, 0
    while True:
        try:
            r = r or Randr()
            sal = r.salidas()
        except OSError:
            r = None  # sin sesión gráfica todavía o se cerró: reintentar
            time.sleep(5)
            continue
        loc = sal.get(local)
        esperado = (loc[0] + loc[2], loc[1], ancho, alto) if loc else None
        if esperado and sal.get(salida) != esperado:
            malas += 1
            # Dos lecturas seguidas: no pelear con un cambio a medias.
            if malas >= 2:
                print(f"{salida} en {sal.get(salida)}, debe ir en {esperado}: se repone", flush=True)
                try:
                    subprocess.run(reponer, timeout=60)
                except subprocess.TimeoutExpired:
                    print("reponer tardó más de 60 s; se reintenta", flush=True)
                malas = 0
        else:
            malas = 0
        time.sleep(cada)


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--guardia":
        _, _, salida, local, ancho, alto, *reponer = sys.argv
        guardia(salida, local, int(ancho), int(alto), reponer)
        return
    try:
        r = Randr()
    except OSError:
        sys.exit(2)
    sal = r.salidas()
    if len(sys.argv) > 1:
        g = sal.get(sys.argv[1])
        if not g:
            sys.exit(1)
        print(f"{g[2]}x{g[3]}+{g[0]}+{g[1]}")
        return
    w, h = r.pantalla()
    print(f"PANTALLA {w}x{h}")
    for n, (x, y, ww, hh) in sorted(sal.items()):
        print(f"{n} {ww}x{hh}+{x}+{y}")


if __name__ == "__main__":
    main()
