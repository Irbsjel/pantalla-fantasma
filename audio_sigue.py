#!/usr/bin/env python3
"""M1: el audio de cada app suena donde está su ventana.

Si la ventana está en el monitor fantasma (se ve en M2), su audio va al túnel de PulseAudio
hacia las bocinas de M2 (`fantasma_m2`); si está en la pantalla de M1, a la salida normal.
Con varias ventanas de la misma app manda la última que tuvo el foco. Si el túnel no
existe (M2 apagada), todo se queda en M1.

M2 debe aceptar la conexión (`audio-receptor`). El túnel va por la VPN (M2_IP): cifrado.
"""
import ctypes as C
import json
import os
import subprocess
import time

import config

TUNEL = "fantasma_m2"
ESPERA_ACTIVA = 0.6
ESPERA_OCIOSA = 2.0


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def pactl(*args):
    r = subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=5)
    return r.stdout if r.returncode == 0 else None


class X:
    """Ventanas de la sesión (lista, PID, posición, foco) por Xlib, sin procesos externos."""

    def __init__(self):
        self.x = C.CDLL("libX11.so.6")
        self.x.XOpenDisplay.restype = C.c_void_p
        self.x.XDefaultRootWindow.restype = C.c_ulong
        self.x.XDefaultRootWindow.argtypes = [C.c_void_p]
        self.x.XInternAtom.restype = C.c_ulong
        self.x.XInternAtom.argtypes = [C.c_void_p, C.c_char_p, C.c_int]
        self.x.XGetWindowProperty.argtypes = [C.c_void_p, C.c_ulong, C.c_ulong, C.c_long, C.c_long, C.c_int,
                                              C.c_ulong, C.POINTER(C.c_ulong), C.POINTER(C.c_int),
                                              C.POINTER(C.c_ulong), C.POINTER(C.c_ulong),
                                              C.POINTER(C.POINTER(C.c_ubyte))]
        self.x.XTranslateCoordinates.argtypes = [C.c_void_p, C.c_ulong, C.c_ulong, C.c_int, C.c_int,
                                                 C.POINTER(C.c_int), C.POINTER(C.c_int), C.POINTER(C.c_ulong)]
        self.x.XGetGeometry.argtypes = [C.c_void_p, C.c_ulong, C.POINTER(C.c_ulong), C.POINTER(C.c_int),
                                        C.POINTER(C.c_int), C.POINTER(C.c_uint), C.POINTER(C.c_uint),
                                        C.POINTER(C.c_uint), C.POINTER(C.c_uint)]
        self.x.XFree.argtypes = [C.c_void_p]
        self._err = C.CFUNCTYPE(C.c_int, C.c_void_p, C.c_void_p)(lambda d, e: 0)
        self.x.XSetErrorHandler.argtypes = [C.c_void_p]
        self.x.XSetErrorHandler(C.cast(self._err, C.c_void_p))
        self.dpy = self.x.XOpenDisplay(None)
        if not self.dpy:
            raise SystemExit("sin DISPLAY")
        self.root = self.x.XDefaultRootWindow(self.dpy)
        self.a = {n: self.x.XInternAtom(self.dpy, n.encode(), 0)
                  for n in ("_NET_CLIENT_LIST", "_NET_WM_PID", "_NET_ACTIVE_WINDOW")}

    def _prop(self, w, nombre):
        tipo, fmt, n, resto = C.c_ulong(), C.c_int(), C.c_ulong(), C.c_ulong()
        datos = C.POINTER(C.c_ubyte)()
        if self.x.XGetWindowProperty(self.dpy, w, self.a[nombre], 0, 4096, 0, 0, C.byref(tipo), C.byref(fmt),
                                     C.byref(n), C.byref(resto), C.byref(datos)) != 0 or not datos:
            return []
        vals = [C.cast(datos, C.POINTER(C.c_ulong))[i] for i in range(n.value)] if fmt.value == 32 else []
        self.x.XFree(datos)
        return vals

    def ventanas(self):
        return self._prop(self.root, "_NET_CLIENT_LIST")

    def activa(self):
        v = self._prop(self.root, "_NET_ACTIVE_WINDOW")
        return v[0] if v else 0

    def pid(self, w):
        v = self._prop(w, "_NET_WM_PID")
        return v[0] if v else 0

    def centro_x(self, w):
        raiz, x, y, b, d = C.c_ulong(), C.c_int(), C.c_int(), C.c_uint(), C.c_uint()
        ancho, alto = C.c_uint(), C.c_uint()
        if not self.x.XGetGeometry(self.dpy, w, C.byref(raiz), C.byref(x), C.byref(y), C.byref(ancho),
                                   C.byref(alto), C.byref(b), C.byref(d)):
            return None
        rx, ry, hijo = C.c_int(), C.c_int(), C.c_ulong()
        self.x.XTranslateCoordinates(self.dpy, w, self.root, 0, 0, C.byref(rx), C.byref(ry), C.byref(hijo))
        return rx.value + ancho.value // 2


def padre(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            return int(f.read().rsplit(")", 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        return 0


class Audio:
    def __init__(self):
        self.x = X()
        self.recientes = []  # ventanas por orden de último foco (la más reciente al final)
        self.ultimo_intento_tunel = 0.0
        self.ultimo_sinks = 0.0
        self.sinks = {}
        self.local = None

    def asegurar_tunel(self, sinks):
        if TUNEL in sinks or time.time() - self.ultimo_intento_tunel < 15:
            return
        self.ultimo_intento_tunel = time.time()
        r = pactl("load-module", "module-tunnel-sink", f"server=tcp:{config.M2_IP}:4713",
                  f"sink_name={TUNEL}", "sink_properties=device.description=Bocinas_de_M2")
        log("túnel a M2", "creado" if r else "no disponible (¿M2 apagada?)")

    def _refrescar_sinks(self):
        crudo = pactl("-f", "json", "list", "sinks")
        if crudo is None:
            return False
        self.sinks = {s["name"]: s["index"] for s in json.loads(crudo)}
        self.asegurar_tunel(self.sinks)
        local = (pactl("get-default-sink") or "").strip()
        if local == TUNEL or local not in self.sinks:
            local = next((n for n in self.sinks if n.startswith("alsa_output")), None)
        self.local = local
        self.ultimo_sinks = time.monotonic()
        return True

    def tick(self):
        ahora = time.monotonic()
        crudo_in = pactl("-f", "json", "list", "sink-inputs")
        if crudo_in is None:
            return False
        inputs = json.loads(crudo_in)
        if not inputs:
            if ahora - self.ultimo_sinks >= 15.0:
                self._refrescar_sinks()
            return False

        if ahora - self.ultimo_sinks >= 5.0 or not self.sinks:
            if not self._refrescar_sinks():
                return True
        sinks = self.sinks
        local = self.local

        act = self.x.activa()
        if act:
            if act in self.recientes:
                self.recientes.remove(act)
            self.recientes.append(act)
            del self.recientes[:-200]

        por_pid = {}
        for w in self.x.ventanas():
            p = self.x.pid(w)
            if p:
                por_pid.setdefault(p, []).append(w)

        for si in inputs:
            props = si.get("properties", {})
            try:
                p = int(props.get("application.process.id", 0))
            except ValueError:
                continue
            # Las ventanas son del proceso o de un ancestro (Brave: el audio sale de un hijo).
            ventanas, q = [], p
            for _ in range(8):
                if not q or q == 1:
                    break
                if q in por_pid:
                    ventanas = por_pid[q]
                    break
                q = padre(q)
            if not ventanas:
                continue
            orden = sorted(ventanas, key=lambda w: self.recientes.index(w) if w in self.recientes else -1)
            cx = self.x.centro_x(orden[-1])
            if cx is None:
                continue
            lado = "m2" if cx >= config.LOCAL_W and TUNEL in sinks else "m1"
            destino = TUNEL if lado == "m2" else local
            if destino and sinks.get(destino) != si["sink"]:
                if pactl("move-sink-input", str(si["index"]), destino) is not None:
                    nombre = props.get("application.name", "?")
                    log(f"«{nombre}» suena en {'M2' if lado == 'm2' else 'M1'}")
        return True


def main():
    os.environ.setdefault("DISPLAY", ":0")
    a = Audio()
    log("audio que sigue a la ventana; túnel", TUNEL, "->", config.M2_IP)
    while True:
        activo = False
        try:
            activo = a.tick()
        except (subprocess.TimeoutExpired, json.JSONDecodeError) as e:
            log("aviso:", type(e).__name__)
        time.sleep(ESPERA_ACTIVA if activo else ESPERA_OCIOSA)


if __name__ == "__main__":
    main()
