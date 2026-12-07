#!/bin/sh
# Instala (o reinstala) en esta máquina. Uso:  ./instalar.sh m1|m2
#   m1 = la máquina que corre las ventanas y tiene el monitor fantasma.
#   m2 = la máquina que las muestra encima de su propio escritorio.
# Requiere ~/.config/pantalla-fantasma/red.env (ver red.env.ejemplo). Idempotente.
set -e
R=$(cd "$(dirname "$0")" && pwd)
U="$HOME/.config/systemd/user"
C="$HOME/.config/pantalla-fantasma"
mkdir -p "$C" "$HOME/.local/bin" "$U"
if [ ! -r "$C/red.env" ]; then
  echo "Falta $C/red.env: copia $R/red.env.ejemplo ahí, llénalo y vuelve a correr." >&2
  exit 1
fi
. "$C/red.env"

# Copia una unidad con la ruta real del repo.
unidad() { sed "s|@REPO@|$R|g" "$R/systemd/$1" > "$U/$1"; }

case "$1" in
  m1)
    echo "FANTASMA_ARGS=--nombre M1 --lado right --ssh $M2_SSH" > "$C/m1.env"
    # El cursor del fantasma lo dibuja M2: en M1 solo crece sobre su propia pantalla.
    echo "CURSOR_ARGS=--hasta-x $LOCAL_W" > "$C/cursor.env"
    # x11vnc: con ruta rápida escucha en todas las interfaces y el firewall de M1 decide quién
    # entra (x11vnc -allow lo congela, ver la unidad).
    if [ -n "${M1_IP_LAN:-}" ] && [ -n "${M2_IP_LAN:-}" ]; then
      echo "VNC_ESCUCHA=0.0.0.0" > "$C/vnc.env"
      echo "Ruta rápida: el firewall de M1 debe dejar 5904 solo a M2, p. ej.:"
      echo "  sudo ufw allow from $M2_IP_LAN to any port 5904 proto tcp"
    else
      echo "VNC_ESCUCHA=$M1_IP" > "$C/vnc.env"
    fi
    SERVICIOS="fantasma-borde@m1 fantasma-cursor fantasma-entrada-m1 fantasma-monitor
               fantasma-vnc fantasma-director fantasma-portapapeles@m1 fantasma-xfwm4 fantasma-audio-m1"
    UNIDADES="fantasma-borde@ fantasma-cursor fantasma-entrada-m1 fantasma-monitor fantasma-vnc
              fantasma-director fantasma-portapapeles@ fantasma-xfwm4 fantasma-vigia-vnc fantasma-audio-m1"
    unidad fantasma-vigia-vnc.timer
    # GDK y Chromium ignoran el monitor fantasma por estar «disconnected»: shim en LD_PRELOAD.
    # Se compila a un archivo nuevo y se renombra: xfwm4 y las apps lo tienen cargado.
    mkdir -p "$HOME/.local/lib/pantalla-fantasma"
    SO="$HOME/.local/lib/pantalla-fantasma/monitores_activos.so"
    gcc -shared -fPIC -O2 -Wall -o "$SO.nuevo" "$R/shim/monitores_activos.c" -ldl -lpthread
    mv -f "$SO.nuevo" "$SO"
    # Para toda la sesión (menús y diálogos de las apps en el fantasma). Entra al volver a
    # iniciar sesión. if/fi y no &&: Xsession lee este archivo con `set -e`.
    if ! grep -q 'pantalla-fantasma: shim' "$HOME/.xsessionrc" 2>/dev/null; then
      cat >> "$HOME/.xsessionrc" <<'XS'
# pantalla-fantasma: shim de monitores
FANTASMA_SHIM="$HOME/.local/lib/pantalla-fantasma/monitores_activos.so"
if [ -r "$FANTASMA_SHIM" ]; then export LD_PRELOAD="$FANTASMA_SHIM${LD_PRELOAD:+:$LD_PRELOAD}"; fi
XS
    fi
    ;;
  m2)
    mkdir -p "$HOME/.local/lib/pantalla-fantasma"
    SO="$HOME/.local/lib/pantalla-fantasma/visor_recortado.so"
    gcc -shared -fPIC -O2 -Wall -o "$SO.nuevo" "$R/shim/visor_recortado.c" -ldl -lXext -lX11
    mv -f "$SO.nuevo" "$SO"
    echo 'FANTASMA_ARGS=--nombre M2 --lado left' > "$C/m2.env"
    : > "$C/cursor.env"
    SERVICIOS="fantasma-borde@m2 fantasma-cursor fantasma-entrada-m2 fantasma-vista fantasma-portapapeles@m2
               fantasma-audio-m2"
    UNIDADES="fantasma-borde@ fantasma-cursor fantasma-entrada-m2 fantasma-vista fantasma-portapapeles@
              fantasma-compositor fantasma-audio-m2"
    ;;
  *) echo "uso: $0 m1|m2"; exit 2 ;;
esac

for u in $UNIDADES; do unidad "$u.service"; done
systemctl --user daemon-reload
# Barrier hace lo mismo con mouse y teclado: no deben correr juntos.
for v in barrier-m1 barrier-m2 barrier; do systemctl --user disable --now "$v.service" 2>/dev/null || true; done
ln -sf "$R/compositor-seguro" "$HOME/.local/bin/compositor-seguro"
for s in $SERVICIOS; do systemctl --user enable "$s.service" 2>/dev/null; systemctl --user restart "$s.service"; done
if [ "$1" = m1 ]; then
  # M1 sin compositor: con picom x11vnc caía a 1.6 cuadros/s y el de xfwm4 no repinta el fantasma.
  xfconf-query -c xfwm4 -p /general/use_compositing -s false 2>/dev/null || true
  # Sin mosaico al arrastrar: al cruzar el borde la ventana quedaba en mosaico en la pantalla de M1.
  xfconf-query -c xfwm4 -p /general/tile_on_move -s false 2>/dev/null || true
  systemctl --user enable --now fantasma-vigia-vnc.timer
else
  systemctl --user enable fantasma-compositor.service
  systemctl --user start --no-block fantasma-compositor.service
  echo "Opcional (sudo): guardia del compositor antes del inicio de sesión:"
  echo "  sed 's/@USUARIO@/$USER/' $R/systemd/fantasma-compositor-guardia.service | sudo tee /etc/systemd/system/fantasma-compositor-guardia.service"
  echo "  sudo systemctl enable fantasma-compositor-guardia.service"
fi
sleep 2
for s in $SERVICIOS; do printf '%s=%s\n' "$s" "$(systemctl --user is-active "$s.service")"; done
