#!/usr/bin/env python3
"""M2: muestra encima de su escritorio real las ventanas que M1 tiene en su monitor
fantasma (VGA-1, mismo tamaño que la pantalla de M2) y ejecuta lo que el director de M1
le manda (cursor único, sin Barrier).

* El visor VNC del fantasma va a pantalla completa, siempre encima, recortado (XShape,
  imagen y entrada) a los rectángulos de las ventanas de M1: fuera de ellas se ve y se usa
  el escritorio real de M2.
* {"p": [x, y]} mueve el puntero de M2 (XTest) a donde está el cursor único; {"p": null}
  lo oculta (el cursor está en el laptop de M1). {"b"}/{"k"} se inyectan con XTest: el
  director solo los manda cuando el cursor está sobre algo de M2.
* Mientras M1 está conectado escribe /run/user/UID/pantalla-fantasma/vista-ok cada segundo:
  entrada_unica.py (M2) solo desacopla el mouse/teclado de M2 si esto está vivo.
"""
import ctypes as C
import json
import os
import socket
import subprocess
import threading
import time
from pathlib import Path

import config  # noqa: E402

CLAVE = config.CLAVE
ESCUCHA = (config.M2_IP, config.PUERTO_DIRECTOR)
SALUD = config.VISTA_OK
VISOR = ["xtigervncviewer", "-passwd", config.VNC_PASSWD_VISOR,
         "-FullScreen=1", "-ViewOnly=1", "-Shared=1", "-RemoteResize=0", "-AutoSelect=1",
         "-FullScreenSelectedMonitors=1", "-MenuKey=", "-AlertOnFatalError=0", "-ReconnectOnError=0",
         "-DotWhenNoCursor=0", "-FullscreenSystemKeys=0"]
VISOR_SHIM = Path.home() / ".local/lib/pantalla-fantasma/visor_recortado.so"
VISOR += os.environ.get("FANTASMA_VISOR_EXTRA", "").split()  # afinar sin tocar el código
# El video va primero por la LAN directa (sin el cifrado de la VPN: el doble de ancho de banda
# y mucha menos CPU) y, si no responde, por la VPN.
HOSTS_VNC = [h for h in (config.M1_IP_LAN, config.M1_IP) if h]
RETRASO = 0.18  # la imagen VNC llega un poco después que la geometría


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


class XRect(C.Structure):
    _fields_ = [("x", C.c_short), ("y", C.c_short), ("width", C.c_ushort), ("height", C.c_ushort)]


class XClientMessage(C.Structure):
    _fields_ = [("type", C.c_int), ("serial", C.c_ulong), ("send_event", C.c_int), ("display", C.c_void_p),
                ("window", C.c_ulong), ("message_type", C.c_ulong), ("format", C.c_int), ("l", C.c_long * 5)]


class X11:
    """Una sola conexión X protegida por candado (Xlib no es seguro entre hilos)."""

    SHAPE_BOUNDING, SHAPE_INPUT, SHAPE_SET = 0, 2, 0

    def __init__(self):
        self.x = C.CDLL("libX11.so.6")
        self.xe = C.CDLL("libXext.so.6")
        self.xf = C.CDLL("libXfixes.so.3")
        self.xt = C.CDLL("libXtst.so.6")
        self.x.XInitThreads()
        self.x.XOpenDisplay.restype = C.c_void_p
        self.x.XOpenDisplay.argtypes = [C.c_char_p]
        self.x.XDefaultRootWindow.restype = C.c_ulong
        self.x.XDefaultRootWindow.argtypes = [C.c_void_p]
        self.x.XFlush.argtypes = [C.c_void_p]
        self.x.XSync.argtypes = [C.c_void_p, C.c_int]
        self.x.XInternAtom.restype = C.c_ulong
        self.x.XInternAtom.argtypes = [C.c_void_p, C.c_char_p, C.c_int]
        self.x.XSendEvent.argtypes = [C.c_void_p, C.c_ulong, C.c_int, C.c_long, C.c_void_p]
        self.x.XSetErrorHandler.argtypes = [C.c_void_p]
        self.xe.XShapeCombineRectangles.argtypes = [C.c_void_p, C.c_ulong, C.c_int, C.c_int, C.c_int,
                                                    C.POINTER(XRect), C.c_int, C.c_int, C.c_int]
        self.xf.XFixesHideCursor.argtypes = [C.c_void_p, C.c_ulong]
        self.xf.XFixesShowCursor.argtypes = [C.c_void_p, C.c_ulong]
        self.xt.XTestFakeMotionEvent.argtypes = [C.c_void_p, C.c_int, C.c_int, C.c_int, C.c_ulong]
        self.xt.XTestFakeButtonEvent.argtypes = [C.c_void_p, C.c_uint, C.c_int, C.c_ulong]
        self.xt.XTestFakeKeyEvent.argtypes = [C.c_void_p, C.c_uint, C.c_int, C.c_ulong]
        # Una ventana del visor que desaparece entre búsqueda y recorte no debe tumbar el proceso.
        self._manejador = C.CFUNCTYPE(C.c_int, C.c_void_p, C.c_void_p)(lambda d, e: 0)
        self.x.XSetErrorHandler(C.cast(self._manejador, C.c_void_p))
        self.dpy = self.x.XOpenDisplay(None)
        self.root = self.x.XDefaultRootWindow(self.dpy)
        self.lock = threading.Lock()
        self.oculto = False

    def puntero_oculto(self, si):
        with self.lock:
            if si != self.oculto:
                (self.xf.XFixesHideCursor if si else self.xf.XFixesShowCursor)(self.dpy, self.root)
                self.x.XFlush(self.dpy)
                self.oculto = si

    def mover(self, x, y):
        with self.lock:
            self.xt.XTestFakeMotionEvent(self.dpy, -1, int(x), int(y), 0)
            self.x.XFlush(self.dpy)

    def boton(self, b, abajo):
        with self.lock:
            self.xt.XTestFakeButtonEvent(self.dpy, int(b), int(abajo), 0)
            self.x.XFlush(self.dpy)

    def tecla(self, k, abajo):
        with self.lock:
            self.xt.XTestFakeKeyEvent(self.dpy, int(k), int(abajo), 0)
            self.x.XFlush(self.dpy)

    def recortar(self, ventanas, rects):
        arr = (XRect * max(1, len(rects)))(*[XRect(*r) for r in rects])
        with self.lock:
            for w in ventanas:
                for clase in (self.SHAPE_BOUNDING, self.SHAPE_INPUT):
                    self.xe.XShapeCombineRectangles(self.dpy, int(w), clase, 0, 0, arr, len(rects),
                                                    self.SHAPE_SET, 0)
            self.x.XSync(self.dpy, 0)

    def siempre_encima(self, w):
        """_NET_WM_STATE_ADD _NET_WM_STATE_ABOVE: las ventanas de M1 quedan sobre las de M2
        (el xdotool de M2 no tiene windowstate)."""
        with self.lock:
            ev = XClientMessage()
            ev.type = 33  # ClientMessage
            ev.window = int(w)
            ev.message_type = self.x.XInternAtom(self.dpy, b"_NET_WM_STATE", 0)
            ev.format = 32
            ev.l[0] = 1
            ev.l[1] = self.x.XInternAtom(self.dpy, b"_NET_WM_STATE_ABOVE", 0)
            ev.l[3] = 1
            self.x.XSendEvent(self.dpy, self.root, 0, (1 << 19) | (1 << 20), C.byref(ev))
            self.x.XFlush(self.dpy)


class Vista:
    def __init__(self):
        self.x = X11()
        self.proc = None
        self.host_vnc, self.revisar_lan = None, 0.0
        self.rects = []
        self.p = None
        self.abajo = set()
        self.conectado = False
        self.actual = None
        self.cambio = threading.Event()
        self.historial = []
        self.vent_cache = ([], 0.0)

    # ---------- visor ----------
    def ventanas(self):
        """xdotool cuesta un proceso; en un equipo lento no se puede lanzar a 30 Hz."""
        if not self.proc or self.proc.poll() is not None:
            return []
        ws, t = self.vent_cache
        if not ws or time.time() - t > 3:
            r = subprocess.run(["xdotool", "search", "--pid", str(self.proc.pid)], capture_output=True, text=True)
            self.vent_cache = (r.stdout.split(), time.time())
        return self.vent_cache[0]

    def asegurar_visor(self):
        entorno = os.environ.copy()
        if VISOR_SHIM.is_file():
            precarga = entorno.get("LD_PRELOAD")
            entorno["LD_PRELOAD"] = f"{VISOR_SHIM}:{precarga}" if precarga else str(VISOR_SHIM)
        else:
            log("falta el recorte inicial del visor; ejecutar instalar.sh m2")
        while True:
            if self.proc is not None and self.proc.poll() is not None:
                log("el visor terminó con código", self.proc.returncode)
            if self.proc is None or self.proc.poll() is not None:
                host = next((h for h in HOSTS_VNC if puerto_abierto(h, config.PUERTO_VNC)), None)
                if not host:
                    time.sleep(2)
                    continue
                config.VIVO.mkdir(parents=True, exist_ok=True)
                with open(config.VIVO / "visor.log", "ab") as bitacora:  # en memoria: por qué se cierra
                    self.proc = subprocess.Popen(VISOR + [f"{host}::{config.PUERTO_VNC}"],
                                                 stdout=bitacora, stderr=bitacora, env=entorno)
                self.vent_cache = ([], 0.0)
                self.host_vnc, self.revisar_lan = host, time.time() + 60
                log("visor arrancado", self.proc.pid, "por", host)
                time.sleep(1.5)
                self.cambio.set()
            elif self.host_vnc != HOSTS_VNC[0] and time.time() > self.revisar_lan:
                # Va por la VPN: si la LAN ya responde, se pasa a la ruta rápida.
                self.revisar_lan = time.time() + 60
                if puerto_abierto(HOSTS_VNC[0], config.PUERTO_VNC):
                    log("la LAN ya responde: el video pasa a la ruta rápida")
                    self.proc.terminate()
            time.sleep(1)

    # ---------- recorte ----------
    def aplicar_bucle(self):
        """El recorte es la unión de los rectángulos de los últimos RETRASO s: al arrastrar,
        la imagen VNC llega después que la geometría y sin esto la ventana sale mordida."""
        conocidas = set()
        ultimo = None
        while True:
            self.cambio.wait(0.05 if len(self.historial) > 1 else 1.0)
            self.cambio.clear()
            ahora = time.time()
            self.historial = [h for h in self.historial if ahora - h[0] < RETRASO] or self.historial[-1:]
            ws = self.ventanas()
            nuevas = set(ws) - conocidas
            conocidas = set(ws)
            rects = []
            for _t, rs in self.historial:
                for r in rs:
                    if r not in rects:
                        rects.append(r)
            if ws and (rects != ultimo or nuevas):
                self.x.recortar(ws, rects)
                ultimo = rects
            for w in nuevas:
                self.x.siempre_encima(w)
            if nuevas:
                log("recorte aplicado a", len(ws), "ventanas del visor;", len(rects), "rectángulos")

    # ---------- órdenes de M1 ----------
    def servidor(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        while True:
            try:
                srv.bind(ESCUCHA)
                break
            except OSError:
                time.sleep(3)
        srv.listen(2)
        log("escuchando a M1 en", ESCUCHA)
        while True:
            con, origen = srv.accept()
            threading.Thread(target=self.atender, args=(con, origen), daemon=True).start()

    def atender(self, con, origen):
        con.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        config.vivo_tcp(con)
        # El director manda la geometría al menos cada 5 s: 8 s de silencio = M1 perdido.
        con.settimeout(8)
        muerto = False
        f = con.makefile("r")
        if f.readline().strip() != CLAVE:
            log("conexión rechazada de", origen)
            con.close()
            return
        log("M1 conectado desde", origen[0])
        self.actual = con
        self.conectado = True
        try:
            for linea in f:
                try:
                    msg = json.loads(linea)
                except json.JSONDecodeError:
                    continue
                try:
                    self.orden(msg)
                except Exception as e:  # un mensaje raro no debe matar el canal
                    log("orden ignorada:", type(e).__name__, e)
        except TimeoutError:
            muerto = True
        except OSError:
            pass
        finally:
            log("M1 desconectado" + (" (sin respuesta: se reinicia el visor)" if muerto else ""))
            try:
                con.close()
            except OSError:
                pass
            if self.actual is not con:
                return  # ya hay una conexión más nueva: su estado no se toca
            self.conectado = False
            for tipo, cod in list(self.abajo):  # nada se queda apretado en M2
                (self.x.boton if tipo == "b" else self.x.tecla)(cod, 0)
            self.abajo.clear()
            self.rects, self.p = [], None
            self.historial = [(time.time(), [])]
            self.cambio.set()
            self.x.puntero_oculto(False)  # sin M1, M2 vuelve a tener su propio cursor
            if muerto and self.proc is not None and self.proc.poll() is None:
                # La sesión VNC probablemente murió igual sin avisar: imagen congelada.
                self.proc.terminate()

    def orden(self, msg):
        if "r" in msg:
            self.rects = msg["r"]
            self.historial.append((time.time(), self.rects))
            self.cambio.set()
        elif "p" in msg:
            self.p = msg["p"]
            if self.p is None:
                self.x.puntero_oculto(True)
            else:
                self.x.mover(*self.p)
                self.x.puntero_oculto(False)
        elif "b" in msg:
            b, abajo = msg["b"]
            self.x.boton(b, abajo)
            (self.abajo.add if abajo else self.abajo.discard)(("b", b))
        elif "k" in msg:
            k, abajo = msg["k"]
            self.x.tecla(k, abajo)
            (self.abajo.add if abajo else self.abajo.discard)(("k", k))

    def latido(self):
        SALUD.parent.mkdir(parents=True, exist_ok=True)
        while True:
            if self.conectado:
                config.escribir_atomico(SALUD, str(time.time()))
            time.sleep(1)


def puerto_abierto(host, puerto):
    """Sin esto el visor muestra «failed to connect» mientras M1 arranca."""
    try:
        with socket.create_connection((host, puerto), timeout=2):
            return True
    except OSError:
        return False


def main():
    v = Vista()
    for f in (v.asegurar_visor, v.aplicar_bucle, v.latido):
        threading.Thread(target=f, daemon=True).start()
    v.servidor()


if __name__ == "__main__":
    os.environ.setdefault("DISPLAY", ":0")
    main()
