#!/usr/bin/env python3
"""Portapapeles compartido M1 <-> M2 (texto), antes lo hacía Barrier.

  portapapeles.py m2   escucha en M2_IP:5908 (red.env)
  portapapeles.py m1   se conecta a M2 (M2 no tiene SSH ni rutas hacia M1)
Cuando cambia el portapapeles (Ctrl+C) en una máquina, el texto pasa a la otra. Lo que
llega se marca para no devolverlo (sin eco). Primera línea = clave compartida.
"""
import json
import socket
import sys
import threading
import time

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

import config  # noqa: E402

M2 = (config.M2_IP, config.PUERTO_PORTAPAPELES)
CLAVE = config.CLAVE
MAXIMO = 1 << 20


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


class Puente:
    def __init__(self, rol):
        self.rol = rol
        self.cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        self.recibido = None
        self.ultimo_enviado = None
        self.sock = None
        self.lock = threading.Lock()
        self.cb.connect("owner-change", self.cambio)
        threading.Thread(target=self.red, daemon=True).start()

    # ---------- local → remoto ----------
    def cambio(self, *_):
        self.cb.request_text(self.texto_listo)

    def texto_listo(self, _cb, texto):
        if not texto or len(texto) > MAXIMO or texto == self.recibido or texto == self.ultimo_enviado:
            return
        if self.mandar({"t": texto}):
            self.ultimo_enviado = texto
            log("enviado", len(texto), "caracteres")

    def mandar(self, obj):
        with self.lock:
            if not self.sock:
                return False
            try:
                self.sock.sendall((json.dumps(obj) + "\n").encode())
                return True
            except OSError:
                return False

    # ---------- remoto → local ----------
    def poner(self, texto):
        self.recibido = texto
        self.cb.set_text(texto, -1)
        self.cb.store()
        log("recibido", len(texto), "caracteres")
        return False

    def sesion(self, s, verificar=False):
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        f = s.makefile("r")
        if verificar and f.readline().strip() != CLAVE:
            s.close()
            return
        with self.lock:
            self.sock = s
        try:
            for linea in f:
                try:
                    t = json.loads(linea).get("t")
                except (json.JSONDecodeError, AttributeError):
                    continue
                if isinstance(t, str) and len(t) <= MAXIMO:
                    GLib.idle_add(self.poner, t)
        except OSError:
            pass
        finally:
            with self.lock:
                if self.sock is s:
                    self.sock = None
            s.close()

    def red(self):
        if self.rol == "m2":
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            while True:
                try:
                    srv.bind(M2)
                    break
                except OSError:
                    time.sleep(3)
            srv.listen(2)
            while True:
                s, origen = srv.accept()
                log("conexión desde", origen[0])
                threading.Thread(target=self.sesion, args=(s, True), daemon=True).start()
        else:
            while True:
                try:
                    s = socket.create_connection(M2, timeout=3)
                    s.settimeout(None)
                    s.sendall((CLAVE + "\n").encode())
                    log("conectado a M2")
                    self.sesion(s)
                    log("conexión con M2 cerrada")
                except OSError:
                    pass
                time.sleep(3)


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("m1", "m2"):
        sys.exit(__doc__)
    Puente(sys.argv[1])
    Gtk.main()


if __name__ == "__main__":
    main()
