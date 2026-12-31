# Frontend — development and operations

## Layout

```
frontend/
  src/api/         fetch wrapper (cookie session, CSRF), API types, shared queries
  src/auth/        session state, permission checks
  src/components/  design system, shell, tables, filters, charts
  src/pages/       one file per page
  src/lib/         formatting, time ranges, URL filters, live updates
  e2e/             Playwright browser tests (real API)
  nginx.conf       static file server inside the frontend container
reverse-proxy/     TLS edge: nginx.conf, api_proxy.inc
scripts/dev/       ui_stack.py, run-local-proxy.sh, run-ui-e2e.sh  (DEVELOPMENT ONLY)
```

## Local development (DEMO DATA only)

```bash
eval "$(scripts/dev/start-test-postgres.sh)"
```
```bash
eval "$(scripts/dev/start-test-opensearch.sh plain)"
```
```bash
python scripts/dev/ui_stack.py
```
```bash
cd frontend && npm ci && npm run dev
```

Open http://127.0.0.1:5173 and pick a persona on the dev sign-in page (analyst, lead, admin, auditor, no role). `ui_stack.py` **drops and rebuilds** the database it is pointed at, loads DEMO DATA, and refuses anything that is not a local database with "test" in its name. Without the OpenSearch line, event pages show "not connected".

## Checks

```bash
make ui-check
```
```bash
make ui-e2e
```

`ui-check`: typecheck, lint, unit tests, build. `ui-e2e`: builds, starts the dev stack and the shipped nginx configuration on https://127.0.0.1:8443 (self-signed), runs the browser tests, stops what it started. Needs nginx, openssl, and the two local test services above.

## Deployment (NOT PERFORMED — needs your approval and the open decisions)

Build from the repository root:

```bash
docker build -f frontend/Dockerfile -t "$SOC_IMAGE_REGISTRY/frontend:$SOC_IMAGE_TAG" frontend
```
```bash
docker build -t "$SOC_IMAGE_REGISTRY/reverse-proxy:$SOC_IMAGE_TAG" reverse-proxy
```

Host prerequisites:

| Item | Value |
|---|---|
| `/etc/soc/tls/tls.crt`, `/etc/soc/tls/tls.key` | Certificate chain and key for the UI host name, readable by UID 2009 only. Source: OPEN DECISION |
| `SOC_UI_BIND_IP` (in `/etc/soc/host.env`) | The host's private IP. Compose refuses to start the proxy without it |
| `SOC_PUBLIC_BASE_URL` | `https://<ui host name>`; must match what users type (cookie and Origin checks depend on it) |
| Security group | `ui_client_cidrs` in Terraform (rule already written in Milestone 1; not applied) |
| Database | Run migration `0004`, then re-run `database/roles.sql` |

Verify after start:

```bash
curl -sS -o /dev/null -D- https://<ui host name>/ | grep -iE "strict-transport|content-security|x-frame"
```
```bash
curl -sS https://<ui host name>/api/v1/health
```

Rollback: `docker compose stop reverse-proxy frontend` removes the interface without touching ingestion, detection or the API. Migration `0004` can be reverted with `alembic downgrade 0003` (deletes saved views only).

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `SOC_DEMO_DATA` | `false` | `true` shows the DEMO DATA badge on every page. Set it on any environment holding synthetic records. Never set data to demo without it |
| `SOC_UI_BIND_IP` | none (required) | Address the proxy publishes port 443 on |

## Proxy limits

20 API requests per second per address (burst 60, then 429), 6 concurrent live-update streams per address, 1 MB request bodies, live-update responses unbuffered with a one-hour read timeout (the browser reconnects by itself).
