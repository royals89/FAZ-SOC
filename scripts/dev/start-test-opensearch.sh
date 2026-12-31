#!/usr/bin/env bash
# Start a THROWAWAY local OpenSearch node for the real-node tests in workers/tests/test_opensearch_real.py.
# Development machines only: demo certificates, a random local admin password, no data worth keeping.
#
#   eval "$(scripts/dev/start-test-opensearch.sh plain)"     # security plugin off -> SOC_TEST_OPENSEARCH_URL
#   eval "$(scripts/dev/start-test-opensearch.sh secure)"    # security plugin on  -> SOC_TEST_OPENSEARCH_SECURE_URL
#   scripts/dev/start-test-opensearch.sh stop
#
# Needs: curl, tar, sha512sum, root (to run the node as an unprivileged user), ~3 GB disk, ~2 GB RAM,
# and network access to artifacts.opensearch.org for the first run.
set -euo pipefail

MODE="${1:-plain}"
VERSION="${SOC_TEST_OPENSEARCH_VERSION:-3.9.0}"
DIR="${SOC_TEST_OPENSEARCH_DIR:-/var/lib/soc-os-test}"
PORT="${SOC_TEST_OPENSEARCH_PORT:-19200}"
RUN_AS="${SOC_TEST_OPENSEARCH_USER:-soc-os-test}"
NODE="$DIR/node"
URL="https://artifacts.opensearch.org/releases/bundle/opensearch/$VERSION/opensearch-$VERSION-linux-x64.tar.gz"

stop() {
  [ -f "$NODE/os.pid" ] || return 0
  local pid; pid="$(cat "$NODE/os.pid")"
  kill "$pid" 2>/dev/null || return 0
  for _ in $(seq 1 30); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
}

if [ "$MODE" = "stop" ]; then stop; echo "stopped" >&2; exit 0; fi
case "$MODE" in plain|secure) ;; *) echo "usage: $0 plain|secure|stop" >&2; exit 2 ;; esac

id "$RUN_AS" >/dev/null 2>&1 || useradd -r -M -s /usr/sbin/nologin "$RUN_AS"
mkdir -p "$DIR"
if [ ! -x "$NODE/bin/opensearch" ]; then
  echo "downloading OpenSearch $VERSION ..." >&2
  curl -sS -fL --retry 3 -o "$DIR/os.tgz" "$URL"
  curl -sS -fL -o "$DIR/os.tgz.sha512" "$URL.sha512"
  [ "$(cut -d' ' -f1 "$DIR/os.tgz.sha512")" = "$(sha512sum "$DIR/os.tgz" | cut -d' ' -f1)" ] || { echo "checksum mismatch" >&2; exit 1; }
  mkdir -p "$NODE" && tar -xzf "$DIR/os.tgz" -C "$NODE" --strip-components=1 && rm -f "$DIR/os.tgz"
  cp "$NODE/config/opensearch.yml" "$NODE/config/opensearch.yml.orig"
fi

stop
{
  cat "$NODE/config/opensearch.yml.orig"
  printf '%s\n' "cluster.name: soc-test" "node.name: soc-test-1" "discovery.type: single-node" "network.host: 127.0.0.1" \
    "http.port: $PORT" "transport.port: $((PORT + 100))" "cluster.routing.allocation.disk.threshold_enabled: false"
  [ "$MODE" = "plain" ] && echo "plugins.security.disabled: true"
} > "$NODE/config/opensearch.yml"
chown -R "$RUN_AS" "$DIR"

if [ "$MODE" = "secure" ]; then
  # The admin password is created once: the demo installer stores its hash on the first run and skips later runs.
  [ -s "$DIR/admin.pw" ] || ( umask 077; echo "T$(head -c 18 /dev/urandom | base64 | tr -dc 'A-Za-z0-9')-x9!" > "$DIR/admin.pw" )
  ( cd "$NODE" && OPENSEARCH_INITIAL_ADMIN_PASSWORD="$(cat "$DIR/admin.pw")" runuser -u "$RUN_AS" -- \
      bash plugins/opensearch-security/tools/install_demo_configuration.sh -y -i -s >"$DIR/demo-config.log" 2>&1 )
fi

( cd "$NODE" && OPENSEARCH_JAVA_OPTS="-Xms1g -Xmx1g" setsid runuser -u "$RUN_AS" -- ./bin/opensearch -d -p "$NODE/os.pid" >"$DIR/start.log" 2>&1 )

if [ "$MODE" = "plain" ]; then
  for _ in $(seq 1 90); do curl -s -m 2 "http://127.0.0.1:$PORT" >/dev/null 2>&1 && break; sleep 2; done
  curl -s -m 5 "http://127.0.0.1:$PORT" | grep -q '"number"' || { echo "node did not start; see $NODE/logs" >&2; exit 1; }
  echo "export SOC_TEST_OPENSEARCH_URL=http://127.0.0.1:$PORT"
else
  for _ in $(seq 1 120); do
    curl -sk -m 3 -u "admin:$(cat "$DIR/admin.pw")" "https://127.0.0.1:$PORT/_plugins/_security/authinfo" 2>/dev/null | grep -q '"user_name"' && ok=1 && break
    sleep 2
  done
  [ "${ok:-0}" = 1 ] || { echo "secured node did not start; see $NODE/logs" >&2; exit 1; }
  echo "export SOC_TEST_OPENSEARCH_SECURE_URL=https://127.0.0.1:$PORT"
  echo "export SOC_TEST_OPENSEARCH_ADMIN_PASSWORD_FILE=$DIR/admin.pw"
fi
