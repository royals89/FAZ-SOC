# Reporting and monitoring — operations

Status: code written and tested locally. **Nothing here is deployed.** Every AWS step below needs approval first (Part 23).

## 1. What runs where

| Piece | Where | Purpose |
|---|---|---|
| `report-worker` (Compose profile `reports`, UID 2006, port 9106) | shared host | Copies daily event counts from OpenSearch to PostgreSQL, queues scheduled reports, renders PDF / CSV / XLSX, stores them in S3 |
| `health-worker` (UID 2007, port 9107) | shared host | Publishes host memory, disk, API / interface reachability, sign-in failures, AI and report failures, stream lag to CloudWatch namespace `SOC/Platform` every 60 s |
| EventBridge Scheduler → SQS tick queue | AWS | Wakes the report worker every `report_tick_minutes` (default 5) |
| Reports bucket | AWS S3 | KMS-encrypted, versioned, no public access; files expire after `report_retention_days` (default 365) |
| Operations SNS topic | AWS | Receives every platform alarm (separate from the analyst alert topic) |
| 30 CloudWatch alarms + dashboard `soc-<env>-platform` | AWS | `infrastructure/terraform/modules/monitoring` |
| Monthly budget | AWS Budgets | **Not created** unless `monthly_budget_limit_usd` is set |

## 2. Order of deployment (after approval)

1. `terraform plan` → review → `terraform apply` (creates bucket, queue, schedule, roles, ops topic, alarms, dashboard).
2. Run the migration (`0005`), then **re-run `database/roles.sql`** as the migrator: it creates `soc_report` and `soc_health` and their grants.
3. On the host:
   ```bash
   sudo install -d -m 0755 /etc/soc/health-probe /var/lib/soc/appdata/health-probe
   ```
   The credential broker must also write `/run/soc/creds/report-worker` and `/run/soc/creds/health-worker` (same mechanism as the other workers).
4. Host environment (values from `terraform output`):

   | Variable | Source | Used by |
   |---|---|---|
   | `SOC_REPORT_BUCKET` | `report_bucket` | report-worker, backend |
   | `SOC_REPORT_QUEUE_URL` | `report_queue_url` | report-worker |
   | `SOC_REPORTS_ENABLED=true` | — | backend (without it `POST /reports` answers 503) |
   | `SOC_MONITORED_RESOURCES` | `monitored_resources_json` | backend (Health page metrics) |
   | `SOC_REPORT_TIMEZONE` | default `Asia/Kolkata` | report-worker (report day boundaries) |
   | `SOC_ESCALATE_CRITICAL_MINUTES` / `SOC_ESCALATE_HIGH_MINUTES` | defaults 15 / 60 | detection-worker |
   | `SOC_AI_NOTIFY` | default `completed,failed` | detection-worker (AI outcome notices on the alert topic) |

5. Start:
   ```bash
   docker compose up -d health-worker backend
   ```
   ```bash
   docker compose --profile reports up -d report-worker
   ```

## 3. Verify

| Check | Expected |
|---|---|
| Health page → Report worker | "Running", heartbeat younger than 20 min |
| Health page → Infrastructure metrics | Values with a state; "No data" or "Not configured" where nothing is measured |
| Reports page → Generate daily CSV | "Completed" within a tick; file downloads; audit trail shows `report.request`, `report.generate`, `report.download` |
| `aws cloudwatch describe-alarms --alarm-name-prefix soc-prod-` | 30 alarms; `INSUFFICIENT_DATA` until metrics arrive |
| Test delivery | `aws cloudwatch set-alarm-state --alarm-name soc-prod-api-unavailable --state-value ALARM --state-reason "delivery test"` → message at each `operations_subscriptions` endpoint (state resets on the next evaluation) |

All rows above are NOT TESTED against AWS.

## 4. Rollback

```bash
docker compose stop report-worker health-worker
```
Set `SOC_REPORTS_ENABLED=false` and unset `SOC_MONITORED_RESOURCES`, then `docker compose up -d backend`. The interface returns to "not enabled" / "not connected". Set `report_scheduler_enabled = false` to stop ticks without deleting anything. Migration `0005` has a downgrade; it drops daily statistics and report metadata columns (report files in S3 are not touched).

## 5. Reports

| Type | Default period | Schedule example (cron, in the schedule's time zone) |
|---|---|---|
| `daily_soc` | yesterday | `0 7 * * *` |
| `weekly_soc` | previous 7 whole days | `0 7 * * 1` |
| `monthly_soc` | previous calendar month | `0 7 1 * *` |
| `critical_incident`, `ai_investigation` | previous 7 days | |
| `threat_trend`, `site_level`, `firewall_level` | previous 30 days | |

- On demand: optional `from` / `to` dates, at most 92 days.
- **Event counts come from daily statistics.** OpenSearch keeps 7 days, so the worker copies each completed day into `event_daily_stats` while it is still searchable. Days before the worker first ran have no statistics; the report says "no statistics" for those days and never estimates.
- Failures: 3 attempts with back-off, then `failed` with the error shown. A worker that dies mid-report is picked up again after 20 minutes. A missed schedule produces only the latest missed run.
- Each file has a SHA-256 recorded at creation; the API re-checks it on download and refuses a mismatch.
- CSV/XLSX cells that start with `= + - @` are neutralised (formula injection).
- "Archive health" needs `SOC_FIREHOSE_STREAM`; without it the section reads "Not available".

## 6. Alarms (names are `soc-<env>-<key>`)

| Area | Keys |
|---|---|
| Host | `host-cpu-high`, `host-memory-high`, `host-root-disk-high`, `host-data-disk-high`, `health-worker-silent` |
| Collector / ingestion | `collector-offline`, `collector-spool-warning` (50 %), `collector-spool-critical` (80 %), `collector-dead-letters`, `ingestion-stopped` |
| Kinesis | `kinesis-write-throttled`, `kinesis-read-throttled`, `kinesis-consumer-lag`, `worker-lag` |
| Archive | `archive-delivery-failed`, `archive-delivery-delayed` |
| OpenSearch | `search-cluster-red`, `search-cluster-yellow`, `search-storage-low`, `search-writes-blocked` |
| RDS | `db-cpu-high`, `db-storage-low`, `db-connections-high` |
| AI | `ai-queue-depth`, `ai-investigation-failures` (plus the two queue alarms from Milestone 6) |
| Application | `api-unavailable`, `frontend-unavailable`, `authentication-failures`, `alert-delivery-abandoned`, `report-failures` |

Thresholds are **starting values, not tuned against real load**. Change them with `alarm_threshold_overrides`, e.g. `{ cpu_percent = 90 }`. Keys and defaults: `infrastructure/terraform/modules/monitoring/variables.tf`.

Analyst-facing notifications (critical/high alert, incident created, escalation, AI investigation completed/failed) use the alert topics from Milestone 5, with de-duplication, a storm limit and escalation as described in `docs/milestone-5/Detection_Operations.md`. Platform alarms use the operations topic.

Not covered by an alarm (NOT IMPLEMENTED): per-FortiAnalyzer silence, EC2 status check, Direct Connect state, AWS API access-denied activity.

## 7. Budget

`aws_budgets_budget.monthly` is created only when `monthly_budget_limit_usd` is a number. No amount is assumed. Notifications: 80 % and 100 % actual, 100 % forecast, to `budget_notification_emails`. A tag filter needs the cost allocation tag activated in Billing first.

## 8. Runbooks

`docs/runbooks/` — 13 runbooks (collector failure … security compromise). Read `docs/runbooks/README.md` first: contacts and several host facts are placeholders, and FortiAnalyzer-side steps are UNVERIFIED.
