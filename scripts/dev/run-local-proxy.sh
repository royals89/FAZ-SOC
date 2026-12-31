#!/usr/bin/env bash
# Run the SHIPPED nginx configurations (frontend/nginx.conf, reverse-proxy/nginx.conf) on this machine
# in front of the local development stack. DEVELOPMENT ONLY: throwaway self-signed certificate.
#
#   scripts/dev/run-local-proxy.sh start     # https://127.0.0.1:8443  (static files from frontend/dist)
#   scripts/dev/run-local-proxy.sh stop
#
# Differences from the container images, made by sed below and nowhere else:
#   - upstream names backend:8000 / frontend:8080 become 127.0.0.1:${SOC_DEV_API_PORT:-8400} / 127.0.0.1:8080
#   - Docker's resolver line is dropped
#   - "http2 on;" is dropped when the local nginx is older than 1.25.1
# Needs: nginx, openssl, a built frontend (cd frontend && npm run build).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
RUN="${SOC_DEV_PROXY_DIR:-${TMPDIR:-/tmp}/soc-dev-proxy}"
API_PORT="${SOC_DEV_API_PORT:-8400}"

stop() { [ -f "$RUN/nginx.pid" ] && kill "$(cat "$RUN/nginx.pid")" 2>/dev/null || true; }
if [ "${1:-start}" = "stop" ]; then stop; exit 0; fi
[ -f "$ROOT/frontend/dist/index.html" ] || { echo "Build the interface first: cd frontend && npm run build" >&2; exit 1; }
stop
mkdir -p "$RUN/conf.d" "$RUN/tmp"
[ -f "$RUN/tls.key" ] || openssl req -x509 -newkey rsa:2048 -nodes -days 7 -subj "/CN=127.0.0.1" \
  -addext "subjectAltName=IP:127.0.0.1" -keyout "$RUN/tls.key" -out "$RUN/tls.crt" 2>/dev/null

H2='s|^\s*http2 on;||'
if printf '%s\n1.25.1\n' "$(nginx -v 2>&1 | sed 's|.*nginx/\([0-9.]*\).*|\1|')" | sort -V -C; then :; else H2=''; fi
sed -e "s|http://backend:8000|http://127.0.0.1:$API_PORT|" -e "s|http://frontend:8080|http://127.0.0.1:8080|" \
    -e '/^resolver /d' -e "$H2" -e "s|/etc/soc/tls/|$RUN/|" -e "s|/etc/nginx/conf.d/api_proxy.inc|$RUN/api_proxy.inc|" \
    "$ROOT/reverse-proxy/nginx.conf" > "$RUN/conf.d/proxy.conf"
cp "$ROOT/reverse-proxy/api_proxy.inc" "$RUN/api_proxy.inc"
sed -e "s|/usr/share/nginx/html|$ROOT/frontend/dist|" -e 's|listen 8080;|listen 127.0.0.1:8080;|' "$ROOT/frontend/nginx.conf" > "$RUN/conf.d/web.conf"
sed -i 's|listen 8443 ssl;|listen 127.0.0.1:8443 ssl;|' "$RUN/conf.d/proxy.conf"
cat > "$RUN/nginx.conf" <<CONF
pid $RUN/nginx.pid;
error_log $RUN/error.log warn;
events { worker_connections 256; }
http {
  include /etc/nginx/mime.types;
  access_log $RUN/access.log;
  client_body_temp_path $RUN/tmp/body; proxy_temp_path $RUN/tmp/proxy; fastcgi_temp_path $RUN/tmp/f;
  uwsgi_temp_path $RUN/tmp/u; scgi_temp_path $RUN/tmp/s;
  include $RUN/conf.d/*.conf;
}
CONF
nginx -t -c "$RUN/nginx.conf"
nginx -c "$RUN/nginx.conf"
echo "Local proxy: https://127.0.0.1:8443 (self-signed, development only). Stop: $0 stop"
