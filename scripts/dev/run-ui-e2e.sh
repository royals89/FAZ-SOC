#!/usr/bin/env bash
# Browser end-to-end tests for the web interface. DEVELOPMENT ONLY.
# Builds the interface, starts the dev stack (real API, dev-only identity provider, DEMO DATA) and the
# shipped nginx configuration over TLS on loopback, runs Playwright, then stops what it started.
#
#   eval "$(scripts/dev/start-test-postgres.sh)"
#   eval "$(scripts/dev/start-test-opensearch.sh plain)"     # required: the events test reads indexed demo events
#   scripts/dev/run-ui-e2e.sh
#
# The database named in SOC_UI_DATABASE_URL (default: SOC_TEST_DATABASE_URL) is DROPPED and rebuilt.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PY="${PYTHON:-python}"
: "${SOC_TEST_OPENSEARCH_URL:?start the local OpenSearch test node first (scripts/dev/start-test-opensearch.sh plain)}"
export SOC_DEV_UI_URL=https://127.0.0.1:8443
LOG="$(mktemp)"

(cd "$ROOT/frontend" && npm run build >/dev/null)
"$PY" "$ROOT/scripts/dev/ui_stack.py" >"$LOG" 2>&1 &
STACK=$!
trap 'kill $STACK 2>/dev/null || true; "$ROOT/scripts/dev/run-local-proxy.sh" stop' EXIT
for _ in $(seq 1 60); do
  curl -fs "http://127.0.0.1:${SOC_DEV_API_PORT:-8400}/api/v1/health" >/dev/null 2>&1 && break
  kill -0 $STACK 2>/dev/null || { cat "$LOG" >&2; exit 1; }
  sleep 1
done
"$ROOT/scripts/dev/run-local-proxy.sh" start
cd "$ROOT/frontend"
SOC_E2E_URL=$SOC_DEV_UI_URL SOC_E2E_INSECURE_TLS=1 npx playwright test --trace off "$@"
