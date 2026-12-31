# Milestone 8 Report — Reporting and monitoring

Status: **code complete and tested locally. Not deployed.** No AWS resource was created or changed. No FortiAnalyzer was touched. No Terraform plan or apply was run against AWS. No container image was built (no Docker daemon in the authoring session). No budget or billing resource was created.

Evidence labels: VERIFIED (run and observed here), NOT TESTED, NOT IMPLEMENTED, UNVERIFIED.

## 1. Implementation summary

| Area | What exists |
|---|---|
| Report worker | `workers/soc_workers/reports/`: daily event statistics copied from OpenSearch into PostgreSQL (`event_daily_stats`), cron schedules with time zones, claim/retry (3 attempts, back-off, 20-minute reclaim), PDF / CSV / XLSX rendering, S3 storage with SHA-256, audit records, heartbeat |
| Report content (Part 13) | Event volume, security event categories, severity breakdown, top sites, top firewalls, critical incidents, high incidents, AI investigation summaries, incident resolution statistics, detection-rule statistics, ingestion health, archive health. Eight report types |
| Scheduling | EventBridge Scheduler → SQS tick queue → worker (`modules/report-scheduler`). Without a queue (dev) the worker uses an internal timer |
| API | `POST /reports` (real; 503 when not enabled, 422 invalid, 429 at 20 waiting), `GET /reports/types`, `GET /reports/{id}/download` (checksum re-verified, audited, `no-store`), schedule validation (type, parameters, time zone), `GET /health/metrics`, real `report_worker` status in `/health/details` |
| Interface | Reports page: request with optional dates, period column, auto-refresh while queued/running, download links, failure/retry text. Health page: report worker status; infrastructure metrics table (value, state, thresholds) from CloudWatch through the API |
| Health worker | `workers/soc_workers/health/`: 12 metrics to `SOC/Platform` (memory, root/data volume, API and interface reachability, sign-in failures, AI failures and queue age, report failures, abandoned alerts, stream lag, heartbeat). A value that cannot be measured is not published |
| Alerts (Part 12) | Already present from M5: critical/high alert, incident created, de-duplication, storm limit, escalation. Added: AI investigation completed/failed notices (de-duplicated per investigation, no model text in the message). Platform conditions (collector offline, ingestion failure, spool warning, archive delivery failure, service health) are CloudWatch alarms to a new operations SNS topic |
| Monitoring (Part 19) | `modules/monitoring`: 30 alarms and one dashboard covering every listed item — EC2 CPU/memory, EBS use, spool, ingestion rate, Kinesis incoming/throttling/lag, Firehose failures and freshness, OpenSearch health/storage, RDS CPU/storage/connections, SQS depth/age, AI failures, API availability, interface health, authentication failures |
| Budget (Part 15) | `aws_budgets_budget.monthly`, **count 0 unless `monthly_budget_limit_usd` is set**. No amount assumed |
| Runbooks (Part 19) | 13 runbooks in `docs/runbooks/` with real alarm names, commands checked against this repository; placeholders for contacts; FortiAnalyzer-side steps UNVERIFIED |
| Database | Migration `0005`; roles `soc_report` and `soc_health` with least-privilege grants in `database/roles.sql` |

## 2. Files created / modified

**Created**
- `database/migrations/versions/0005_reports_worker.py`
- `backend/soc_backend/{reports,reportstore,platform_metrics}.py`, `backend/tests/test_reports_api.py`
- `workers/soc_workers/reports/{__init__,stats,schedule,build,render,worker}.py`, `workers/soc_workers/health/{__init__,worker}.py`
- `workers/tests/{test_reports,test_health_and_ai_alerts}.py`
- `infrastructure/terraform/modules/{monitoring,report-scheduler}/{main,variables,outputs}.tf`
- `infrastructure/terraform/environments/prod/tests/monitoring.tftest.hcl`
- `docs/runbooks/README.md`, `docs/runbooks/01_…13_*.md`
- `docs/milestone-8/{Milestone_8_Report,Reporting_and_Monitoring_Operations}.md`, `docs/milestone-8/screenshots/*-demo-data.png`

**Modified**
- Backend: `models.py`, `config.py`, `main.py`, `api/system.py`, `api/records.py`, tests (`conftest.py`, `test_api.py`, `test_authz.py`, `test_schema.py`)
- Workers: `alerts.py`, `detection/worker.py`, `pyproject.toml` (croniter, openpyxl, reportlab), `Dockerfile` (comment)
- `database/roles.sql`
- Terraform: `modules/sns/*`, `environments/prod/{main,variables,outputs}.tf`, tests `streaming`, `search`, `database`
- `docker-compose.yml` (services `report-worker`, `health-worker`; backend and detection-worker settings), `Makefile`
- Frontend: `src/pages/{Reports,Health}.tsx`, `src/api/types.ts`, `src/lib/{format.ts,lib.test.ts}`, `e2e/soc.spec.ts`
- `scripts/dev/ui_stack.py` (real report worker in-process; DEMO metrics source)
- `docs/milestone-5/Detection_Operations.md` (corrected SQL example), `README.md`

## 3. Tests performed and results

| Suite | Result | Evidence |
|---|---|---|
| Backend (`pytest`, real PostgreSQL, fake IdP) | **155 passed** | VERIFIED |
| Workers (real PostgreSQL, local OpenSearch 3.9.0, emulated Kinesis/SNS/S3/SQS/CloudWatch) | **159 passed, 1 skipped** (secure-OpenSearch variant, node not started in that mode) | VERIFIED |
| — of which reports | 20, incl. statistics against real OpenSearch, PDF/XLSX/CSV parsed back, retry/reclaim, workers running as DB roles `soc_report` / `soc_health` | VERIFIED |
| Collector | 78 passed | VERIFIED |
| Pipeline | 14 passed | VERIFIED |
| AI | 72 passed (FAKE model) | VERIFIED |
| Detection rules self-test | 16 rules, 40 cases, 0 failures | VERIFIED |
| `alembic check` at head `0005` | no drift | VERIFIED |
| Terraform `fmt -check`, `validate`, `test` (mocked provider) | **51 passed, 0 failed** | VERIFIED (offline only) |
| Frontend typecheck, lint, unit | 19 passed | VERIFIED |
| Frontend production build | ok | VERIFIED |
| Browser end-to-end through the shipped nginx config over TLS | **15 passed** — a lead requests a report, the real worker produces it, it downloads and contains the expected sections; auditor can download but not request; health metrics show warning / no data / not configured | VERIFIED (DEMO DATA) |
| Visual check of Reports, Health and a generated PDF | done; two defects found and fixed (duplicated PDF header row, clipped download column) | VERIFIED |

No test was skipped silently; the one skip is named above.

**NOT TESTED:** image build and `docker compose up`; anything in AWS (EventBridge Scheduler, SQS delivery, S3/KMS writes, alarm evaluation, SNS delivery, IAM policies in effect, RDS IAM auth for the two new roles); reports on real FortiAnalyzer data; report size and render time at production volume; CloudWatch `GetMetricData` against real metrics (the health page was exercised with a labelled DEMO stand-in).

## 4. Known limitations

| # | Limitation |
|---|---|
| 1 | Event statistics exist only for days the worker copied while they were inside the 7-day OpenSearch window. Earlier days show "no statistics". Rebuilding from the S3 archive through Athena is NOT IMPLEMENTED |
| 2 | Severity in reports is the FortiGate log `level`; the mapping from real FortiAnalyzer 7.6.9 forwarded logs remains UNVERIFIED (no sample logs yet) |
| 3 | Alarm thresholds are starting values, not tuned |
| 4 | No alarm for: per-FortiAnalyzer silence, EC2 status check, Direct Connect, AWS API access-denied activity |
| 5 | PDF tables are cut at 300 rows per section (stated in the file); CSV/XLSX carry all rows |
| 6 | Reports are downloaded through the API only; e-mail delivery of report files is NOT IMPLEMENTED (no mail credentials invented) |
| 7 | Operations and alert topics have no subscribers until recipients are supplied |
| 8 | Runbooks: contacts, compose directory, backup of `/etc/soc`, RDS restore path, S3→stream replay and host isolation are gaps listed in `docs/runbooks/README.md`; none has been exercised |
| 9 | `make pipeline-test` / `make ai-test` call `python` from `PATH`; they need the matching virtualenv activated |

## 5. Security findings

| Finding | Handling |
|---|---|
| Report files hold incident data | Private KMS-encrypted bucket; download only through the API with `report.read`; every request, generation and download audited; `Cache-Control: no-store` |
| Tampered or swapped file | SHA-256 stored at creation and re-checked on download (500 `report_integrity`) |
| Spreadsheet formula injection from log fields | Cells starting with `= + - @` are neutralised; XLSX cells forced to text |
| Request flooding | 20 waiting reports maximum (429); date range capped at 92 days |
| Path traversal in the dev file store | Keys escaping the root are refused (tested) |
| Least privilege | `soc_report`: read-only on operational tables, write only to statistics, report rows, audit, heartbeat. `soc_health`: read counts, write heartbeat. Separate IAM roles; the backend gets `s3:GetObject` on the reports bucket and `cloudwatch:GetMetricData` only |
| Alarm messages | Carry resource names and thresholds, no log content; operations topic encrypted with a KMS key usable by CloudWatch |
| AI notices | Contain status and incident reference only, never model free text |
| Open | No secrets added to the repository. Dependency scan and image scan belong to Milestone 9 |

## 6. Cost impact

No resource created; nothing spent. If applied, this milestone adds (quantities from the code, **prices not stated — to be taken from the AWS Pricing Calculator for ap-south-1; UNVERIFIED until then**):

| Item | Quantity |
|---|---|
| CloudWatch standard alarms | 30 |
| CloudWatch dashboard | 1 |
| Custom metrics | about 12 in `SOC/Platform` + 7 in `SOC/Reports`, 1-minute publish |
| `GetMetricData` | one call of 27 metrics at most once per 60 s while a Health page is open |
| EventBridge Scheduler invocations | 8,640 / month at 5 minutes |
| SQS queue, SNS topic, KMS key | 1 each |
| S3 reports bucket | small files (the demo PDF is 7 KB), 365-day expiry |
| Host | two more containers on the existing EC2 instance |
| AWS Budgets | none unless enabled |

The earlier rough monthly estimate is still **not** an approved budget.

## 7. Decisions needed

| Decision | Default in code |
|---|---|
| Operations alarm recipients (`operations_subscriptions`) | none |
| Monthly budget amount and recipients | no budget |
| Report retention | 365 days |
| Report time zone | Asia/Kolkata |
| Alarm thresholds | see module defaults |
| Earlier open items (TLS certificate, IdP, model, FortiAnalyzer sources, sample logs, sizing) | unchanged |

## 8. Next milestone

Milestone 9 — hardening and testing: dependency and image scanning, load test of collector and report worker at the 60 GB/day rate, failure injection per runbook, authorization review, backup/restore definition, closing the runbook gaps above.
