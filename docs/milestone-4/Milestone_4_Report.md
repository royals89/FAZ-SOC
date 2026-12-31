# Milestone 4 — Backend and database

Date: 2026-12-31 · Branch: `claude/milestone-4-backend`

**Status in one line:** the backend API, database schema, single sign-on, role-based access and audit trail are written and pass 121 tests against a real local PostgreSQL 16 and a **fake** identity provider. Nothing is deployed: no AWS resource was created, no image was built, no real identity provider was contacted.

## 1. What was built

| Area | Content |
|---|---|
| Schema | 27 tables covering every entity in the plan (users/roles/permissions, sites, FortiAnalyzers, firewalls, incidents with events/assignments/notes/decisions, detection rules/versions/results, AI investigation records, reports/schedules, notifications, audit trail, configuration), plus login-session tables. Foreign keys, unique and check constraints, indexes, `created_at`/`updated_at` maintained by the database. |
| Migrations | Alembic, one initial revision (`0001`), reversible. Seeds the 4 roles and 20 permissions. |
| Audit trail | `audit_events` is append-only: a database trigger rejects update/delete/truncate, and the run-time database role has no such privilege. |
| Database roles | `soc_api` (run time, data only) and `soc_migrator` (schema owner) — `database/roles.sql`. |
| Sign-in | OpenID Connect Authorization Code + PKCE, handled by the backend. ID token signature, issuer, audience, expiry and nonce are verified. Server-side sessions; cookie `__Host-soc_session` (HttpOnly, Secure, SameSite=Lax); 30 min idle / 8 h absolute. |
| CSRF | Per-session token in `X-CSRF-Token` plus Origin/Referer check on every state-changing request. |
| Authorization | Checked in the API on every endpoint, from the database on every request. Denials are audited. |
| API | 43 paths under `/api/v1`: auth, dashboard, events, incidents, detections, AI investigations, sites, firewalls, reports, audit, admin, health, stream. Pagination, validation, uniform errors with correlation ID, rate limiting, JSON logs, OpenAPI. |
| Infrastructure code | Terraform `modules/rds` (private, encrypted, TLS forced, IAM logins, managed master password, deletion protection) and two IAM roles (`backend`, `db-migrator`). Compose services `backend` and `db-migrate`. |

### Roles

| Role | Can do |
|---|---|
| SOC Analyst | Read everything operational; create incidents; update, annotate and propose decisions **only on incidents assigned to them** |
| SOC Lead | Analyst rights on any incident; assign/unassign; approve or reject decisions; reopen closed incidents; manage report schedules |
| SOC Administrator | Users and roles, sites/firewalls/FortiAnalyzer records, detection rule on/off, configuration. Cannot work incidents |
| Auditor | Read-only, including the audit trail |

Two-person rule: a decision cannot be approved by the person who proposed it (`SOC_REQUIRE_FOUR_EYES`, default on). An incident cannot be closed without an approved decision.

### Deliberately answering "not available"

| Endpoint | Response | Built in |
|---|---|---|
| `GET /events/search`, `GET /events/{id}` | 503 `event_store_not_configured` | Milestone 5 (needs OpenSearch) |
| `POST /ai/investigations` | 503 `ai_not_configured` | Milestone 6 |
| `POST /reports` | 503 `report_worker_not_configured` | Milestone 8 |

Report schedules can be stored, but nothing runs them yet. Detection rules can be read and switched on/off, but none exist until Milestone 5.

## 2. Files

Created: `backend/` (application `soc_backend/`, `tests/`, `pyproject.toml`, `Dockerfile`), `database/` (`alembic.ini`, `migrations/`, `roles.sql`), `infrastructure/terraform/modules/rds/`, `infrastructure/terraform/environments/prod/tests/database.tftest.hcl`, `scripts/dev/start-test-postgres.sh`, `docs/milestone-4/`.

Modified: `docker-compose.yml` (services `backend`, `db-migrate`), `infrastructure/terraform/environments/prod/{main,variables,outputs}.tf` and `terraform.tfvars.example`, the two existing Terraform test files (fixtures now use two subnets), `Makefile`, `README.md`.

## 3. Tests performed and results

| Check | Result |
|---|---|
| Backend suite (`make backend-test`), real PostgreSQL 16.16, fake identity provider | **121 passed, 0 failed** (run twice) |
| Migration up → down → up in a scratch database | PASS (27 tables; nothing left behind after downgrade) |
| Models vs migrated schema drift (`alembic check`) | PASS |
| `roles.sql` before first migration, migrate as `soc_migrator`, `roles.sql` again | PASS |
| `terraform fmt -check`, `terraform validate` | PASS |
| `terraform test` (mocked provider) | **25 passed, 0 failed** (8 new) |
| Collector regression | 78 passed |
| Pipeline regression | 14 passed |
| Compose file parses as YAML | PASS |

What the backend tests cover: every endpoint rejects unauthenticated calls; a user with no role gets 403 everywhere; an auditor cannot change anything on any endpoint; role matrix on 14 representative endpoints; forged/expired/wrong-audience/wrong-issuer/`alg=none`/symmetric-algorithm/wrong-key ID tokens; state replay; PKCE; open-redirect attempts; session idle/absolute expiry and revocation; CSRF and cross-origin requests; assignment rule; status transitions; concurrent-edit detection; two-person rule; last-administrator and self-lockout guards; SQL-injection and wildcard strings in search; error bodies do not leak internals; a failed request leaves no partial data; rate limiting; the live stream over a real HTTP connection.

**NOT TESTED / NOT PERFORMED**

- Any real identity provider. Issuer, client ID, group claim and group names are unknown.
- Amazon RDS: no `terraform plan`, no apply, no IAM-token login against RDS (token generation is tested locally only), `roles.sql` on RDS.
- PostgreSQL 17 (the planned RDS version); tests ran on 16.16.
- Container image build and `docker compose up` (no Docker daemon in the authoring session).
- Load/performance of the API.
- Independent penetration test.

## 4. Known limitations

1. Rate limiting is in memory, per process. The backend must run as one process (as configured) until a shared limiter exists.
2. The live stream polls the database every 2 s per connected client (cap: 50 clients).
3. Expired sessions are purged only at backend start.
4. Every role with `incident.read` sees all incidents; there is no per-site scoping.
5. Reading the audit trail is not itself audited.
6. No back-channel (IdP-initiated) logout; disabling a user in the SOC ends their sessions immediately, disabling them at the IdP takes effect at session expiry (max 8 h).
7. Roles mapped from IdP groups are refreshed only at login.
8. No API to create or edit detection rules (they will be loaded from `detection-rules/` in Milestone 5).

## 5. Security findings

| # | Finding | Status |
|---|---|---|
| 1 | Database commit happened after the response was sent, so a client could be told "success" for a change that then failed to commit. Found by the first login test. | Fixed: commit happens before the response; test `test_a_failed_request_changes_nothing` |
| 2 | Audit-trail listing crashed (500) when filters were omitted. | Fixed; covered by tests |
| 3 | Role script could not be run before the first migration (it referenced tables that did not exist yet). | Fixed; deployment order is tested |
| 4 | Client address taken from `X-Forwarded-For` could be an arbitrary string. | Fixed: only the trusted proxy position is used and the value must be a valid IP |
| 5 | **Open — prerequisite:** the host security group allows outbound HTTPS only inside the VPC. If the identity provider is on the internet, the backend cannot reach it for discovery, keys and token exchange until an approved egress path exists. | Needs a decision |
| 6 | **Open:** base images are not pinned by digest. | Before first build |
| 7 | **Open:** the first administrator is named by OIDC subject in `SOC_BOOTSTRAP_ADMIN_SUBJECTS`; remove it after real administrators exist. | Operational step |

No secrets, keys or real user data are in the repository. Test users, tokens and keys are generated at test time.

## 6. Cost impact

No resource was created; cost so far is zero. When applied, this milestone adds the database already counted in the Milestone 0 estimate:

| Option | Monthly (Mumbai list price, Milestone 0 figures) |
|---|---|
| `db.m7g.large`, Multi-AZ, 100 GB (default) | ≈ USD 376 |
| `db.t4g.medium`, Single-AZ (proof of concept) | ≈ USD 68 |

One Secrets Manager secret for the master password is additional (small; not re-priced in this session). No change to the overall estimate range.

## 7. Open items for you

| Item | Why it matters |
|---|---|
| Identity provider details: issuer URL, client registration (redirect URI `https://<soc-host>/api/v1/auth/callback`), group claim name, the four group identifiers | Sign-in cannot be configured without them |
| Network path from the host to the identity provider (finding 5) | Sign-in will fail without it |
| Two private subnets in different Availability Zones | RDS requires them |
| Multi-AZ or Single-AZ for the database | ≈ USD 300/month difference |
| OIDC subject of the first administrator | Bootstrap |

## 8. Next milestone

Milestone 5 — detection engine and OpenSearch (7-day searchable store, event search behind `/events`, deterministic rules creating incidents through this schema).
