#!/usr/bin/env python3
"""Borde fantasma entre M1 y M2.

Mientras se arrastra algo con el botón izquierdo cerca del borde que da a la
otra máquina, aparece una franja ("el fantasma"):
  * Archivos, carpetas, enlaces o texto soltados en la franja se copian a la
    otra máquina y se abren allá.
Las ventanas no pasan por aquí: en M1 cualquier ventana o pestaña se arrastra al
monitor fantasma (VGA-1), que M2 muestra a pantalla completa.

M1 tiene SSH hacia M2; M2 no tiene SSH hacia M1. Por eso todo lo que inicia M2
se escribe como evento en su cola y M1 lo recoge por una conexión SSH abierta.
"""
import argparse
import json
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

import cairo_local  # noqa: E402,F401
import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

HOME = Path.home()
ESTADO = HOME / ".local/state/pantalla-fantasma"
COLA = ESTADO / "eventos.jsonl"
ZONA = 60
ANCHO = 14
GRACIA_SOLTAR = 1.2


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=kw.pop("timeout", 120), **kw)


def avisar(msg):
    subprocess.Popen(["notify-send", "-t", "2500", "-i", "preferences-desktop-remote-desktop", "Fantasma", msg],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class Par:
    """Lo que la máquina local sabe hacer sobre la otra."""

    def __init__(self, args):
        self.args = args
        self.ssh_dest = args.ssh  # solo en M1

    def ssh(self, remoto, **kw):
        return run(["ssh", "-o", "ControlPath=none", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", self.ssh_dest, remoto], **kw)

    # ---------- archivos ----------
    def enviar_archivos(self, rutas):
        destino_rel = f"Desktop/Desde-{self.args.nombre}"
        if self.ssh_dest:
            self.ssh(f"mkdir -p {shlex.quote(destino_rel)}")
            r = run(["scp", "-r", "-q", "-o", "ControlPath=none", "-o", "BatchMode=yes", "--", *map(str, rutas),
                     f"{self.ssh_dest}:{destino_rel}/"], timeout=3600)
            if r.returncode:
                avisar(f"No se pudo copiar: {r.stderr.strip()[:120]}")
                return False
            abrir = " ".join(shlex.quote(f"{destino_rel}/{Path(p).name}") for p in rutas[:3])
            self.ssh(f"for f in {abrir}; do DISPLAY=:0 setsid xdg-open \"$f\" >/dev/null 2>&1 & done")
            return True
        encolar({"tipo": "archivos", "rutas": [str(p) for p in rutas], "de": self.args.nombre})
        return True

    def abrir_url(self, url):
        if self.ssh_dest:
            self.ssh(f"DISPLAY=:0 setsid xdg-open {shlex.quote(url)} >/dev/null 2>&1 &")
        else:
            encolar({"tipo": "url", "url": url})

def encolar(evento):
    ESTADO.mkdir(parents=True, exist_ok=True)
    evento["t"] = time.time()
    with COLA.open("a") as f:
        f.write(json.dumps(evento, ensure_ascii=False) + "\n")
    log("encolado", evento)


def vigilar_cola_remota(args):
    """Solo en M1: recibe lo que M2 manda hacia acá."""
    destino = HOME / "Desktop/Desde-M2"
    while True:
        try:
            p = subprocess.Popen(["ssh", "-o", "ControlPath=none", "-o", "BatchMode=yes", "-o", "ServerAliveInterval=15", args.ssh,
                                  "mkdir -p ~/.local/state/pantalla-fantasma; touch ~/.local/state/pantalla-fantasma/eventos.jsonl; "
                                  "tail -n0 -F ~/.local/state/pantalla-fantasma/eventos.jsonl"],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            for linea in p.stdout:
                try:
                    ev = json.loads(linea)
                except json.JSONDecodeError:
                    continue
                log("evento de M2", ev)
                threading.Thread(target=atender_evento, args=(args, ev, destino), daemon=True).start()
        except Exception as e:  # noqa: BLE001
            log("cola remota cayó:", e)
        time.sleep(5)


def atender_evento(args, ev, destino):
    if ev.get("tipo") == "archivos":
        destino.mkdir(parents=True, exist_ok=True)
        fuentes = [f"{args.ssh}:{shlex.quote(r)}" for r in ev["rutas"]]
        r = run(["scp", "-r", "-q", "-o", "ControlPath=none", "-o", "BatchMode=yes", *fuentes, str(destino) + "/"], timeout=3600)
        if r.returncode:
            avisar(f"No se pudo traer de M2: {r.stderr.strip()[:120]}")
            return
        for ruta in ev["rutas"][:3]:
            subprocess.Popen(["setsid", "xdg-open", str(destino / Path(ruta).name)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        avisar(f"Llegó de M2: {', '.join(Path(r).name for r in ev['rutas'][:3])}")
    elif ev.get("tipo") == "url":
        subprocess.Popen(["setsid", "xdg-open", ev["url"]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
class Fantasma:
    def __init__(self, args):
        self.args = args
        self.par = Par(args)
        self.dpy = Gdk.Display.get_default()
        self.puntero = self.dpy.get_default_seat().get_pointer()
        self.W = self.dpy.get_default_screen().get_root_window().get_width()
        self.H = self.dpy.get_default_screen().get_root_window().get_height()
        self.derecha = args.lado == "right"

        # Ventana administrada (no override-redirect): las fuentes XDND de GTK solo
        # reconocen destinos que el gestor de ventanas marcó con WM_STATE.
        self.win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        self.win.set_decorated(False)
        self.win.set_type_hint(Gdk.WindowTypeHint.DOCK)
        self.win.set_skip_taskbar_hint(True)
        self.win.set_skip_pager_hint(True)
        self.win.set_accept_focus(False)
        self.win.set_focus_on_map(False)
        self.win.stick()
        self.win.set_resizable(False)
        self.win.set_size_request(ANCHO, self.H)
        self.win.set_app_paintable(True)
        vis = self.win.get_screen().get_rgba_visual()
        if vis:
            self.win.set_visual(vis)
        self.win.set_keep_above(True)
        self.win.set_default_size(ANCHO, self.H)
        self.win.move(self.W - ANCHO if self.derecha else 0, 0)
        self.win.connect("draw", self.pintar)
        targets = Gtk.TargetList.new([])
        targets.add_uri_targets(0)
        targets.add_text_targets(1)
        self.win.drag_dest_set(Gtk.DestDefaults.ALL, [], Gdk.DragAction.COPY | Gdk.DragAction.MOVE)
        self.win.drag_dest_set_target_list(targets)
        self.win.connect("drag-data-received", self.recibido)
        self.win.connect("drag-motion", self.sobre)

        self.visible = False
        self.encendido = False
        self.b1_antes = False
        self.ultimo_dnd = 0.0
        self.soltado = 0.0
        self.ocupado = False
        GLib.timeout_add(40, self.tick)
        log(f"fantasma {args.nombre}: borde {args.lado}, pantalla {self.W}x{self.H}")

    # ---------- dibujo ----------
    def pintar(self, _w, cr):
        a = 0.85 if self.encendido else 0.45
        cr.set_source_rgba(0.62, 0.36, 1.0, a)
        cr.paint()
        return False

    def mostrar(self, si):
        if si != self.visible:
            log("franja", "visible" if si else "oculta")
        if si and not self.visible:
            self.win.show_all()
            self.win.move(self.W - ANCHO if self.derecha else 0, 0)
            self.win.get_window().raise_()
        elif not si and self.visible:
            self.win.hide()
            self.encendido = False
        self.visible = si

    def encender(self, si):
        if si != self.encendido:
            self.encendido = si
            self.win.queue_draw()

    # ---------- bucle ----------
    def tick(self):
        root = self.dpy.get_default_screen().get_root_window()
        if (root.get_width(), root.get_height()) != (self.W, self.H):
            # El monitor fantasma cambia el ancho de la pantalla de M1: la franja se recoloca.
            self.W, self.H = root.get_width(), root.get_height()
            self.win.set_size_request(ANCHO, self.H)
            self.win.move(self.W - ANCHO if self.derecha else 0, 0)
            log(f"pantalla ahora {self.W}x{self.H}")
        _w, x, y, mask = root.get_device_position(self.puntero)
        b1 = bool(mask & Gdk.ModifierType.BUTTON1_MASK)
        cerca = x >= self.W - ZONA if self.derecha else x <= ZONA
        ahora = time.time()

        if not b1 and self.b1_antes:
            self.soltado = ahora
        self.b1_antes = b1

        if b1 and cerca and not self.ocupado:
            self.mostrar(True)
            if ahora - self.ultimo_dnd > 0.3:
                self.encender(False)
        elif not b1 and self.visible and ahora - self.soltado > GRACIA_SOLTAR and not self.ocupado:
            self.mostrar(False)
        return True

    # ---------- arrastrar y soltar ----------
    def sobre(self, _w, ctx, _x, _y, t):
        if time.time() - self.ultimo_dnd > 1:
            log("arrastre sobre la franja")
        self.ultimo_dnd = time.time()
        self.encender(True)
        Gdk.drag_status(ctx, Gdk.DragAction.COPY, t)
        return True

    def recibido(self, _w, _ctx, _x, _y, data, _info, _t):
        uris = data.get_uris() or []
        texto = None if uris else (data.get_text() or "").strip()
        rutas = []
        for u in uris:
            p = urlparse(u)
            if p.scheme == "file":
                rutas.append(Path(unquote(p.path)))
            elif p.scheme in ("http", "https"):
                texto = u
        if texto and not rutas:
            if texto.split()[0].startswith(("http://", "https://")) and len(texto.split()) == 1:
                accion = ("url", texto)
            else:
                ESTADO.mkdir(parents=True, exist_ok=True)
                f = ESTADO / f"texto-{time.strftime('%Y%m%d-%H%M%S')}.txt"
                f.write_text(texto + "\n")
                rutas = [f]
                accion = ("archivos", rutas)
        elif rutas:
            accion = ("archivos", rutas)
        else:
            return
        self.ocupado = True
        log("soltado:", accion[0], accion[1] if accion[0] == "url" else [str(r) for r in accion[1]])

        def trabajo():
            ok = self.par.abrir_url(accion[1]) is None if accion[0] == "url" else self.par.enviar_archivos(accion[1])
            GLib.idle_add(self.fin_trabajo, ok)

        threading.Thread(target=trabajo, daemon=True).start()

    def fin_trabajo(self, ok):
        self.ocupado = False
        self.mostrar(False)
        if ok:
            avisar("Listo, ya está del otro lado.")
            if self.args.ssh:
                # Lleva el cursor al otro lado: Barrier cruza con el siguiente movimiento contra el borde.
                paso = "8" if self.derecha else "-8"
                for _ in range(3):
                    run(["xdotool", "mousemove_relative", "--", paso, "0"], timeout=2)
                    time.sleep(0.03)
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--nombre", required=True, help="M1 o M2")
    ap.add_argument("--lado", choices=["right", "left"], required=True, help="borde que da a la otra máquina")
    ap.add_argument("--ssh", default="", help="usuario@host de la otra máquina (solo M1)")
    args = ap.parse_args()
    ESTADO.mkdir(parents=True, exist_ok=True)
    if args.ssh:
        threading.Thread(target=vigilar_cola_remota, args=(args,), daemon=True).start()
    Fantasma(args)
    Gtk.main()


if __name__ == "__main__":
    sys.exit(main())
