# Backend configuration and operations

Nothing here has been run against AWS or a real identity provider. Commands are the intended procedure; steps marked NOT TESTED have not been executed.

## Settings (environment variables)

| Variable | Required | Default | Meaning |
|---|---|---|---|
| `SOC_PUBLIC_BASE_URL` | yes | — | External HTTPS URL of the SOC UI, e.g. `https://soc.example.internal`. Used for redirects and the cross-origin check |
| `SOC_DB_HOST` / `SOC_DB_PORT` / `SOC_DB_NAME` / `SOC_DB_USER` | yes (host) | 5432 / `soc` / `soc_api` | Database |
| `SOC_DB_AUTH` | no | `iam` | `iam` (RDS IAM token per connection) or `password_file` |
| `SOC_DB_PASSWORD_FILE` | with `password_file` | — | File holding the password; read at each connect |
| `SOC_DB_SSLMODE` / `SOC_DB_SSLROOTCERT` | no | `verify-full` / — | TLS to the database; point the root cert at the Amazon RDS CA bundle |
| `SOC_DATABASE_URL` | no | — | Full SQLAlchemy URL; development and tests only |
| `SOC_AWS_CREDENTIALS_FILE` | on the shared host | — | Role credentials written by the host credential broker |
| `SOC_OIDC_ISSUER` | for sign-in | — | Must be `https`. Without it, login answers 503 |
| `SOC_OIDC_CLIENT_ID`, `SOC_OIDC_REDIRECT_URI` | with issuer | — | Redirect URI is `<base>/api/v1/auth/callback` |
| `SOC_OIDC_CLIENT_SECRET_FILE` | confidential client only | — | File, never an environment value |
| `SOC_OIDC_SCOPES` | no | `openid profile email` | |
| `SOC_OIDC_ALLOWED_ALGS` | no | `RS256,ES256` | Asymmetric algorithms only |
| `SOC_OIDC_GROUPS_CLAIM` | no | `groups` | Claim listing the user's groups |
| `SOC_OIDC_GROUP_ROLE_MAP` | no | `{}` | JSON, group identifier → `soc_analyst` / `soc_lead` / `soc_admin` / `auditor` |
| `SOC_BOOTSTRAP_ADMIN_SUBJECTS` | first start | — | Comma-separated OIDC `sub` values that receive `soc_admin` at login |
| `SOC_OIDC_POST_LOGOUT_REDIRECT_URI` | no | — | |
| `SOC_SESSION_IDLE_MINUTES` / `SOC_SESSION_ABSOLUTE_HOURS` | no | 30 / 8 | |
| `SOC_REQUIRE_FOUR_EYES` | no | `true` | Proposer cannot approve their own decision |
| `SOC_RATE_LIMIT_PER_MINUTE` / `SOC_AUTH_RATE_LIMIT_PER_MINUTE` | no | 300 / 20 | Per session (or address) / per address on login endpoints |
| `SOC_TRUSTED_PROXY_HOPS` | no | 1 | Number of reverse proxies in front of the API |
| `SOC_MAX_STREAM_CLIENTS` | no | 50 | |
| `SOC_API_DOCS_ENABLED` | no | `true` (compose sets `false`) | `/api/docs`, `/api/openapi.json` |
| `SOC_LOG_LEVEL` | no | `INFO` | |

Ask the identity provider owner how groups appear in the ID token (names or object IDs, and whether large memberships are truncated) before filling `SOC_OIDC_GROUP_ROLE_MAP`.

## First deployment (after Terraform is approved and applied) — NOT TESTED

1. On the host, download the Amazon RDS certificate bundle to `/etc/soc/rds/global-bundle.pem`.
2. Add two lines to `/etc/soc/broker.conf` (role ARNs from `terraform output function_role_arns`):
   `backend <backend role ARN> 2004` and `db-migrator <db-migrator role ARN> 2004`.
3. Create the database roles as the master user (password from the secret in `terraform output database_master_secret_arn`):

```bash
psql "host=$SOC_DB_HOST dbname=soc user=soc_master sslmode=verify-full sslrootcert=/etc/soc/rds/global-bundle.pem" -v ON_ERROR_STOP=1 -v db=soc -f database/roles.sql
```

```bash
psql "host=$SOC_DB_HOST dbname=soc user=soc_master sslmode=verify-full sslrootcert=/etc/soc/rds/global-bundle.pem" -c "GRANT rds_iam TO soc_api, soc_migrator;"
```

4. Run migrations:

```bash
docker compose --profile migrate run --rm db-migrate
```

5. Re-run the `roles.sql` command from step 3 (applies grants to the new tables).
6. Start the API:

```bash
docker compose up -d backend
```

## Verify

```bash
docker compose exec backend python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health').read())"
```

Expected: `{"status":"ok"}`. After signing in, `GET /api/v1/health/details` shows schema revision and component status.

## Rollback

| Change | Rollback |
|---|---|
| Backend image | `SOC_IMAGE_TAG=<previous>` then `docker compose up -d backend` |
| Schema `0001` (only revision) | `docker compose --profile migrate run --rm db-migrate alembic downgrade base` — **drops all application tables and data**; take a snapshot first |
| Database instance | Deletion protection is on; removal is a deliberate two-step change, not a rollback |

## Local development and tests

```bash
eval "$(./scripts/dev/start-test-postgres.sh)"
```

```bash
make backend-test
```

Tests drop and rebuild the schema of the database named in `SOC_TEST_DATABASE_URL`; the name must contain `test`.
