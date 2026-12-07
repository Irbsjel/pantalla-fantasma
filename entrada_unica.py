#!/usr/bin/env python3
"""Un solo mouse/teclado lógico para M1 y M2: cualquiera de los dos físicos maneja el
cursor único (Barrier lo lleva a la pantalla que toque), pero solo uno a la vez.

  entrada_unica.py m2   M2: desacopla (xinput float) su mouse y teclado del cursor de M2,
                        lee sus eventos crudos XI2 y los manda a M1. Si M1 no responde,
                        los vuelve a acoplar: M2 nunca se queda sin mouse.
  entrada_unica.py m1   M1: recibe lo de M2 y lo inyecta con XTest (Barrier lo enruta).
                        Dueño = quien se movió último; el otro se ignora hasta que el
                        dueño lleva SUELTA s sin actividad. Mientras manda M2, el mouse y
                        el teclado de M1 quedan desacoplados (y se reacoplan al soltar).

Sin root: no hay acceso a /dev/input ni uinput en ninguna máquina. Protocolo: TCP en
TCP dentro de una VPN, primera línea la clave compartida (CLAVE en red.env), luego líneas
JSON {"m":[dx,dy]} | {"b":[boton,1|0]} | {"k":[keycode,1|0]}.
"""
import ctypes as C
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time

import config  # noqa: E402

M1_ESCUCHA = (config.M1_IP, config.PUERTO_ENTRADA)
CLAVE = config.CLAVE
SUELTA = 0.8
VISTA_OK = config.VISTA_OK


def vista_viva():
    """Sin la vista de M2 conectada a M1, mandar el mouse de M2 a M1 dejaría a M2 sin control."""
    for _ in range(3):  # la vista escribe atómico, pero una versión vieja podía dejarlo vacío
        try:
            return time.time() - float(VISTA_OK.read_text()) < 5
        except ValueError:
            time.sleep(0.05)
        except OSError:
            return False
    return False
NO_ENTRADA = re.compile(r"XTEST|Power Button|Sleep Button|Video Bus|WMI hotkeys", re.I)

XI_RawKeyPress, XI_RawKeyRelease, XI_RawButtonPress, XI_RawButtonRelease, XI_RawMotion = 13, 14, 15, 16, 17
GenericEvent = 35


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# ---------------------------------------------------------------- xinput
_TIPOS = {}  # (id, nombre) -> 'pointer'|'keyboard': en M2 todos están flotados y se consultaba cada 3 s


def fisicos():
    """[(id, 'pointer'|'keyboard', acoplado)] de los dispositivos físicos de entrada."""
    out = subprocess.run(["xinput", "list", "--short"], capture_output=True, text=True).stdout
    res = []
    for linea in out.splitlines():
        m = re.search(r"[↳\s]*(.+?)\s+id=(\d+)\s+\[(slave\s+(pointer|keyboard)|floating slave)", linea)
        if not m or NO_ENTRADA.search(m.group(1)):
            continue
        tipo = m.group(4)
        if tipo is None:  # flotante: saber su tipo por XI (una vez por dispositivo)
            clave = (m.group(2), m.group(1))
            tipo = _TIPOS.get(clave)
            if tipo is None:
                info = subprocess.run(["xinput", "list", m.group(2)], capture_output=True, text=True).stdout
                tipo = _TIPOS[clave] = "keyboard" if "Keycode" in info and "Button" not in info else "pointer"
        else:
            _TIPOS[(m.group(2), m.group(1))] = tipo
        res.append((int(m.group(2)), tipo, m.group(4) is not None))
    return res


def flotar(ids):
    for i in ids:
        subprocess.run(["xinput", "float", str(i)], capture_output=True)


def acoplar_todo():
    for i, tipo, acoplado in fisicos():
        if not acoplado:
            subprocess.run(["xinput", "reattach", str(i), "2" if tipo == "pointer" else "3"], capture_output=True)


# ---------------------------------------------------------------- XI2 crudo
class XIEventMask(C.Structure):
    _fields_ = [("deviceid", C.c_int), ("mask_len", C.c_int), ("mask", C.POINTER(C.c_ubyte))]


class XGenericEventCookie(C.Structure):
    _fields_ = [("type", C.c_int), ("serial", C.c_ulong), ("send_event", C.c_int), ("display", C.c_void_p),
                ("extension", C.c_int), ("evtype", C.c_int), ("cookie", C.c_uint), ("data", C.c_void_p)]


class XIValuatorState(C.Structure):
    _fields_ = [("mask_len", C.c_int), ("mask", C.POINTER(C.c_ubyte)), ("values", C.POINTER(C.c_double))]


class XIRawEvent(C.Structure):
    _fields_ = [("type", C.c_int), ("serial", C.c_ulong), ("send_event", C.c_int), ("display", C.c_void_p),
                ("extension", C.c_int), ("evtype", C.c_int), ("time", C.c_ulong), ("deviceid", C.c_int),
                ("sourceid", C.c_int), ("detail", C.c_int), ("flags", C.c_int),
                ("valuators", XIValuatorState), ("raw_values", C.POINTER(C.c_double))]


class XEvent(C.Union):
    _fields_ = [("type", C.c_int), ("xcookie", XGenericEventCookie), ("pad", C.c_long * 24)]


class Crudo:
    """Lee eventos crudos XI2 de todos los dispositivos (también los flotantes)."""

    def __init__(self):
        self.x = C.CDLL("libX11.so.6")
        self.xi = C.CDLL("libXi.so.6")
        self.x.XOpenDisplay.restype = C.c_void_p
        self.x.XOpenDisplay.argtypes = [C.c_char_p]
        self.x.XDefaultRootWindow.restype = C.c_ulong
        self.x.XDefaultRootWindow.argtypes = [C.c_void_p]
        self.x.XQueryExtension.argtypes = [C.c_void_p, C.c_char_p, C.POINTER(C.c_int), C.POINTER(C.c_int), C.POINTER(C.c_int)]
        self.x.XNextEvent.argtypes = [C.c_void_p, C.POINTER(XEvent)]
        self.x.XGetEventData.argtypes = [C.c_void_p, C.POINTER(XGenericEventCookie)]
        self.x.XFreeEventData.argtypes = [C.c_void_p, C.POINTER(XGenericEventCookie)]
        self.x.XFlush.argtypes = [C.c_void_p]
        self.xi.XISelectEvents.argtypes = [C.c_void_p, C.c_ulong, C.POINTER(XIEventMask), C.c_int]
        self.xi.XIQueryVersion.argtypes = [C.c_void_p, C.POINTER(C.c_int), C.POINTER(C.c_int)]
        self.dpy = self.x.XOpenDisplay(None)
        if not self.dpy:
            raise SystemExit("sin DISPLAY")
        op, ev, err = C.c_int(), C.c_int(), C.c_int()
        if not self.x.XQueryExtension(self.dpy, b"XInputExtension", C.byref(op), C.byref(ev), C.byref(err)):
            raise SystemExit("sin XInput")
        self.opcode = op.value
        mayor, menor = C.c_int(2), C.c_int(2)
        self.xi.XIQueryVersion(self.dpy, C.byref(mayor), C.byref(menor))
        bits = (C.c_ubyte * 4)()
        for e in (XI_RawKeyPress, XI_RawKeyRelease, XI_RawButtonPress, XI_RawButtonRelease, XI_RawMotion):
            bits[e >> 3] |= 1 << (e & 7)
        m = XIEventMask(0, 4, bits)  # XIAllDevices: incluye los flotantes (XIAllMasterDevices no)
        self.xi.XISelectEvents(self.dpy, self.x.XDefaultRootWindow(self.dpy), C.byref(m), 1)
        self.x.XFlush(self.dpy)

    def eventos(self):
        """Genera (sourceid, tipo, dato): ('m', (dx, dy)) | ('b', (boton, 1/0)) | ('k', (keycode, 1/0))."""
        ev = XEvent()
        while True:
            self.x.XNextEvent(self.dpy, C.byref(ev))
            if ev.type != GenericEvent or ev.xcookie.extension != self.opcode:
                continue
            if not self.x.XGetEventData(self.dpy, C.byref(ev.xcookie)):
                continue
            try:
                r = C.cast(ev.xcookie.data, C.POINTER(XIRawEvent)).contents
                if r.deviceid != r.sourceid:
                    continue  # copia del maestro; vale solo la del dispositivo físico
                t = ev.xcookie.evtype
                if t == XI_RawMotion:
                    v = r.valuators
                    vals, k = {}, 0
                    for i in range(min(v.mask_len * 8, 4)):
                        if v.mask[i >> 3] & (1 << (i & 7)):
                            vals[i] = v.values[k]
                            k += 1
                    if 0 in vals or 1 in vals:
                        yield r.sourceid, "m", (vals.get(0, 0.0), vals.get(1, 0.0))
                elif t in (XI_RawButtonPress, XI_RawButtonRelease):
                    yield r.sourceid, "b", (r.detail, 1 if t == XI_RawButtonPress else 0)
                elif t in (XI_RawKeyPress, XI_RawKeyRelease):
                    yield r.sourceid, "k", (r.detail, 1 if t == XI_RawKeyPress else 0)
            finally:
                self.x.XFreeEventData(self.dpy, C.byref(ev.xcookie))


# ---------------------------------------------------------------- M2
def modo_m2():
    acoplar_todo()
    crudo = Crudo()
    estado = {"sock": None, "ids": set(), "eco": 0.0}
    candado = threading.Lock()

    def conectar():
        vuelta = 0
        while True:
            if estado["sock"] is None:
                if not vista_viva():
                    time.sleep(1)
                    continue
                try:
                    s = socket.create_connection(M1_ESCUCHA, timeout=2)
                    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    config.vivo_tcp(s)
                    s.settimeout(2)
                    s.sendall((CLAVE + "\n").encode())
                    if not s.recv(3).startswith(b"ok"):  # el kernel acepta aunque M1 esté congelado
                        s.close()
                        raise OSError("sin confirmación")
                    ids = {i for i, _t, _a in fisicos()}
                    with candado:
                        estado["sock"], estado["ids"], estado["eco"] = s, ids, time.time()
                    threading.Thread(target=oir_eco, args=(s,), daemon=True).start()
                    flotar(ids)
                    log("conectado a M1; desacoplados", sorted(ids))
                except OSError:
                    pass
            else:
                vuelta += 1
                nuevos = {i for i, _t, a in fisicos() if a} if vuelta % 3 == 0 else set()  # mouse enchufado después
                if nuevos:
                    with candado:
                        estado["ids"] |= nuevos
                    flotar(nuevos)
                enviar({"h": 1})  # latido con eco: un TCP colgado no falla al enviar
                if time.time() - estado["eco"] > 5:
                    caida("M1 no contesta el latido")
                elif not vista_viva():
                    caida("la vista de M2 no está conectada a M1")
            time.sleep(1)

    def oir_eco(s):
        while estado["sock"] is s:
            try:
                if not s.recv(64):
                    return
                estado["eco"] = time.time()
            except socket.timeout:
                continue
            except OSError:
                return

    def caida(motivo):
        with candado:
            s, estado["sock"] = estado["sock"], None
        if s is None:
            return
        try:
            s.close()
        except OSError:
            pass
        acoplar_todo()
        log(motivo + ": mouse y teclado de M2 acoplados otra vez")

    def enviar(obj):
        with candado:
            s = estado["sock"]
            if s is None:
                return
            try:
                s.sendall((json.dumps(obj, separators=(",", ":")) + "\n").encode())
                return
            except OSError:
                pass
        caida("M1 no responde")

    threading.Thread(target=conectar, daemon=True).start()
    for src, tipo, dato in crudo.eventos():
        if src in estado["ids"] and estado["sock"] is not None:
            enviar({tipo: list(dato)})


# ---------------------------------------------------------------- M1
class Inyector:
    def __init__(self):
        self.x = C.CDLL("libX11.so.6")
        self.t = C.CDLL("libXtst.so.6")
        self.x.XOpenDisplay.restype = C.c_void_p
        self.x.XOpenDisplay.argtypes = [C.c_char_p]
        self.x.XFlush.argtypes = [C.c_void_p]
        self.t.XTestFakeRelativeMotionEvent.argtypes = [C.c_void_p, C.c_int, C.c_int, C.c_ulong]
        self.t.XTestFakeButtonEvent.argtypes = [C.c_void_p, C.c_uint, C.c_int, C.c_ulong]
        self.t.XTestFakeKeyEvent.argtypes = [C.c_void_p, C.c_uint, C.c_int, C.c_ulong]
        self.dpy = self.x.XOpenDisplay(None)
        self.lock = threading.Lock()
        self.resto = [0.0, 0.0]
        self.apretados = set()  # ('b'|'k', código) que M2 dejó abajo

    def mover(self, dx, dy):
        with self.lock:
            self.resto[0] += dx
            self.resto[1] += dy
            ix, iy = int(self.resto[0]), int(self.resto[1])
            self.resto[0] -= ix
            self.resto[1] -= iy
            if ix or iy:
                self.t.XTestFakeRelativeMotionEvent(self.dpy, ix, iy, 0)
                self.x.XFlush(self.dpy)

    def tecla(self, tipo, codigo, abajo):
        with self.lock:
            (self.t.XTestFakeButtonEvent if tipo == "b" else self.t.XTestFakeKeyEvent)(self.dpy, codigo, abajo, 0)
            self.x.XFlush(self.dpy)
            (self.apretados.add if abajo else self.apretados.discard)((tipo, codigo))

    def soltar_todo(self):
        for tipo, codigo in list(self.apretados):
            self.tecla(tipo, codigo, 0)


class ArbitroM1:
    def __init__(self):
        self.iny = Inyector()
        self.dueno = None  # 'm1' | 'm2'
        self.ultimo = {"m1": 0.0, "m2": 0.0}
        self.locales = {i for i, _t, _a in fisicos()}
        self.locales_abajo = {}  # (tipo, código) -> cuándo se apretó
        self.flotados = False
        self.lock = threading.Lock()

    def tomar(self, quien):
        """True si `quien` puede mandar ahora."""
        ahora = time.time()
        with self.lock:
            otro = "m2" if quien == "m1" else "m1"
            libre = self.dueno != otro or ahora - self.ultimo[otro] > SUELTA
            if quien == "m2" and self.locales_abajo:
                # Una suelta perdida (p. ej. durante un grab) dejaba a M2 sin mando para siempre.
                for k, t in list(self.locales_abajo.items()):
                    if ahora - t > 10:
                        del self.locales_abajo[k]
                if self.locales_abajo:
                    libre = False  # M1 tiene una tecla o botón abajo
            if not libre:
                return False
            if self.dueno != quien:
                self.dueno = quien
                log("manda", quien.upper())
                if quien == "m2":
                    flotar(self.locales)
                    self.flotados = True
            self.ultimo[quien] = ahora
            return True

    def vigilar_locales(self):
        """Actividad de los físicos de M1 (llega aunque estén flotados)."""
        crudo = Crudo()
        for src, tipo, dato in crudo.eventos():
            if src not in self.locales:
                if src not in (4, 5) and tipo != "m":
                    self.locales = {i for i, _t, _a in fisicos()}  # mouse enchufado después
                continue
            if tipo in ("b", "k"):
                if dato[1]:
                    self.locales_abajo[(tipo, dato[0])] = time.time()
                else:
                    self.locales_abajo.pop((tipo, dato[0]), None)
            if not self.flotados:
                self.tomar("m1")

    def reloj(self):
        while True:
            time.sleep(0.1)
            with self.lock:
                vencio = self.dueno == "m2" and time.time() - self.ultimo["m2"] > SUELTA
            if vencio:
                self.iny.soltar_todo()
                with self.lock:
                    self.dueno = None
                    if self.flotados:
                        acoplar_todo()
                        self.flotados = False
                log("M2 soltó: M1 libre")

    def atender(self, con, origen):
        con.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        config.vivo_tcp(con)
        f = con.makefile("r")
        if f.readline().strip() != CLAVE:
            log("rechazado", origen)
            con.close()
            return
        con.sendall(b"ok\n")
        log("M2 conectado desde", origen[0])
        try:
            for linea in f:
                try:
                    msg = json.loads(linea)
                except json.JSONDecodeError:
                    continue
                if "h" in msg:
                    con.sendall(b"h\n")
                    continue
                tipo = next(iter(msg))
                dato = msg[tipo]
                suelta = tipo in ("b", "k") and not dato[1]
                if not self.tomar("m2"):
                    if suelta and (tipo, dato[0]) in self.iny.apretados:
                        self.iny.tecla(tipo, dato[0], 0)
                    continue
                if tipo == "m":
                    self.iny.mover(*dato)
                else:
                    self.iny.tecla(tipo, int(dato[0]), int(dato[1]))
        except OSError:
            pass
        finally:
            log("M2 desconectado")
            self.iny.soltar_todo()

    def servir(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        while True:
            try:
                srv.bind(M1_ESCUCHA)
                break
            except OSError:
                time.sleep(3)
        srv.listen(2)
        log("escuchando a M2 en", M1_ESCUCHA, "; físicos de M1:", sorted(self.locales))
        while True:
            con, origen = srv.accept()
            threading.Thread(target=self.atender, args=(con, origen), daemon=True).start()


def modo_m1():
    acoplar_todo()
    a = ArbitroM1()
    threading.Thread(target=a.vigilar_locales, daemon=True).start()
    threading.Thread(target=a.reloj, daemon=True).start()
    a.servir()


if __name__ == "__main__":
    os.environ.setdefault("DISPLAY", ":0")
    modo = sys.argv[1] if len(sys.argv) > 1 else ""
    if modo == "acoplar":
        acoplar_todo()
    elif modo == "m1":
        modo_m1()
    elif modo == "m2":
        try:
            modo_m2()
        finally:
            acoplar_todo()
    else:
        sys.exit(__doc__)
