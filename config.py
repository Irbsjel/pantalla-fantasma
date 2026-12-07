"""Configuración de esta instalación: ~/.config/pantalla-fantasma/red.env (KEY=valor).

La escribe uno a mano a partir de red.env.ejemplo; instalar.sh la exige. Aquí no hay datos
de ninguna máquina: IPs, usuarios, salidas de video y claves viven solo en ese archivo.
"""
import os
import socket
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


def vivo_tcp(s, segundos=4):
    """Detecta un par muerto en ~segundos. Sin esto, si la otra máquina se cae sin cerrar
    (Wi-Fi, VPN, apagado) el socket parece vivo hasta 15 min: imagen congelada en M2 o el
    teclado de M1 retenido para M2."""
    s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 2)
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 1)
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, max(1, segundos - 2))
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT, segundos * 1000)
    return s


def escribir_atomico(ruta, texto):
    """Quien lee nunca ve el archivo vacío (write_text trunca y luego escribe)."""
    tmp = ruta.with_name(ruta.name + ".tmp")
    tmp.write_text(texto)
    os.replace(tmp, ruta)
