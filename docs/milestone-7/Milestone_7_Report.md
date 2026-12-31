# Milestone 7 Report — Frontend

Status: **code complete and tested locally. Not deployed.** No AWS resource was created or changed. No FortiAnalyzer was touched. No container image was built (no Docker daemon in the authoring session).

Evidence labels: VERIFIED (run and observed here), NOT TESTED, NOT IMPLEMENTED, UNVERIFIED.

## 1. Implementation summary

| Area | What exists |
|---|---|
| Stack | React 19, TypeScript 6 (strict), Vite 8, Tailwind CSS 4, TanStack Query 5, TanStack Table 9, Recharts 3, React Router 8, lucide icons. Versions pinned in `frontend/package-lock.json`. |
| Design system | One token set (surfaces, ink, lines, accent, status colours) for light and dark mode; shared components in `frontend/src/components/` (buttons, fields, cards, badges, dialog, drawer, tabs, table, pagination, toasts, filter bar, time-range picker, saved views, chart cards). |
| Sign-in | No password form. The interface sends the browser to the API's OIDC login. Session cookie + CSRF header on every change. Signed-out and no-role users get the sign-in page and no data. |
| Permissions | Navigation, pages, buttons and forms follow the permissions returned by `/auth/me`. The API enforces the same rules; hiding a control is never the only check. |
| Real-time | Server-Sent Events from `/api/v1/stream`: incident lists, incident pages and the overview refresh without reloading; a toast announces new critical/high incidents. Events page has a 5-second live feed switch. |
| Charts | Every chart has a table view, a hover tooltip, a legend where there are two series, one axis. Palette checked with the dataviz validator for light and dark surfaces. |
| DEMO DATA | The API reports `demo_data` (env `SOC_DEMO_DATA`, default `false`); when true the header shows a **DEMO DATA** badge on every page. Demo records also carry "DEMO" in their names. No fixture is compiled into the interface. |
| Packaging | `frontend/Dockerfile` (build, then unprivileged nginx), `reverse-proxy/` (TLS, security headers, request limits, SSE pass-through), compose services `frontend` (UID 2008) and `reverse-proxy` (UID 2009, the only published UI port, bound to the host's private IP). |

### Pages

| # | Page | Implemented | Not available yet (shown as such in the interface, never filled with invented values) |
|---|---|---|---|
| 1 | SOC overview | Total / critical / high events (24h), open incidents, AI investigations (24h), active firewalls, ingestion volume, ingestion health, event timeline, security trend, severity distribution, top sites, top firewalls | — |
| 2 | Live security events | Feed (live switch), message search, time range, severity, category, firewall, source/destination IP and action filters, saved views, detail drawer with normalized fields and raw log | Searchable window is 7 days by design; older events stay in the S3 archive (no archive search UI) |
| 3 | Threat detection | Rules, trigger counts, incidents opened, false positives, precision from approved verdicts, last trigger, severity, rule definition and hash, recent detections with evidence and linked incident, enable/disable with confirmation (administrators; audited) | Rule editing in the browser: NOT IMPLEMENTED (rules are YAML in the repository). False-positive feedback is given as an incident verdict, not on the rule itself |
| 4 | Incident management | List with filters, sorting, pagination, saved views; create; detail with timeline, evidence, AI analysis, notes, assignment, status/severity, analyst verdicts with lead approval, audit history | — |
| 5 | AI investigation center | Queue / running / completed / failed tabs, model, duration, tokens, findings, evidence with validated/unvalidated marks, alternative explanations, missing evidence, confidence, accept/reject | Results only once the Milestone 6 runtime is deployed and enabled |
| 6 | Firewall and site inventory | Firewalls, sites, FortiAnalyzers; last-seen health; register and edit (administrators); warning for devices sending logs that are not registered | Firmware/model/HA details are not in FortiAnalyzer logs: not shown |
| 7 | Reports | Report types and formats, request form, schedules (create, pause, delete), list of generated reports | **Report generation and download: NOT IMPLEMENTED (Milestone 8).** The API refuses requests with 503 and the page says so |
| 8 | Audit trail | User, action, resource, time, result, IP, request id, previous/new state, recorded details; filters; load older; saved views | User-agent is stored but not displayed |
| 9 | Platform health | API, PostgreSQL + schema revision, identity provider, OpenSearch, AI runtime queue, stream workers and lag, dead letters, alert delivery, recent failures | **Collector, spool, events/second, Kinesis, Firehose, S3 delivery, SQS depth, EC2 CPU/memory/disk/network: listed as "No data"** — they need CloudWatch access (Milestone 8) |
| 10 | Administration | Users, role assignment, account enable/disable, role/permission matrix, versioned application settings, read-only system configuration (model, retention, alert destinations), links to rules, schedules, devices | Editing roles' permissions, the model, retention and alert recipients in the browser: NOT IMPLEMENTED on purpose — they are set by migrations / Terraform |

### Backend additions made for the interface

`backend/soc_backend/api/ui.py`: rule statistics, incident audit history, assignable users, pipeline health, effective settings (read-only), saved views (private per user; new permission `view.save` for analyst, lead, admin — **not** auditor). Migration `0004_saved_views`. Extra filters on events, detections and AI investigations; `event_count` on incidents; top sites/firewalls and severity breakdown on the dashboard; `demo_data` on `/auth/me`.

## 2. Files created / modified

Created: `frontend/` (application `src/`, unit tests `src/**/*.test.ts(x)`, browser tests `e2e/`, `Dockerfile`, `nginx.conf`, config), `reverse-proxy/` (`Dockerfile`, `nginx.conf`, `api_proxy.inc`), `backend/soc_backend/api/ui.py`, `backend/tests/test_ui_api.py`, `database/migrations/versions/0004_saved_views.py`, `scripts/dev/ui_stack.py`, `scripts/dev/run-local-proxy.sh`, `scripts/dev/run-ui-e2e.sh`, `docs/milestone-7/`.

Modified: `backend/soc_backend/` (`main.py`, `models.py`, `rbac.py`, `config.py`, `eventstore.py`, `api/auth.py`, `api/dashboard.py`, `api/events.py`, `api/incidents.py`, `api/records.py`, `api/system.py`), `backend/tests/test_api.py`, `backend/tests/test_schema.py`, `docker-compose.yml`, `Makefile`, `.gitignore`, `README.md`.

## 3. Tests performed and results

| Check | Result |
|---|---|
| `npm ci` from the lockfile, then typecheck (strict), ESLint, production build | PASS (VERIFIED) |
| Unit/component tests (Vitest, jsdom): API client (CSRF only on changes, error shape, 401 handling, network failure), permission-aware rendering, navigation by permission, table sorting/keyboard/pagination, time ranges, "no data" states | **18 passed** |
| Browser tests (Playwright, Chromium) against the **real API**, a local PostgreSQL, a local OpenSearch node and a dev-only OIDC provider, through the **shipped nginx configuration over TLS with the Content-Security-Policy enforced**: sign-in, no-role account, all ten pages without a failed request, analyst/auditor/admin permissions, event filter and raw log, incident create + note + live push to a second user, rule disable + audit entry, saved views, report refusal, role assignment, configuration entry, dark mode | **13 passed** (also 13 passed without the proxy) |
| Response headers through the proxy (HSTS, CSP, nosniff, frame denial, referrer policy; API responses keep the API's stricter CSP; `/api/docs` 404; non-GET to static paths 403) | VERIFIED with curl |
| Visual check of all pages, light and dark, 1440 px | Done; filter-bar and table wrapping defects found and fixed |
| Backend suite (real PostgreSQL, fake identity provider) | **144 passed** |
| Migration `0004`: upgrade, downgrade to 0003, upgrade, `alembic check` | PASS, no drift |
| Workers 132 passed / 1 skipped (pre-existing skip), detection rules 16 rules / 40 cases, collector 78, pipeline 14, AI 72 | PASS |
| Terraform `fmt -check`, `validate`, `terraform test` (mock provider) | PASS, 43 passed |
| `npm audit` (all dependencies) | 0 known vulnerabilities on the day of the run |
| Chart palette (dataviz validator) | Dark: all checks pass. Light: pass; orange and aqua carry a contrast warning, covered by legend, labels and the table view |

Defect found by the tests and fixed: a signed-out page re-requested `/auth/me` in a tight loop (about 340 requests per second). Fixed in `AuthContext.tsx` / `client.ts`; regression checks added to both test suites (now 1 request).

### NOT TESTED

- `docker build` of `frontend` and `reverse-proxy`, `docker compose config/up`. The nginx configurations were run directly with nginx 1.24 (differences listed in `scripts/dev/run-local-proxy.sh`: upstream names, Docker resolver line, `http2 on;`).
- A real identity provider. Sign-in was exercised against the dev-only provider.
- Real FortiAnalyzer data in any page. All data in the tests is DEMO DATA.
- Browsers other than Chromium; screen readers; widths below 1440 px were not systematically checked (the layout is responsive, mobile menu exists).
- Load: many concurrent users, very large tables, long-lived SSE connections through a corporate proxy.
- Accessibility audit (WCAG). Controls have labels and keyboard access; no formal audit was run.

## 4. Known limitations

1. Reports cannot be generated or downloaded (Milestone 8).
2. Platform health shows no CloudWatch-backed metrics (Milestone 8).
3. Table sorting is per loaded page; server-side sort order is fixed per endpoint.
4. The live events feed polls every 5 seconds; only incidents are pushed over SSE.
5. API types in `frontend/src/api/types.ts` are hand-written, not generated from the OpenAPI document; a backend field rename would not fail the frontend build.
6. Saved views exist for events, incidents, detections, investigations, inventory and audit; not for reports, health, administration.
7. Interface language: English only. Times are shown in the browser's time zone.
8. After migration `0004`, `database/roles.sql` must be re-run so `soc_api` can use `saved_views` (same procedure as every migration; see `docs/milestone-4/Backend_Configuration.md`).

## 5. Security findings

| # | Finding | State |
|---|---|---|
| 1 | Authorization is enforced by the API for every endpoint the interface calls; the unauthenticated/role matrix tests cover the new endpoints. Auditor stays read-only (cannot save views). | VERIFIED by tests |
| 2 | No secrets, keys or tokens in the bundle or repository. The session cookie is HttpOnly; the CSRF token lives in memory only. Nothing is stored in localStorage except the theme choice. | VERIFIED by review |
| 3 | No `dangerouslySetInnerHTML` (ESLint rule forbids it); log content and AI output render as text. | VERIFIED |
| 4 | CSP without inline scripts. `style-src-attr 'unsafe-inline'` is allowed because the charting library sets inline style attributes; inline `<style>` and remote styles stay blocked. | Accepted, documented |
| 5 | The proxy **sets** `X-Forwarded-For` (does not append), so a client cannot forge the address written to the audit trail. | VERIFIED by configuration; real-network check NOT TESTED |
| 6 | TLS certificate source for the UI is undecided. Nothing generates or assumes a certificate. | **OPEN DECISION** |
| 7 | `scripts/dev/ui_stack.py` runs an HTTP identity provider that signs anyone in. It binds to 127.0.0.1, refuses `SOC_ENVIRONMENT=prod`, refuses any database that is not local with "test" in its name, and is not part of any image. | By design, development only |
| 8 | Application settings (`/admin/config`) accept any JSON object. The editor warns not to store secrets; the audit trail records key and version, not the value. | Residual risk: operator discipline |
| 9 | Base images are not pinned by digest and not scanned. | To do before deployment (Milestone 9/10) |
| 10 | Host security group egress currently allows HTTPS inside the VPC and to S3 only; the API must reach the identity provider. Path to the IdP is not designed. | **OPEN** (carried from Milestone 4) |

## 6. Cost impact

No AWS resource added; no change to the estimate. Two small containers on the existing shared host (limits: 0.5 CPU / 128 MB and 1 CPU / 256 MB). Two ECR repositories (`frontend`, `reverse-proxy`) were already in the Milestone 1 Terraform; image storage is a few tens of MB each. A TLS certificate from an internal CA has no AWS cost; a private ACM CA would (not proposed).

## 7. Decisions needed from you

1. TLS certificate for the UI host name: internal CA, or another source? And the host name itself.
2. Identity provider details (issuer, client, groups-to-roles) and the network path from the host to it.
3. `ui_client_cidrs`: which corporate ranges may open the interface.

## 8. Next milestone

Milestone 8 — reports, monitoring and operations: report worker (PDF/CSV/Excel) and download endpoint, scheduled generation, CloudWatch dashboards and alarms, CloudWatch-backed platform health, runbooks.

## 9. Screenshots (DEMO DATA)

Captured from the local stack through the TLS proxy. Every record shown is synthetic: `screenshots/overview-demo-data.png`, `events-demo-data.png`, `incidents-demo-data.png`, `health-demo-data.png`.
