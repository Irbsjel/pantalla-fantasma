"""Carga pycairo y gi._gi_cairo de una copia local si el sistema no los trae (sin sudo).

La copia es el contenido de dist-packages de los paquetes python3-cairo y python3-gi-cairo
(extraídos con `dpkg -x`) en ~/.local/lib/pantalla-fantasma/pylib (puede ser un enlace).
"""
import os
import sys

_R = os.path.expanduser("~/.local/lib/pantalla-fantasma/pylib")
try:
    import cairo  # noqa: F401
except ImportError:
    sys.path.insert(0, _R)
import gi  # noqa: E402

try:
    gi.require_foreign("cairo")
except ImportError:
    gi.__path__.append(os.path.join(_R, "gi"))
    gi.require_foreign("cairo")
