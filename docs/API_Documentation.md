# API Documentation (`/api/v1`)

> **Status.** Nothing has been deployed. All testing was local, against a local PostgreSQL and fakes for the external services.
> The real identity provider has not been chosen. Authentication was tested with a fake identity provider only (`backend/tests/fake_idp.py`).
> Status words: **VERIFIED** = shown by a test that exists (file named). **UNVERIFIED** = in the code, no test found. **NOT IMPLEMENTED** = no code exists.

## How this document was produced

The endpoint list was generated from the running application object, not typed by hand:

1. The app was built with `soc_backend.main:create_app` using minimal settings and an engine that was never connected (no database read or write).
2. Every registered route was listed, with its method and path.
3. For each route the dependency tree was walked to find the `require("...")` dependency (`backend/soc_backend/deps.py`) and read the permission codes it was created with.
4. Parameters, request body models and response models were read from `app.openapi()`.

Result: **71 operations**. Behaviour notes were then added by reading the handler code in `backend/soc_backend/api/*.py`.

| Fact | Value | Source |
|---|---|---|
| Base path | `/api/v1` | `backend/soc_backend/main.py` |
| API version string | `0.1.0` | `backend/soc_backend/__init__.py` |
| Content type | JSON, except the event stream and report downloads | |
| Interactive docs | `/api/docs` and `/api/openapi.json`, **off by default**. `SOC_API_DOCS_ENABLED=true` turns them on. When on, they need no login. | `main.py`, `config.py` |

Coverage by tests: every endpoint except `health`, `login` and `callback` rejects a request without a session (VERIFIED: `backend/tests/test_authz.py::test_every_endpoint_except_health_and_login_requires_a_session`).

---

## 1. Authentication

Login is OpenID Connect authorization code flow with PKCE. The browser then holds a session cookie. There are no API keys and no bearer tokens.

Source: `backend/soc_backend/api/auth.py`, `backend/soc_backend/security/oidc.py`, `backend/soc_backend/security/sessions.py`, `backend/soc_backend/deps.py`.

### 1.1 Login flow

| Step | What happens |
|---|---|
| 1 | Browser opens `GET /api/v1/auth/login?return_to=/some/path`. |
| 2 | The API creates a random `state`, `nonce` and PKCE verifier. It stores the SHA-256 of the state with the nonce and verifier in `oidc_login_states` (valid 10 minutes). It answers `302` to the identity provider with `response_type=code`, `code_challenge_method=S256`. |
| 3 | The identity provider sends the browser back to `GET /api/v1/auth/callback?code=...&state=...`. |
| 4 | The API looks up the state and deletes it (single use). It exchanges the code with the PKCE verifier and reads the ID token. |
| 5 | The ID token is verified: allowed signature algorithm (default `RS256`, `ES256`; `none` and `HS*` are refused in configuration), signature key from the provider's key set, issuer, audience, expiry, `nonce`. With several audiences, `azp` must equal the client ID. |
| 6 | The user row is created or updated. A disabled user is refused. |
| 7 | Roles are synchronised: subjects listed in `SOC_BOOTSTRAP_ADMIN_SUBJECTS` get `soc_admin` (source `bootstrap`); groups in the token are mapped to roles with `SOC_OIDC_GROUP_ROLE_MAP` (source `idp_group`). Group roles that are no longer in the token are removed. Manual roles stay. |
| 8 | A session is created and the cookie is set. The API answers `302` to `public_base_url + return_to`. |

`return_to` must be a relative path on the same site. Anything else becomes `/` (no open redirect). VERIFIED: `backend/tests/test_auth.py::test_return_to_cannot_redirect_off_site`.

Every failure in the callback gives the same answer: `401 login_failed`, "Login could not be completed". The reason is written to the log and the audit trail, not to the client.

If no identity provider is configured, `login` and `callback` answer `503 login_not_configured`. If the provider cannot be reached at login start, the answer is `503 identity_provider_unavailable`.

### 1.2 Session cookie

| Property | Value |
|---|---|
| Name | `__Host-soc_session` when secure cookies are on (default). `soc_session` when `SOC_COOKIE_SECURE` is off. |
| Attributes | `HttpOnly`, `Secure` (default), `SameSite=Lax`, `Path=/`, `Max-Age` = absolute lifetime |
| Value | Random token. The database stores only its SHA-256. |
| Idle timeout | 30 minutes (`SOC_SESSION_IDLE_MINUTES`). Extended by activity, at most once a minute, never past the absolute limit. |
| Absolute timeout | 8 hours (`SOC_SESSION_ABSOLUTE_HOURS`) |
| Logout | `POST /api/v1/auth/logout` revokes the session in the database and clears the cookie. |

On every request the API loads the session, checks that the user is active, and reads roles and permissions from the database. A removed role or a disabled account takes effect on the next request.

### 1.3 CSRF protection

Every request whose method is not `GET`, `HEAD` or `OPTIONS` must pass two checks (`deps.py`, `_check_csrf`):

| Check | Rule |
|---|---|
| Origin | If an `Origin` header is present it must equal the origin of `SOC_PUBLIC_BASE_URL`. If it is absent, the origin of `Referer` is checked the same way. If both are absent this check is skipped. |
| Token | Header `X-CSRF-Token` must equal the session's CSRF token. The token is returned by `GET /api/v1/auth/me`. |

Failure: `403 csrf_failed`.

### 1.4 Test status

| Area | Status | Test |
|---|---|---|
| Login, cookie attributes, PKCE, state, nonce, token validation, timeouts, logout, role sync | VERIFIED with the fake identity provider | `backend/tests/test_auth.py` |
| CSRF token, cross-site rejection, Referer fallback | VERIFIED | `backend/tests/test_authz.py` |
| Login against a real identity provider | UNVERIFIED (none chosen) | - |

---

## 2. Authorisation

Each endpoint names one or more permissions with `require("...")`. The caller needs **at least one** of them. A user's permissions are the union of the permissions of their roles.

A refusal is `403 forbidden` and is written to the audit trail with action `authorization.denied` and the required permissions. VERIFIED: `test_authz.py::test_denied_requests_are_audited_with_who_and_what`.

Some endpoints add a second rule in the handler. These are listed in section 7 as "extra rule".

### 2.1 Roles

Defined in `backend/soc_backend/rbac.py`. Seeded into the database by migrations `0001`, `0003` and `0004`. The API reads the matrix from the database at run time.

| Role | Description (from the code) |
|---|---|
| `soc_analyst` | SOC Analyst: investigates and updates incidents assigned to them |
| `soc_lead` | SOC Lead: assigns incidents, updates any incident, approves decisions |
| `soc_admin` | SOC Administrator: manages configuration, inventory, users and rules |
| `auditor` | Auditor: read-only access including the audit trail |

### 2.2 Roles to permissions matrix

Generated from `rbac.ROLE_PERMISSIONS`. It was also compared with the contents of a migrated local database (read-only query): identical.

| Permission | What it allows | analyst | lead | admin | auditor |
|---|---|---|---|---|---|
| `dashboard.read` | View dashboard summaries | yes | yes | yes | yes |
| `event.read` | Search and view events | yes | yes | yes | yes |
| `incident.read` | View incidents, notes, decisions and linked events | yes | yes | yes | yes |
| `incident.create` | Create an incident manually | yes | yes | - | - |
| `incident.update_assigned` | Update status and add notes on incidents assigned to the user | yes | yes | - | - |
| `incident.update_any` | Update status and add notes on any incident | - | yes | - | - |
| `incident.assign` | Assign or reassign incidents | - | yes | - | - |
| `decision.propose` | Propose a decision on an incident the user may update | yes | yes | - | - |
| `decision.approve` | Approve or reject a proposed decision | - | yes | - | - |
| `detection.read` | View detection rules and results | yes | yes | yes | yes |
| `detection.manage` | Enable or disable detection rules | - | - | yes | - |
| `ai.read` | View AI investigations | yes | yes | yes | yes |
| `ai.request` | Request an AI investigation | yes | yes | - | - |
| `ai.review` | Accept or reject an AI investigation result | yes | yes | - | - |
| `inventory.read` | View sites, FortiAnalyzers and firewalls | yes | yes | yes | yes |
| `inventory.manage` | Create and change sites, FortiAnalyzers and firewalls | - | - | yes | - |
| `report.read` | View reports and schedules | yes | yes | yes | yes |
| `report.manage` | Create reports and manage schedules | - | yes | yes | - |
| `audit.read` | View the audit trail | - | - | yes | yes |
| `admin.users` | Manage users and role assignments | - | - | yes | - |
| `admin.config` | Manage system configuration | - | - | yes | - |
| `view.save` | Save and delete personal filter views | yes | yes | yes | - |

A user with no role has no permission and can only call `auth/me` and `auth/logout`.

Test status: VERIFIED. `backend/tests/test_schema.py::test_role_and_permission_seed_matches_code`, `backend/tests/test_authz.py::test_role_matrix`, `::test_auditor_is_read_only_on_every_endpoint`, `::test_user_without_a_role_can_do_nothing`.

---

## 3. Error format

Every error has the same shape (`backend/soc_backend/errors.py`):

```json
{
  "error": {
    "code": "version_conflict",
    "message": "The incident was changed by someone else; reload and retry",
    "correlation_id": "5f0c...",
    "details": [{"field": "severity", "problem": "..."}]
  }
}
```

- `details` is present only for request validation errors raised by the framework. It is a list of `{field, problem}`.
- `correlation_id` matches the `X-Request-ID` response header and the server log.
- Internal details (SQL, host names, stack traces) are never returned.

VERIFIED: `backend/tests/test_api.py::test_error_shape_correlation_id_and_security_headers`, `::test_internal_errors_do_not_leak_details`, `backend/tests/test_security.py`.

### 3.1 Error codes

General codes:

| HTTP | Code | When |
|---|---|---|
| 400 | `invalid_input` | A value passed validation but the database cannot store or compare it (for example a NUL byte) |
| 401 | `not_authenticated` | No session cookie |
| 401 | `session_expired` | Session unknown, revoked or timed out |
| 401 | `account_disabled` | The user is disabled |
| 401 | `login_failed` | Any failure in the login callback |
| 403 | `forbidden` | Missing permission, or an extra rule refused the action |
| 403 | `csrf_failed` | Wrong origin, or missing or wrong `X-CSRF-Token` |
| 404 | `not_found` | Unknown path or unknown resource |
| 405 | `method_not_allowed` | |
| other | `http_error` | Any other framework HTTP error |
| 409 | `conflict` | A unique value already exists (site code, firewall serial, `faz_id`, schedule name, saved view name) |
| 409 | `version_conflict` | Optimistic locking failed (incident, configuration entry) |
| 422 | `validation_error` | Request validation failed. Also raised by handlers for bad references and ranges (then without `details`). |
| 429 | `rate_limited` | Request rate limit. Carries `Retry-After`. |
| 500 | `internal_error` | Unhandled error |
| 503 | `database_unavailable` | Database unreachable. Carries `Retry-After: 15`. |

Feature codes:

| HTTP | Code | Endpoint area |
|---|---|---|
| 409 | `invalid_transition` | Incident status change not allowed |
| 409 | `decision_required` | Closing an incident without an approved decision |
| 409 | `incident_closed` | Proposing a decision on a closed incident |
| 409 | `decision_pending` | A decision is already waiting for review |
| 409 | `already_reviewed` | Decision or AI investigation was already reviewed |
| 409 | `already_linked` | Event already linked to the incident |
| 409 | `self_lockout` | Admin disabling their own account or removing their own admin role |
| 409 | `last_admin` | Action would leave no active administrator |
| 409 | `investigation_in_progress` | An investigation of the incident is queued or running |
| 409 | `not_reviewable` | AI investigation is not completed |
| 409 | `report_not_ready` | Report has no file yet |
| 409 | `limit_reached` | More than 100 saved views |
| 422 | `invalid_report` | Unknown report type or bad report parameters |
| 422 | `invalid_timezone` | Unknown time zone in a schedule |
| 429 | `ai_daily_limit_reached` | Daily AI investigation limit used up |
| 429 | `too_many_reports` | 20 reports are already queued or running |
| 404 | `report_file_missing` | The report file is no longer in storage |
| 500 | `report_integrity` | Stored report file does not match its checksum |
| 503 | `login_not_configured` | No identity provider configured |
| 503 | `identity_provider_unavailable` | Identity provider not reachable at login start |
| 503 | `event_store_not_configured` | No OpenSearch endpoint configured |
| 503 | `event_store_unavailable` | OpenSearch error |
| 503 | `ai_not_configured` | `SOC_AI_ENABLED` is off |
| 503 | `report_worker_not_configured` | `SOC_REPORTS_ENABLED` is off |
| 503 | `report_store_not_configured` | No report storage configured |
| 503 | `report_store_unavailable` | Report storage could not be read |
| 503 | `metrics_not_configured` | `SOC_MONITORED_RESOURCES` not set |
| 503 | `metrics_unavailable` | CloudWatch could not be read |
| 503 | `stream_capacity` | Too many live stream connections. Carries `Retry-After: 30`. |

### 3.2 Response headers on every response

Set by `backend/soc_backend/middleware.py`: `X-Request-ID`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store`, `Content-Security-Policy: default-src 'none'; frame-ancestors 'none'`, `Cross-Origin-Resource-Policy: same-origin`, and `Strict-Transport-Security` when secure cookies are on.

A client may send `X-Request-ID` (8 to 64 characters of letters, digits, `.`, `_`, `-`). It is then used as the correlation ID. Otherwise the server creates one.

---

## 4. Rate limiting

Source: `backend/soc_backend/middleware.py` (`RateLimiter`, `_rate_limit`).

| Requests | Key | Default limit | Setting |
|---|---|---|---|
| `/api/v1/auth/login*`, `/api/v1/auth/callback*` | Client address | 20 per minute | `SOC_AUTH_RATE_LIMIT_PER_MINUTE` |
| All other paths, with a session cookie | SHA-256 of the cookie value | 300 per minute | `SOC_RATE_LIMIT_PER_MINUTE` |
| All other paths, with a session cookie (second check) | Client address | 3,000 per minute: the per-session limit times `rate_limit_address_multiplier` (10) | The multiplier is a fixed default in `config.py`; it has no environment variable |
| All other paths, without a cookie | Client address | 300 per minute | `SOC_RATE_LIMIT_PER_MINUTE` |
| `/api/v1/health` | Not limited | - | - |

- Windows are fixed one-minute windows.
- Over the limit: `429 rate_limited` with `Retry-After` (seconds to the next window).
- The client address is taken from `X-Forwarded-For`, counting `SOC_TRUSTED_PROXY_HOPS` entries from the right (default 1).
- Counters are in memory, per process. With more than one backend process each has its own counters. A shared store is NOT IMPLEMENTED.
- The cookie value is used as the key **before** it is validated. A client that sends a new cookie value on every request still meets the ceiling per client address, so rotating the cookie does not reset the limit. The ceiling is ten times the per-session limit because several users may share one address.

Separate business limits: AI investigations per UTC day (`SOC_AI_DAILY_LIMIT`, default 200), 20 waiting reports, 100 saved views per user, 50 live stream connections (`SOC_MAX_STREAM_CLIENTS`).

VERIFIED: `backend/tests/test_api.py::test_rate_limiting`, `::test_rate_limiter_windows`, `::test_client_address_is_taken_from_the_trusted_proxy_position_only`, `backend/tests/test_security.py::test_rotating_the_session_cookie_does_not_reset_the_rate_limit`.

---

## 5. Pagination conventions

Three styles are used.

| Style | Used by | Request | Response |
|---|---|---|---|
| Limit and offset | Most list endpoints (marked "paged" in section 7) | `limit` 1 to 200, default 50. `offset` 0 to 1,000,000, default 0. | `{"items": [...], "total": n, "limit": n, "offset": n}` |
| Cursor by ID | `GET /audit/events` | `limit` 1 to 500, default 100. `before_id` = return entries older than this ID. | `{"items": [...], "next_before_id": n or null}`. Newest first. |
| Opaque cursor | `GET /events/search` | `limit` 1 to 500, default 50. `cursor` from the previous page. | `{"items": [...], "next_cursor": "..." or null, "timed_out": bool, "backend": "opensearch"}`. No total. |

Source: `backend/soc_backend/pagination.py`, `api/records.py` (`list_audit`), `api/events.py`.

Some lists are not paged and return a plain JSON array: decisions of an incident, report schedules, report types, roles, FortiAnalyzers, configuration entries, saved views (at most 200), assignable users (at most 500), incident history (`limit` up to 200).

Other conventions:

- IDs are UUIDs unless stated. A malformed UUID is `422 validation_error`.
- Times are ISO 8601. Range filters are inclusive at the start and exclusive at the end (`>= from`, `< to`).
- Request bodies reject unknown fields (`422`). VERIFIED: `backend/tests/test_security.py::test_unknown_and_privileged_fields_cannot_be_set`.
- Free-text search (`q`) is a literal, case-insensitive substring match. `%` and `_` are not wildcards. VERIFIED: `test_security.py::test_like_wildcards_in_search_are_literal`.

---

## 6. Live event stream

`GET /api/v1/stream` — permission `incident.read`. Source: `backend/soc_backend/api/system.py` (`stream`). VERIFIED: `backend/tests/test_stream.py`.

This is a server-sent events stream (`text/event-stream`). It announces incidents that were created or changed. It does **not** carry log events.

| Topic | Behaviour |
|---|---|
| How it works | The server polls the `incidents` table every 2 seconds for rows whose `updated_at` is newer than the last one sent. It is not a push from the database. |
| First message | `retry: 5000` (browser reconnect delay, milliseconds) |
| Data message | `id: <updated_at>`, `event: incident`, `data: {"id", "reference", "status", "severity", "title", "version", "updated_at"}` |
| Keep-alive | A comment line `: keep-alive` every 15 seconds |
| Resume | Send `Last-Event-ID` with the last `id`. The server resumes from that time, but never replays more than one hour and never starts in the future. A value without a time zone is read as UTC. A value that is not a date-time is ignored. Without the header the stream starts from "now". |
| Session end | When the session reaches its absolute limit the server sends `event: session_expired` and closes. |
| Re-check while open | Every `stream_recheck_seconds` (default 30 s, a fixed default in `config.py` with no environment variable) the server checks that the session still exists and is not revoked, that the user is active, and that the user still has `incident.read`. If not, it sends `event: session_expired` and closes. So sign-out, a disabled user or a removed role ends an open stream within about 30 seconds. |
| Capacity | More than `SOC_MAX_STREAM_CLIENTS` (default 50) open streams: `503 stream_capacity`, `Retry-After: 30`. |
| Headers | `Cache-Control: no-store`, `X-Accel-Buffering: no` |

Limit to know (see section 9, item 1): the stream does not re-check idle expiry while open.

VERIFIED: `backend/tests/test_stream.py::test_stream_accepts_a_last_event_id_without_a_time_zone`, `::test_stream_ends_when_the_session_or_permission_is_withdrawn`, `::test_stream_ends_when_the_session_reaches_its_absolute_limit`.

---

## 7. Endpoints

Paths are relative to `/api/v1`. "Session" means a valid session cookie and no specific permission. All state-changing requests also need `X-CSRF-Token` (section 1.3). "Audited" means a row is written to the audit trail in the same transaction.

### 7.1 Authentication (`api/auth.py`)

| Method | Path | Permission | Main parameters | Returns |
|---|---|---|---|---|
| GET | `/auth/login` | None (public) | Query `return_to` (max 512) | `302` to the identity provider |
| GET | `/auth/callback` | None (public) | Query `code`, `state`, `error` | `302` to `return_to` and sets the session cookie. `401 login_failed` on any failure. |
| GET | `/auth/me` | Session | - | `id`, `email`, `display_name`, `roles`, `permissions`, `csrf_token`, `demo_data`, `session_idle_expires_at`, `session_absolute_expires_at` |
| POST | `/auth/logout` | Session | - | `{"message": "logged out", "identity_provider_logout_url": url or null}`. Clears the cookie. Audited. |

### 7.2 Dashboard (`api/dashboard.py`)

| Method | Path | Permission | Main parameters | Returns |
|---|---|---|---|---|
| GET | `/dashboard/summary` | `dashboard.read` | - | Counts from PostgreSQL: `incidents_by_status`, `open_incidents_by_severity`, `open_incidents_unassigned`, `incidents_created_24h`, `incidents_created_7d`, `decisions_pending_review`, `detections_24h`, `firewalls_total`, `firewalls_active`, `firewalls_seen_24h`, `fortianalyzers_active`, `ai_investigations_24h`. Plus `event_metrics` (24-hour event counts from the event store, with `top_firewalls` and `top_sites`) or `null`, and `event_metrics_status` (`available` or `unavailable: <reason>`). |
| GET | `/dashboard/incident-trend` | `dashboard.read` | Query `days` 1 to 90, default 14 | Array of `{day, created, closed}` per UTC day |

### 7.3 Events (`api/events.py`)

Events are read from the event store (OpenSearch), not from PostgreSQL. Without `SOC_OPENSEARCH_ENDPOINT` both endpoints answer `503 event_store_not_configured`.

| Method | Path | Permission | Main parameters | Returns |
|---|---|---|---|---|
| GET | `/events/search` | `event.read` | Required: `start`, `end` (range at most 7 days, `end` after `start`). Optional filters: `devid`, `srcip`, `dstip`, `action`, `severity`, `event_type`, `text` (2 to 200 characters, all words must match the message). `limit` 1 to 500, `cursor`. | `{items, next_cursor, timed_out, backend}`. Newest first. Items omit the `raw` and `extra` fields. |
| GET | `/events/{event_id}` | `event.read` | Path `event_id`: 26-character ULID | The full stored event, including the original message. `404` if not found. |

VERIFIED against a fake OpenSearch: `backend/tests/test_events_opensearch.py`. Against a real OpenSearch service: UNVERIFIED in the backend tests.

### 7.4 Incidents (`api/incidents.py`, history in `api/ui.py`)

| Method | Path | Permission | Main parameters | Returns |
|---|---|---|---|---|
| GET | `/incidents` | `incident.read` | Query: `status` (repeatable), `severity` (repeatable), `assignee` (`me`, `none` or a user ID), `site_id`, `firewall_id`, `q` (title or reference), `created_from`, `created_to`. Paged. | Page of incidents, newest first |
| POST | `/incidents` | `incident.create` | Body: `title`, `severity`; optional `description`, `category`, `site_id`, `firewall_id` | `201` incident (`source` = `manual`). Audited. |
| GET | `/incidents/{incident_id}` | `incident.read` | - | Incident |
| PATCH | `/incidents/{incident_id}` | `incident.update_assigned` or `incident.update_any` | Body: `version` (required); optional `title`, `description`, `severity`, `status`, `category` | Updated incident. Audited with the changes. |
| POST | `/incidents/{incident_id}/assign` | `incident.assign` | Body: `assignee_id` | Incident. Audited. |
| DELETE | `/incidents/{incident_id}/assignment` | `incident.assign` | - | Incident with no assignee. Audited. |
| GET | `/incidents/{incident_id}/notes` | `incident.read` | Paged | Page of notes, oldest first: `id`, `body`, `author`, `created_at` |
| POST | `/incidents/{incident_id}/notes` | `incident.update_assigned` or `incident.update_any` | Body: `body` (1 to 10,000 characters) | `201` note. Audited. |
| GET | `/incidents/{incident_id}/events` | `incident.read` | Paged | Page of event links: `id`, `event_id`, `event_ts`, `devid`, `summary`, `created_at` |
| POST | `/incidents/{incident_id}/events` | `incident.update_assigned` or `incident.update_any` | Body: `event_id` (ULID); optional `event_ts`, `devid`, `summary` (small object, under 4000 characters) | `201` event link. `409 already_linked`. Audited. |
| GET | `/incidents/{incident_id}/decisions` | `incident.read` | - | Array of decisions, oldest first |
| POST | `/incidents/{incident_id}/decisions` | `decision.propose` | Body: `decision` (`true_positive`, `false_positive`, `benign_expected`, `escalated`), `rationale` | `201` decision with status `pending`. Audited. |
| POST | `/incidents/{incident_id}/decisions/{decision_id}/review` | `decision.approve` | Body: `approve` (boolean); optional `comment` | Decision with status `approved` or `rejected`. Audited. |
| GET | `/incidents/{incident_id}/history` | `incident.read` | Query `limit` 1 to 200, default 100 | Array of audit entries for this incident, newest first: `id`, `occurred_at`, `actor_label`, `action`, `outcome`, `details`. No addresses or browser details. |

Incident fields returned: `id`, `reference`, `title`, `description`, `severity`, `status`, `category`, `source`, `site_id`, `firewall_id`, `first_event_at`, `last_event_at`, `closed_at`, `version`, `created_at`, `updated_at`, `assignee` (`id`, `display_name`, `email` or `null`), `event_count`.

Extra rules enforced in the handlers:

| Rule | Result when broken |
|---|---|
| A user with only `incident.update_assigned` may change, add notes to, link events to, or propose decisions on an incident only when it is assigned to them. | `403 forbidden`, audited |
| `version` in the PATCH body must equal the stored version. | `409 version_conflict` |
| Status changes must follow the table below. | `409 invalid_transition` |
| Reopening a closed incident needs `incident.update_any`. | `403 forbidden`, audited |
| Closing needs at least one approved decision. | `409 decision_required` |
| The assignee must be active and hold `incident.update_assigned`. | `422 validation_error` |
| Only one pending decision per incident; none on a closed incident. | `409 decision_pending`, `409 incident_closed` |
| A decision cannot be reviewed by the person who proposed it (`SOC_REQUIRE_FOUR_EYES`, default on). | `403 forbidden`, audited |
| A decision can be reviewed once. | `409 already_reviewed` |

Allowed status changes (`incidents.py`, `TRANSITIONS`):

| From | To |
|---|---|
| `new` | `triaged`, `investigating`, `closed` |
| `triaged` | `investigating`, `closed` |
| `investigating` | `contained`, `resolved`, `closed` |
| `contained` | `investigating`, `resolved` |
| `resolved` | `investigating`, `closed` |
| `closed` | `investigating` |

There is no endpoint to delete an incident, a note, a decision or an event link.

VERIFIED: `backend/tests/test_api.py` (lifecycle, transitions, concurrent edits, filters, notes, links), `backend/tests/test_authz.py` (assignment rule, four-eyes rule, closing rule), `backend/tests/test_ui_api.py` (history).

### 7.5 Detections (`api/records.py`, statistics in `api/ui.py`)

| Method | Path | Permission | Main parameters | Returns |
|---|---|---|---|---|
| GET | `/detections/rules` | `detection.read` | Query: `category`, `enabled`. Paged. | Page of rules: `id`, `rule_key`, `name`, `category`, `severity`, `enabled`, `updated_at` |
| GET | `/detections/rules/{rule_id}` | `detection.read` | - | Rule plus `versions` (newest first): `id`, `version`, `definition`, `definition_sha256`, `created_at` |
| PATCH | `/detections/rules/{rule_id}` | `detection.manage` | Body: `enabled` (boolean) | Rule. Audited as `detection.rule.enable` or `detection.rule.disable`. |
| GET | `/detections/results` | `detection.read` | Query: `incident_id`, `rule_id`, `devid`, `matched_from`, `matched_to`. Paged. | Page of results, newest first: `id`, `rule_version_id`, `incident_id`, `dedup_key`, `devid`, `matched_at`, `event_count`, `details` |
| GET | `/detections/rule-stats` | `detection.read` | Query `days` 1 to 90, default 7 | `{window_days, items}`. Per rule: `detections`, `events`, `incidents`, `last_matched_at`, `true_positives`, `false_positives`, `undecided` (from each incident's latest approved decision). |

Rules cannot be created, edited or deleted through the API. Only the on/off switch can be changed. Rule definitions are loaded by the detection worker.

### 7.6 AI investigations (`api/records.py`)

| Method | Path | Permission | Main parameters | Returns |
|---|---|---|---|---|
| GET | `/ai/investigations` | `ai.read` | Query: `incident_id`, `status` (repeatable), `review_status`. Paged. | Page of investigations, newest first |
| GET | `/ai/investigations/{investigation_id}` | `ai.read` | - | Investigation plus `output`, `input_tokens`, `output_tokens`, `review_note`, `evidence` (`event_id`, `claim`, `validated`), `tool_calls` (`sequence`, `tool_name`, `arguments`, `result_summary`, `status`, `duration_ms`) |
| POST | `/ai/investigations` | `ai.request` | Body: `incident_id` | `202` investigation with status `queued`. The work is done later by the AI worker. Audited. |
| POST | `/ai/investigations/{investigation_id}/review` | `ai.review` | Body: `decision` (`accepted` or `rejected`); optional `note` (max 4000) | Investigation. Only a completed, not yet reviewed investigation. Audited. |

Investigation fields: `id`, `incident_id`, `trigger`, `status`, `model_id`, `prompt_version`, `summary`, `error`, `suggested_severity`, `assessment`, `confidence`, `review_status`, `reviewed_at`, `started_at`, `completed_at`, `created_at`.

`suggested_severity`, `assessment` and `confidence` are suggestions read from the stored output. The incident's own severity is not changed by an investigation or by its review.

Refusals of the POST: `503 ai_not_configured` (feature off), `404 not_found` (incident), `429 ai_daily_limit_reached`, `409 investigation_in_progress`.

VERIFIED: `backend/tests/test_ai_api.py`. The API only queues and reads records; it does not call any model itself.

### 7.7 Inventory (`api/inventory.py`, FortiAnalyzers in `api/admin.py`)

| Method | Path | Permission | Main parameters | Returns |
|---|---|---|---|---|
| GET | `/sites` | `inventory.read` | Query `active`. Paged. | Page of sites, by code |
| POST | `/sites` | `inventory.manage` | Body: `code`, `name`; optional `country`, `timezone` | `201` site. `409 conflict` on a duplicate code. Audited. |
| GET | `/sites/{site_id}` | `inventory.read` | - | Site |
| PATCH | `/sites/{site_id}` | `inventory.manage` | Body, all optional: `name`, `country`, `timezone`, `is_active` | Site. Audited. The code cannot be changed. |
| GET | `/firewalls` | `inventory.read` | Query: `site_id`, `active`, `q` (serial or name). Paged. | Page of firewalls, by serial |
| POST | `/firewalls` | `inventory.manage` | Body: `devid`; optional `name`, `site_id`, `fortianalyzer_id` | `201` firewall with `metadata`. `409 conflict` on a duplicate serial. Audited. |
| GET | `/firewalls/{firewall_id}` | `inventory.read` | - | Firewall with `metadata` (object of key to value) |
| PATCH | `/firewalls/{firewall_id}` | `inventory.manage` | Body, all optional: `name`, `site_id`, `fortianalyzer_id`, `is_active` | Firewall with `metadata`. Audited. |
| PUT | `/firewalls/{firewall_id}/metadata/{key}` | `inventory.manage` | Path `key`: lower case, digits, `_`, max 64. Body: `value` (1 to 1024 characters) | Firewall with `metadata`. Audited (key only). |
| DELETE | `/firewalls/{firewall_id}/metadata/{key}` | `inventory.manage` | - | Firewall with `metadata`. `404` if the key is not set. Audited. |
| GET | `/admin/fortianalyzers` | `inventory.read` | - | Array of FortiAnalyzers, by `faz_id` |
| POST | `/admin/fortianalyzers` | `inventory.manage` | Body: `faz_id`, `name`; optional `site_id`, `source_cidr` (IPv4 must be /24 or narrower), `firmware_version` | `201` FortiAnalyzer. `409 conflict` on a duplicate `faz_id`. Audited. |
| PATCH | `/admin/fortianalyzers/{faz_pk}` | `inventory.manage` | Body, all optional: `name`, `site_id`, `source_cidr`, `firmware_version`, `is_active` | FortiAnalyzer. Audited. |

Site fields: `id`, `code`, `name`, `country`, `timezone`, `is_active`, `created_at`, `updated_at`.
Firewall fields: `id`, `devid`, `name`, `site_id`, `fortianalyzer_id`, `is_active`, `first_seen_at`, `last_seen_at`, `created_at`, `updated_at`.
FortiAnalyzer fields: `id`, `faz_id`, `name`, `site_id`, `source_cidr`, `firmware_version`, `is_active`, `last_seen_at`, `created_at`, `updated_at`.

A FortiAnalyzer registration is an inventory record only. It does not change the collector or the device. There is no delete endpoint for sites, firewalls or FortiAnalyzers; they are set inactive instead.

VERIFIED: `backend/tests/test_api.py::test_sites_firewalls_and_metadata`, `::test_fortianalyzer_source_must_be_a_narrow_valid_network`.

### 7.8 Reports (`api/records.py`, catalogue in `soc_backend/reports.py`)

| Method | Path | Permission | Main parameters | Returns |
|---|---|---|---|---|
| GET | `/reports` | `report.read` | Paged | Page of report records, newest first |
| GET | `/reports/types` | `report.read` | - | Array of `{key, title, period}` |
| POST | `/reports` | `report.manage` | Body: `report_type`, `format` (`pdf`, `csv`, `xlsx`); optional `parameters` | `202` report with status `queued`. The file is produced later by the report worker. Audited. |
| GET | `/reports/schedules` | `report.read` | - | Array of schedules, by name |
| POST | `/reports/schedules` | `report.manage` | Body: `name`, `report_type`, `format`, `cron_expression` (five numeric fields); optional `timezone` (default `UTC`), `parameters`, `enabled` | `201` schedule. `409 conflict` on a duplicate name. Audited. |
| PATCH | `/reports/schedules/{schedule_id}` | `report.manage` | Body, all optional: `cron_expression`, `timezone`, `parameters`, `enabled` | Schedule. Audited. Name, type and format cannot be changed. |
| DELETE | `/reports/schedules/{schedule_id}` | `report.manage` | - | `204`. Audited. |
| GET | `/reports/{report_id}` | `report.read` | - | Report record |
| GET | `/reports/{report_id}/download` | `report.read` | - | The file, with `Content-Disposition: attachment`. The checksum is verified first. Audited as `report.download`. |

Report fields: `id`, `report_type`, `format`, `status`, `parameters`, `schedule_id`, `error`, `completed_at`, `created_at`, `attempts`, `period_start`, `period_end`, `scheduled_for`, `size_bytes`, `sha256`, `downloadable`.
Schedule fields: `id`, `name`, `report_type`, `format`, `cron_expression`, `timezone`, `parameters`, `enabled`, `last_run_at`, `updated_at`.

Report types: `daily_soc`, `weekly_soc`, `monthly_soc`, `critical_incident`, `threat_trend`, `site_level`, `firewall_level`, `ai_investigation`.

`parameters` is either empty or `{"from": "YYYY-MM-DD", "to": "YYYY-MM-DD"}` (both, whole days, at most 92 days). Anything else is `422 invalid_report`.

Refusals: `POST /reports` answers `503 report_worker_not_configured` when `SOC_REPORTS_ENABLED` is off, and `429 too_many_reports` when 20 reports are waiting. Schedules can be created even when reports are off. Download answers `503 report_store_not_configured`, `409 report_not_ready`, `404 report_file_missing`, `503 report_store_unavailable` or `500 report_integrity`.

VERIFIED: `backend/tests/test_reports_api.py`, `backend/tests/test_api.py::test_report_schedules`. Download from a real S3 bucket: UNVERIFIED (tests use a local directory store).

### 7.9 Audit trail (`api/records.py`)

| Method | Path | Permission | Main parameters | Returns |
|---|---|---|---|---|
| GET | `/audit/events` | `audit.read` | Query: `action`, `actor_user_id`, `resource_type`, `resource_id`, `outcome` (`success`, `denied`, `failure`), `occurred_from`, `occurred_to`, `before_id`, `limit` (1 to 500, default 100) | `{items, next_before_id}`, newest first. Item: `id`, `occurred_at`, `actor_user_id`, `actor_label`, `action`, `resource_type`, `resource_id`, `outcome`, `ip`, `correlation_id`, `details` |

The audit trail is read-only through the API. There is no endpoint that changes or deletes an entry. Reading the audit trail is itself not audited.

VERIFIED: `backend/tests/test_api.py::test_audit_trail_api_filters_and_pages`.

### 7.10 Administration (`api/admin.py`, settings in `api/ui.py`)

| Method | Path | Permission | Main parameters | Returns |
|---|---|---|---|---|
| GET | `/admin/roles` | `admin.users` | - | Array of `{name, description, permissions}` |
| GET | `/admin/users` | `admin.users` | Query: `q` (email or name), `active`. Paged. | Page of users: `id`, `email`, `display_name`, `oidc_subject`, `is_active`, `last_login_at`, `created_at`, `roles` (array of `{role, source}`) |
| PATCH | `/admin/users/{user_id}` | `admin.users` | Body: `is_active` (boolean) | User. Disabling revokes all of the user's sessions at once. Audited. |
| POST | `/admin/users/{user_id}/roles` | `admin.users` | Body: `role` (role name) | User. The assignment has source `manual`. No change if already assigned. Audited. |
| DELETE | `/admin/users/{user_id}/roles/{role_name}` | `admin.users` | - | User. `404` if the user does not hold the role. Audited. |
| GET | `/admin/config` | `admin.config` | - | Array of `{key, value, description, version, updated_at}` |
| PUT | `/admin/config/{key}` | `admin.config` | Path `key`: starts with a lower-case letter; lower case, digits, `_`, `.`; 2 to 128 characters. Body: `value` (JSON object, under 16,000 characters); optional `description`; `version` (omit to create, current version to update) | Entry. `409 version_conflict` on a mismatch. Audited with key and version only, not the value. |
| GET | `/admin/settings` | `admin.config` | - | Read-only view of the settings this process runs with: `environment`, `public_base_url`, `identity_provider`, `event_search`, `archive`, `ai`, `session`, `managed_elsewhere`. No secrets. |

Extra rules: an administrator cannot disable their own account or remove their own `soc_admin` role (`409 self_lockout`), and the last active administrator cannot be disabled or lose the role (`409 last_admin`).

Notes:

- Users cannot be created or deleted through the API. A user appears at first login.
- A role that came from an identity-provider group can be removed here, but it returns at the user's next login if the group is still in the token.
- Roles and permissions themselves cannot be changed through the API.
- No code was found that reads `/admin/config` entries to change behaviour. They are stored and listed only.
- `/admin/settings` reports event search retention `7` and archive retention `90` as fixed numbers (`api/ui.py`, lines 193-194).

VERIFIED: `backend/tests/test_api.py::test_user_and_role_administration`, `::test_disabling_a_user_ends_their_sessions_at_once`, `::test_administrators_cannot_lock_everyone_out`, `::test_configuration_entries_are_versioned_and_values_stay_out_of_the_audit_trail`, `backend/tests/test_ui_api.py::test_effective_settings_are_admin_only_and_hold_no_secret`.

### 7.11 Health and system (`api/system.py`, `api/ui.py`)

| Method | Path | Permission | Main parameters | Returns |
|---|---|---|---|---|
| GET | `/health` | None (public) | - | `200 {"status": "ok"}` when the database is reachable **and** its schema revision is `0005`. Otherwise `503 {"status": "unavailable"}`. No details. Not rate limited, not in the access log. |
| GET | `/health/details` | `dashboard.read` | - | `version`, `database` (`ok`, `schema_revision`, `expected_schema_revision`, `latency_ms`), `identity_provider.configured`, `event_store` (`ok`, `detail`), `ai_investigation` (queue state), `report_worker` (heartbeat age, queue state), `stream_clients` |
| GET | `/health/pipeline` | `dashboard.read` | - | `generated_at`, `consumers` (per stream consumer: `shards`, `shards_ended`, `last_progress_at`, `oldest_event_arrival_at`, `lag_seconds`), `dead_letters_24h`, `notifications_24h`, `ai_investigations_24h`, `recent_failures` (at most 30) |
| GET | `/health/metrics` | `dashboard.read` | - | `{generated_at, period_seconds, metrics}`. Each metric: `key`, `group`, `label`, `unit`, `warn`, `crit`, `lower_is_worse`, `value`, `at`, `series`, `state`. Read from CloudWatch, cached 60 seconds. `503 metrics_not_configured` without `SOC_MONITORED_RESOURCES`. |
| GET | `/stream` | `incident.read` | Header `Last-Event-ID` | Server-sent events. See section 6. |

`ai_investigation.ok` is false when the feature is off or when a request has waited more than 30 minutes. `report_worker.ok` is false when the feature is off, the worker never reported, or its heartbeat is older than 20 minutes.

VERIFIED: `backend/tests/test_api.py::test_health_reports_database_outage_without_details`, `::test_health_detects_a_schema_that_does_not_match_the_code`, `backend/tests/test_ui_api.py::test_pipeline_health_reports_what_the_workers_recorded`, `backend/tests/test_reports_api.py` (heartbeat, metrics with a fake CloudWatch). `/health/metrics` against real CloudWatch: UNVERIFIED.

### 7.12 Interface helpers (`api/ui.py`)

| Method | Path | Permission | Main parameters | Returns |
|---|---|---|---|---|
| GET | `/users/assignable` | `incident.assign` | - | Array of active users who hold `soc_analyst` or `soc_lead`: `id`, `display_name`, `email`. At most 500. |
| GET | `/views` | `dashboard.read` | Query `page` | The caller's own saved views: `id`, `page`, `name`, `params`, `created_at`. At most 200. |
| POST | `/views` | `view.save` | Body: `page` (`events`, `incidents`, `detections`, `investigations`, `inventory`, `audit`), `name` (1 to 80), `params` (at most 30 entries; values are text, number, boolean or null) | `201` view. `409 conflict` on a duplicate name, `409 limit_reached` above 100 views. Not audited. |
| DELETE | `/views/{view_id}` | `view.save` | - | `204`. `404` if the view is not the caller's. Not audited. |

VERIFIED: `backend/tests/test_ui_api.py::test_saved_views_are_private_named_and_bounded`, `::test_assignable_users_are_active_analysts_and_leads_for_assigners_only`.

---

## 8. Not implemented

Checked against the generated route list. None of these exist in the API:

| Item | Status |
|---|---|
| API keys, bearer tokens, service-to-service authentication | NOT IMPLEMENTED |
| Creating or deleting users through the API | NOT IMPLEMENTED |
| Editing roles or permissions through the API | NOT IMPLEMENTED |
| Creating, editing or deleting detection rules through the API | NOT IMPLEMENTED |
| Deleting incidents, notes, decisions, event links, sites, firewalls, FortiAnalyzers, reports | NOT IMPLEMENTED |
| Search of the long-term log archive through the API | NOT IMPLEMENTED (event search covers the search store only, at most 7 days per query) |
| Live stream of log events | NOT IMPLEMENTED (the stream carries incident changes only) |
| Notification management endpoints | NOT IMPLEMENTED (notification records are visible only as counts in `/health/pipeline`) |
| Shared rate-limit store for several backend processes | NOT IMPLEMENTED |

---

## 9. Known issues found while writing this document

These come from reading the code. They are not fixed.

| # | Issue | Where |
|---|---|---|
| 1 | An open event stream does not re-check idle expiry. A session that passes its idle limit while a stream is open keeps receiving incident changes until the absolute limit, sign-out or a withdrawn permission ends it. Revocation, a disabled user and a removed role are re-checked only every 30 seconds, so the stream can outlive them by up to that long. | `backend/soc_backend/api/system.py` (`_still_allowed`, `stream`) |
| 2 | The stream capacity check and the counter increment are in different places, so a burst of connections can slightly exceed the cap. | `backend/soc_backend/api/system.py:135`, `:153` |
| 3 | `/admin/settings` reports retention as fixed numbers 7 and 90 and does not read the configured values. | `backend/soc_backend/api/ui.py:193-194` |
| 4 | When the interactive API docs and the OpenAPI document are switched on, they need no login. They are off by default. | `backend/soc_backend/config.py` (`docs_enabled`), `backend/soc_backend/main.py:53-56` |
| 5 | The expected schema revision is a constant in the code and must be changed by hand with every migration. | `backend/soc_backend/api/system.py:21` |
