"""Configuración de esta instalación: ~/.config/pantalla-fantasma/red.env (KEY=valor).

La escribe uno a mano a partir de red.env.ejemplo; instalar.sh la exige. Aquí no hay datos
de ninguna máquina: IPs, usuarios, salidas de video y claves viven solo en ese archivo.
"""
import os
import sys
from pathlib import Path

RUTA = Path.home() / ".config/pantalla-fantasma/red.env"


def _leer():
    if not RUTA.exists():
        sys.exit(f"falta {RUTA}: cópialo de red.env.ejemplo y llénalo")
    d = {}
    for linea in RUTA.read_text().splitlines():
        linea = linea.strip()
        if linea and not linea.startswith("#") and "=" in linea:
            k, v = linea.split("=", 1)
            d[k.strip()] = v.strip().strip('"').strip("'")
    return d


_C = _leer()


def _ruta(clave, defecto):
    return Path(_C.get(clave, defecto)).expanduser()


M1_IP = _C["M1_IP"]
M2_IP = _C["M2_IP"]
SALIDA_FANTASMA = _C.get("SALIDA_FANTASMA", "VGA-1")
# Opcional: IP de M1 en la LAN para el video (ruta rápida sin cifrar, ver red.env.ejemplo).
M1_IP_LAN = _C.get("M1_IP_LAN", "")
LOCAL_W = int(_C.get("LOCAL_W", "1920"))  # ancho de la pantalla de M1; el fantasma empieza ahí
CLAVE = _ruta("CLAVE", "~/.config/pantalla-fantasma/clave").read_text().strip()
VNC_PASSWD_VISOR = str(_ruta("VNC_PASSWD_VISOR", "~/.config/pantalla-fantasma/visor.passwd"))

PUERTO_VNC = 5904        # M1: x11vnc del fantasma
PUERTO_DIRECTOR = 5905   # M2: vista + órdenes del director
PUERTO_ENTRADA = 5906    # M1: mouse/teclado de M2
PUERTO_PORTAPAPELES = 5908  # M2: portapapeles

# Estado que cambia cada segundo: en memoria (/run/user), nunca en disco. En un disco lento o
# dañado escribir ahí tardaba más de 3 s y M2 creía que la vista se había caído.
VIVO = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / "pantalla-fantasma"
VISTA_OK = VIVO / "vista-ok"
