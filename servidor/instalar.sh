#!/bin/bash
# Instalador del servidor de datos compartidos MYM (liquidación de bonos y descuentos de la quincena).
# Uso en el servidor 137.184.20.246:  sudo bash instalar.sh
# Si servidor.py no está junto a este archivo, lo descarga del repo público liquidacion-bonos.
set -e
NOMBRE=datos.137-184-20-246.sslip.io
PUERTO=8093
FUENTE=https://mymtelecomunicacionessixseven-art.github.io/liquidacion-bonos/servidor
AQUI="$(cd "$(dirname "$0")" && pwd)"

if [ "$(id -u)" != "0" ]; then echo "Ejecuta con sudo: sudo bash instalar.sh"; exit 1; fi
command -v python3 >/dev/null || { echo "Falta python3: apt-get install -y python3"; exit 1; }

echo "== 1/4 Archivos"
mkdir -p /opt/mym-datos /var/lib/mym-datos
for f in servidor.py mym-datos.service; do
  if [ -f "$AQUI/$f" ]; then cp "$AQUI/$f" /opt/mym-datos/
  else curl -fsSL "$FUENTE/$f" -o "/opt/mym-datos/$f"; fi
done
chown -R www-data:www-data /var/lib/mym-datos

echo "== 2/4 Servicio"
cp /opt/mym-datos/mym-datos.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now mym-datos
systemctl restart mym-datos
sleep 2
curl -fsS "http://127.0.0.1:$PUERTO/api/salud" && echo || { echo "El servicio no responde:"; journalctl -u mym-datos -n 30 --no-pager; exit 1; }

echo "== 3/4 Nombre con https"
if systemctl is-active --quiet caddy; then
  CF=/etc/caddy/Caddyfile
  if grep -q "$NOMBRE" "$CF"; then echo "Caddy ya tiene $NOMBRE"
  else
    cp "$CF" "$CF.antes-mym-datos"
    printf '\n%s {\n    request_body {\n        max_size 30MB\n    }\n    reverse_proxy 127.0.0.1:%s\n}\n' "$NOMBRE" "$PUERTO" >> "$CF"
    caddy validate --config "$CF" --adapter caddyfile || { cp "$CF.antes-mym-datos" "$CF"; echo "Caddyfile inválido: se restauró"; exit 1; }
    systemctl reload caddy
  fi
elif systemctl is-active --quiet nginx; then
  SA=/etc/nginx/sites-available/mym-datos
  if [ ! -f "$SA" ]; then
    cat > "$SA" <<EOF
server {
    listen 80;
    server_name $NOMBRE;
    client_max_body_size 30m;
    location / {
        proxy_pass http://127.0.0.1:$PUERTO;
        proxy_set_header Host \$host;
    }
}
EOF
    ln -sf "$SA" /etc/nginx/sites-enabled/mym-datos
  fi
  nginx -t && systemctl reload nginx
  if command -v certbot >/dev/null; then certbot --nginx -d "$NOMBRE" --non-interactive --agree-tos --register-unsafely-without-email --redirect || certbot --nginx -d "$NOMBRE"
  else echo "Falta certbot: apt-get install -y certbot python3-certbot-nginx y luego certbot --nginx -d $NOMBRE"; fi
else
  echo "No encontré Caddy ni nginx activos. Lo que escucha en 80/443:"; ss -ltnp | grep -E ':80 |:443 ' || true
  echo "El servicio ya corre en 127.0.0.1:$PUERTO; falta publicar $NOMBRE con https."; exit 1
fi

echo "== 4/4 Prueba"
sleep 5
curl -fsS "https://$NOMBRE/api/salud" && echo && echo "LISTO: abre la liquidación con tu clave." || echo "El https aún no responde (el certificado puede tardar un minuto). Prueba: curl https://$NOMBRE/api/salud"
