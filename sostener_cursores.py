#!/usr/bin/env python3
"""Remedio de una sesión de X: vuelve a dar imagen válida a los cursores comunes del tema.

Lección (2026-12-02): XFixesChangeCursorByName hace que las ventanas apunten al cursor de
ORIGEN; si su dueño lo libera (XFreeCursor) o termina, esos cursores quedan colgando: no
se dibujan y x11vnc se cae (señal 11) al leerlos. Este proceso los reemplaza por los del
tema y los SOSTIENE hasta que termine la sesión. No se instala: se lanza a mano con
  systemd-run --user --unit=fantasma-cursores-sostener python3 sostener_cursores.py
y al cerrar sesión desaparece (la sesión nueva no lo necesita).
"""
import signal
import sys

import cursor_grande as c

s = c.Sistema()
vivos = []
for n in c.NOMBRES_COMUNES:
    cur = c.XC.XcursorLibraryLoadCursor(s.dpy, n)
    if cur:
        c.XF.XFixesChangeCursorByName(s.dpy, cur, n)
        vivos.append(cur)  # jamás XFreeCursor: las ventanas apuntan a estos
c.X.XFlush(s.dpy)
print("cursores sostenidos:", len(vivos), flush=True)
signal.pause()
sys.exit(0)
