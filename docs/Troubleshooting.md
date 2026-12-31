# Troubleshooting

**Status: nothing is deployed.** This guide is written from the code, `docker-compose.yml` and the runbooks in this repository. No step has been run on a deployed system (NOT TESTED). Alarm names exist only after Terraform is applied (NOT APPLIED).

Start from the symptom. Each section says how to confirm it, the likely causes, the commands to run, and the runbook to continue with. The runbooks in [`docs/runbooks/`](runbooks/README.md) hold the full procedures. Alarms are listed in the [Monitoring runbook](Monitoring_Runbook.md). Loss scenarios are in [Disaster recovery](Disaster_Recovery.md).

## Before you start

- Run `docker compose` commands on the host, in `/opt/soc`. `deployment/host/install-host.sh` installs `docker-compose.yml` there, and Compose reads its settings from `/opt/soc/.env` (template `deployment/compose/soc.env.example`).
- Open a shell on the host with Session Manager (NOT TESTED against AWS).
- SQL in this guide is read-only. Run it as the break-glass database user described in [`docs/runbooks/README.md`](runbooks/README.md). `psql` is not installed on the host by the bootstrap.
- `python -m soc_pipeline.verify` and `python -m soc_pipeline.replay` are **not in any container image**. Run them from a checkout of this repository with the `pipeline` package installed, using an identity that can read the archive bucket.
- Any change to Terraform, IAM, security groups, endpoints or stored state **REQUIRES APPROVAL** as marked. Never change Direct Connect, routing or FortiAnalyzer settings from here.

Commands used in almost every section:

```bash
docker compose ps
```

```bash
docker compose logs --since 30m <service>
```

Health and metrics ports: `collector` 9101, `kinesis-publisher` 9102, `detection-worker` 9103, `opensearch-indexer` 9104, `ai-worker` 9105, `report-worker` 9106, `health-worker` 9107, `backend` 8000.

## Symptom index

| # | Symptom | Section |
|---|---|---|
| 1 | No logs arriving | [1](#1-no-logs-arriving) |
| 2 | Logs arriving but not searchable | [2](#2-logs-arriving-but-not-searchable) |
| 3 | No detections or incidents | [3](#3-no-detections-or-incidents) |
| 4 | Alerts not delivered | [4](#4-alerts-not-delivered) |
| 5 | AI investigations stuck or failing | [5](#5-ai-investigations-stuck-or-failing) |
| 6 | UI login fails | [6](#6-ui-login-fails) |
| 7 | UI shows errors, 502 or 503 | [7](#7-ui-shows-errors-502-or-503) |
| 8 | Reports not generated | [8](#8-reports-not-generated) |
| 9 | Disk filling | [9](#9-disk-filling) |
| 10 | A container keeps restarting | [10](#10-a-container-keeps-restarting) |
| 11 | Database login failures after token expiry | [11](#11-database-login-failures-after-token-expiry) |
| 12 | Migration or schema mismatch | [12](#12-migration-or-schema-mismatch) |
| — | Error codes and log messages | [13](#13-error-codes-and-log-messages) |

---

## 1. No logs arriving

Alarms: `soc-prod-collector-offline`, `soc-prod-ingestion-stopped`.

### Confirm

Work from left to right and stop at the first stage that fails.

1. Container state:

```bash
docker compose ps collector kinesis-publisher
```

2. Is FortiAnalyzer connected and sending? Receiver metrics:

```bash
docker compose exec collector python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9101/metrics').read().decode())"
```

Read `received_events_per_sec`, `active_connections`, `faz_sources.<faz id>.connections`, `rejected_connections_total`, `spool.blocked`.

3. Is the publisher delivering? Publisher metrics:

```bash
docker compose exec kinesis-publisher python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9102/metrics').read().decode())"
```

Read `delivery_status`, `last_error`, `consecutive_failures`, `throttled_records_total`, `queue_depth_bytes`.

4. Spool state:

```bash
docker compose exec kinesis-publisher python -m soc_collector.replay status
```

5. Receiver log:

```bash
docker compose logs --since 30m collector
```

### Likely causes

| What you see | Likely cause | Continue with |
|---|---|---|
| `connections` is 0 for every FortiAnalyzer, `spool.blocked` is false | Network path down, or FortiAnalyzer not forwarding | [04 Direct Connect outage](runbooks/04_Direct_Connect_Outage.md) |
| Only one FortiAnalyzer is silent | That FortiAnalyzer, not the network | `<FortiAnalyzer administrator>` |
| `rejected_connections_total` rising, log `rejected connection from unregistered source <ip>` | Source address is not in `SOC_FAZ_SOURCES` | [04](runbooks/04_Direct_Connect_Outage.md) Diagnose step 6 |
| Log `rejected connection from <ip>: connection limit <n> reached` | Too many open connections | [01](runbooks/01_Collector_Failure.md) |
| `collector` exits at start with `TLS is not configured (SOC_TLS_CERT/SOC_TLS_KEY) ...` | Certificate or key missing under `/etc/soc/tls` | [01](runbooks/01_Collector_Failure.md) |
| `collector` unhealthy, status `spool full: intake blocked` | Spool at its hard limit | [05 Spool recovery](runbooks/05_Spool_Recovery.md) |
| `delivery_status` is `retrying`, `blocked` or `error` | Publisher cannot write to Kinesis: credentials, endpoint, throttling or a service event | [01](runbooks/01_Collector_Failure.md), then [03 AWS outage](runbooks/03_AWS_Outage.md) |
| Credential file old or missing | Credential broker not running | Section [11](#11-database-login-failures-after-token-expiry) |
| Nothing answers, Session Manager fails | Host down | [11 EC2 rebuild](runbooks/11_EC2_Rebuild.md) |
| Stage not identified | — | [02 Log ingestion interruption](runbooks/02_Log_Ingestion_Interruption.md) |

Restart only the container that failed:

```bash
docker compose restart collector
```

```bash
docker compose restart kinesis-publisher
```

Do not delete files under `/var/lib/soc/spool`. Pending segments are the only copy of those events.

---

## 2. Logs arriving but not searchable

Alarms: `soc-prod-worker-lag`, `soc-prod-search-cluster-red`, `soc-prod-search-cluster-yellow`, `soc-prod-search-storage-low`, `soc-prod-search-writes-blocked`.

### Confirm

1. The interface shows event search as not available, or the API answers `503 event_store_unavailable` or `503 event_store_not_configured`.
2. `GET /api/v1/health/details` (signed in, permission `dashboard.read`) shows `event_store.ok: false`.
3. Indexer state:

```bash
docker compose ps opensearch-indexer
```

4. Indexer metrics:

```bash
docker compose exec opensearch-indexer python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9104/metrics').read().decode())"
```

Read `indexed`, `lag_ms`, `handler_failures`, `item_retries`, `rejected`, `dead_letters`.

5. Indexer log:

```bash
docker compose logs --since 30m opensearch-indexer
```

6. Documents the indexer could not store:

```sql
SELECT consumer, reason, count(*) FROM pipeline_dead_letters WHERE consumer = 'indexer' GROUP BY 1, 2;
```

### Likely causes

| What you see | Likely cause | Continue with |
|---|---|---|
| `503 event_store_not_configured` | `SOC_OPENSEARCH_ENDPOINT` is empty on the backend | [08](runbooks/08_OpenSearch_Recovery.md) Fix step 6 |
| Indexer exits with `configuration error: SOC_OPENSEARCH_ENDPOINT is required` | Same variable empty for the indexer | [08](runbooks/08_OpenSearch_Recovery.md) |
| Indexer exits with `index template 'soc-events' is missing; run soc_workers.indexer.setup` | Set-up job not run, or the domain was re-created | [08](runbooks/08_OpenSearch_Recovery.md) Fix step 3 |
| `403` in the indexer log | Role mapping missing in OpenSearch | [08](runbooks/08_OpenSearch_Recovery.md) Fix step 3 |
| `item_retries` high and `lag_ms` growing | Domain overloaded | [08](runbooks/08_OpenSearch_Recovery.md) Fix steps 5 and 7 |
| `indexed` rising, `lag_ms` large but falling | Indexer is catching up after a stop | Wait. [06](runbooks/06_Kinesis_Replay.md) section A |
| Search works but shows nothing older than a point | Index lost, or indexer was down longer than the stream retention | [06](runbooks/06_Kinesis_Replay.md) sections B and E |
| Archive is also empty | Not a search problem | Section [1](#1-no-logs-arriving), then [07](runbooks/07_S3_Delivery_Failure.md) |

Restart the indexer. It continues after its saved position:

```bash
docker compose restart opensearch-indexer
```

Run the set-up job again. It is safe to repeat, but it changes configuration inside the domain; agree it with `<platform engineer>`:

```bash
docker compose --profile setup run --rm opensearch-setup --security
```

Check that the archive has the events (run from a workstation, see "Before you start"):

```bash
python -m soc_pipeline.verify --bucket <raw-archive-bucket> --start <start-utc-iso8601> --end <end-utc-iso8601> --json report.json
```

Exit code 0 means no problem found, 1 means a problem was found, 2 means bad arguments.

---

## 3. No detections or incidents

There is no alarm for "no detections". `soc-prod-worker-lag` fires when the detection worker is behind.

### Confirm

1. Worker state:

```bash
docker compose ps detection-worker
```

2. Worker metrics:

```bash
docker compose exec detection-worker python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9103/metrics').read().decode())"
```

Read `mode`, `events`, `results`, `duplicates`, `incidents_created`, `incidents_joined`, `lag_ms`, `handler_failures`, `dead_letters`.

3. Worker log:

```bash
docker compose logs --since 1h detection-worker
```

4. Detections per rule in the last day:

```sql
SELECT r.rule_key, count(*) FROM detection_results d
  JOIN detection_rule_versions v ON v.id = d.rule_version_id
  JOIN detection_rules r ON r.id = v.rule_id
 WHERE d.created_at > now() - interval '24 hours' GROUP BY 1 ORDER BY 2 DESC;
```

### Likely causes

| What you see | Likely cause | Continue with |
|---|---|---|
| `mode` is `observe`; `results` rising, `incidents_created` is 0 | By design. `SOC_DETECTION_MODE` defaults to `observe`: detections are recorded, incidents and alerts are not created | Set `enforce` only on the decision of `<on-call SOC lead>`, then recreate the worker |
| `events` not rising | Nothing reaches the stream, or the worker is not reading | Section [1](#1-no-logs-arriving); [02](runbooks/02_Log_Ingestion_Interruption.md) |
| `events` rising, `results` is 0 | No rule matched, or the rules are disabled | Threat detection page in the interface; rule changes are in the audit trail |
| Log `rules in the database without a rule file (not evaluated): ...` | A rule exists in the database but its file is not in the image | `<platform engineer>` |
| Worker exits at start with a rule error | An invalid rule file stops the start | `<platform engineer>`; roll back `SOC_IMAGE_TAG` |
| Log `handler failed for shard <id>; will retry from the checkpoint` | Database unreachable | [10 RDS recovery](runbooks/10_RDS_Recovery.md) |
| Worker exits with `another 'detection' consumer is already running for <stream>` | A second copy was started | Stop the extra copy |
| Worker exits with `... the stream appears to have been re-created` | Saved positions do not match the stream | [06](runbooks/06_Kinesis_Replay.md) section D |
| `lag_ms` large | Worker is behind | [06](runbooks/06_Kinesis_Replay.md) section A |

Restart the worker:

```bash
docker compose restart detection-worker
```

After a restart the worker re-reads the previous hour to rebuild its counters. Detections found in that re-read are not reported again.

Recreate the worker after a change to the host environment:

```bash
docker compose up -d detection-worker
```

---

## 4. Alerts not delivered

Alarm: `soc-prod-alert-delivery-abandoned`. There is no alarm on suppressed alerts (NOT IMPLEMENTED).

### Confirm

1. Worker metrics (same command as section 3). Read `mode`, `alerts_queued`, `alerts_suppressed`, `alerts_sent`, `alerts_failed_attempts`, `alerts_abandoned`, `escalations_queued`.

2. Alert records by state:

```sql
SELECT status, event_type, count(*) FROM notification_records GROUP BY 1, 2;
```

3. Alerts that were not delivered, with the reason:

```sql
SELECT created_at, event_type, status, attempts, error, subject FROM notification_records
 WHERE status IN ('failed', 'suppressed') ORDER BY created_at DESC LIMIT 50;
```

4. Who is subscribed (NOT TESTED against AWS):

```bash
aws sns list-subscriptions-by-topic --topic-arn <alert-topic-arn>
```

### Likely causes

| What you see | Likely cause |
|---|---|
| `mode` is `observe` | No incidents or alerts are created, by design |
| Status `suppressed`, error `no alert topic configured` | `SOC_ALERT_TOPIC_ARN` is empty |
| Status `suppressed`, error starts `alert storm` | More than `SOC_ALERT_MAX_PER_10MIN` (default 30) alerts in 10 minutes |
| Incident severity below `SOC_ALERT_MIN_SEVERITY` (default `high`) | No alert is created for it, by design |
| Status `failed`; log `alert <key> abandoned after 8 attempts: <error>` | SNS publish failed 8 times: permission, KMS, endpoint or a service event |
| Status `sent`, nobody received it | No subscription, or an unconfirmed one. `alert_subscriptions` is a Terraform variable: **REQUIRES APPROVAL** from the AWS account owner |
| `detection-worker` is down | Alerts and escalations are sent by that container. Pending alerts are sent after it restarts |
| Database down | The alert queue is a database table. See [10](runbooks/10_RDS_Recovery.md) |

Alerts in status `failed` or `suppressed` are never sent by the platform. Give the list to `<on-call SOC lead>`. Do not edit `notification_records` by hand.

Continue with [12 Incident escalation](runbooks/12_Incident_Escalation.md).

---

## 5. AI investigations stuck or failing

Alarms: `soc-prod-ai-queue-depth`, `soc-prod-ai-investigation-failures`, `soc-prod-ai-investigations-backlog-age`, `soc-prod-ai-investigations-dlq-not-empty`.

Detection, incidents and alerts never wait for AI. This symptom does not affect them.

### Confirm

1. `GET /api/v1/health/details`, field `ai_investigation`. `ok` is false when AI is not enabled or a request has waited over 30 minutes.

2. Worker state. The worker runs only with the Compose profile `ai`:

```bash
docker compose --profile ai ps ai-worker
```

3. Worker log:

```bash
docker compose logs --since 30m ai-worker
```

4. Worker metrics:

```bash
docker compose exec ai-worker python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9105/metrics').read().decode())"
```

Read `ai_queue_backlog`, `ai_completed`, `ai_failed`, `ai_timed_out`, `ai_retries`, `ai_enqueue_failures`, `ai_receive_errors`, `ai_bad_messages`, `ai_abandoned`.

5. Recent failures with their reason:

```sql
SELECT id, incident_id, status, attempts, error, created_at FROM ai_investigations
 WHERE status IN ('failed', 'timed_out') ORDER BY created_at DESC LIMIT 20;
```

### Likely causes

| What you see | Likely cause | Fix in [09](runbooks/09_AI_Service_Failure.md) |
|---|---|---|
| API answers `503 ai_not_configured` | `SOC_AI_ENABLED` is not `true` on the backend | Fix step 7 (reverse of it) |
| API answers `429 ai_daily_limit_reached` | `SOC_AI_DAILY_LIMIT` (default 200) used up for the UTC day | Wait, or change the limit |
| Requests stay `queued`, worker not running | `ai-worker` was never started (profile `ai`) or is down | Fix step 1 |
| Worker exits with `configuration error: SOC_AI_QUEUE_URL is required` or `... SOC_AI_RUNTIME_ARN is required` | Setting missing | Fix step 3 |
| Worker unhealthy: `the queue has not been read successfully`; log `queue receive failed` | SQS unreachable or credentials stale | Fix step 2 |
| Log `could not queue investigation <id>; it stays pending and is retried` | SQS send failed. The request is not lost | Fix step 2 |
| Status `timed_out` | Runtime or model did not answer within `SOC_AI_INVOKE_TIMEOUT_SECONDS` (default 300). Retried once | Fix step 5 |
| Status `failed` at once, no retry | Access denied, or wrong runtime ARN or qualifier | Fix steps 3 and 5 |
| Log `unreadable queue message <id>; leaving it for the dead-letter queue` | Invalid message on the queue | Fix step 6 |
| Result lists missing evidence | OpenSearch is down; the search tools returned an error | [08](runbooks/08_OpenSearch_Recovery.md) |

Start or recreate the worker:

```bash
docker compose --profile ai up -d ai-worker
```

Switch AI off cleanly if it cannot be fixed soon:

```bash
docker compose --profile ai stop ai-worker
```

Then set `SOC_AI_ENABLED=false` in the host environment and recreate the backend:

```bash
docker compose up -d backend
```

Continue with [09 AI service failure](runbooks/09_AI_Service_Failure.md).

---

## 6. UI login fails

Alarm: `soc-prod-authentication-failures` fires on many failures. A single user who cannot sign in raises no alarm.

Sign-in goes: browser → reverse proxy → `GET /api/v1/auth/login` → identity provider → `GET /api/v1/auth/callback` → session cookie.

### Confirm

1. Is the API up at all?

```bash
docker compose exec backend python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health').read())"
```

If this fails with `503`, it is not a login problem. Go to section [7](#7-ui-shows-errors-502-or-503).

2. Backend log. Look for `login failed: <reason>` and `login start failed`:

```bash
docker compose logs --since 30m backend
```

3. Failed sign-ins in the audit trail:

```sql
SELECT occurred_at, action, outcome, details FROM audit_events
 WHERE action LIKE 'auth.%' AND outcome <> 'success' ORDER BY occurred_at DESC LIMIT 50;
```

### Likely causes

| Error code the browser or API shows | Meaning | What to do |
|---|---|---|
| `503 login_not_configured` | Single sign-on settings are missing on the backend (`SOC_OIDC_ISSUER`, `SOC_OIDC_CLIENT_ID`) | Set them in the host environment and recreate the backend. Values come from `<identity provider owner>` |
| `503 identity_provider_unavailable` | The backend cannot reach the identity provider. Log: `login start failed: ...` | Check the provider and the network path from the host. Path is UNVERIFIED |
| `401 login_failed` | The callback was rejected. The reason is only in the log line `login failed: <reason> <detail>` and in the audit trail, never in the response | Read the log. Common reasons are a disabled account, no role mapped from the user's groups (`SOC_OIDC_GROUP_ROLE_MAP`), or a wrong redirect URI (`SOC_PUBLIC_BASE_URL`) |
| `401 account_disabled` | The user is disabled in the platform | An administrator enables the user |
| `401 session_expired` | The session ended. Sign in again | None |
| `401 not_authenticated` | No session cookie was sent | Sign in. If it repeats, check that `SOC_PUBLIC_BASE_URL` is the `https` address users open |
| `403 csrf_failed` | The request lacked a valid CSRF token | Reload the page |
| `403 forbidden` | Signed in, but the role lacks the permission | An administrator checks the user's roles |
| `429 rate_limited` | More than 20 sign-in requests per minute from one client address (`SOC_AUTH_RATE_LIMIT_PER_MINUTE`) | Wait one minute. If it is not the user, see [13](runbooks/13_Security_Compromise.md) |

The backend refuses to start when single sign-on settings are malformed, for example `SOC_OIDC_ISSUER must be an https URL` or `SOC_OIDC_GROUP_ROLE_MAP is not valid JSON`. Then the container restarts in a loop; see section [10](#10-a-container-keeps-restarting).

Recreate the backend after a change to the host environment:

```bash
docker compose up -d backend
```

If the failures look hostile, continue with [13 Security compromise](runbooks/13_Security_Compromise.md) section A.

---

## 7. UI shows errors, 502 or 503

Alarms: `soc-prod-api-unavailable`, `soc-prod-frontend-unavailable`. Neither tests the reverse proxy on port 443.

### Confirm

1. Container state. `reverse-proxy` starts only after `frontend` and `backend` are healthy:

```bash
docker compose ps reverse-proxy frontend backend
```

2. API health from inside the backend container:

```bash
docker compose exec backend python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health').read())"
```

3. Frontend health. Exit code 0 means healthy:

```bash
docker compose exec frontend wget -q -O /dev/null http://127.0.0.1:8080/healthz
```

4. Reverse proxy health. Exit code 0 means healthy:

```bash
docker compose exec reverse-proxy wget -q --no-check-certificate -O /dev/null https://127.0.0.1:8443/healthz
```

5. Backend log:

```bash
docker compose logs --since 30m backend
```

6. Reverse proxy log:

```bash
docker compose logs --since 30m reverse-proxy
```

### Likely causes

| What you see | Likely cause | Continue with |
|---|---|---|
| Browser cannot connect at all | Reverse proxy down, `SOC_UI_BIND_IP` wrong, security group, DNS, or the corporate network path | [04](runbooks/04_Direct_Connect_Outage.md) if the collector is also silent; otherwise restart the proxy |
| `reverse-proxy` will not start | Certificate or key missing under `/etc/soc/tls`, or not readable by UID 2009; or `SOC_UI_BIND_IP` not set | [11](runbooks/11_EC2_Rebuild.md) step 4 |
| `502` from the proxy | The backend or frontend container is not running | Restart it |
| `503` with code `database_unavailable`; `/api/v1/health` answers `503` | Database unreachable, failover in progress, or stale credentials. Log: `database unavailable on <method> <path>: <error class>` | [10 RDS recovery](runbooks/10_RDS_Recovery.md); section [11](#11-database-login-failures-after-token-expiry) |
| `/api/v1/health` answers `503` but pages still load data | Schema revision is not the expected one | Section [12](#12-migration-or-schema-mismatch) |
| `503 event_store_unavailable` on search pages only | OpenSearch | Section [2](#2-logs-arriving-but-not-searchable) |
| `503 metrics_not_configured` or `503 metrics_unavailable` on the Health page only | `SOC_MONITORED_RESOURCES` empty, or CloudWatch cannot be read | Set the Terraform output `monitored_resources_json`; check credentials and endpoint |
| `503 stream_capacity` | Too many live-update connections | Close unused browser tabs; wait 30 seconds |
| `429 rate_limited` | Over 300 requests per minute for one session (`SOC_RATE_LIMIT_PER_MINUTE`) | Wait |
| `429` with no JSON error body | The reverse proxy's own limit: 20 requests per second per client address, burst 60 | Wait |
| `500 internal_error` | Unhandled error. The log line `unhandled error on <method> <path>` has the traceback | `<platform engineer>`. Quote the `correlation_id` from the response |
| `409 version_conflict` | Two people edited the same record | Reload and retry |

Restart one container:

```bash
docker compose restart backend
```

```bash
docker compose restart reverse-proxy
```

Bring the interface back after a stop:

```bash
docker compose up -d frontend reverse-proxy
```

---

## 8. Reports not generated

Alarms: `soc-prod-report-failures`, `soc-prod-report-ticks-backlog-age`, `soc-prod-report-ticks-dlq-not-empty`. No runbook covers reports; this section is the procedure.

### Confirm

1. `GET /api/v1/health/details`, field `report_worker`. Read `ok`, `detail`, `heartbeat_age_seconds`, `queued`, `failed_24h`.

2. Worker state. The worker runs only with the Compose profile `reports`:

```bash
docker compose --profile reports ps report-worker
```

3. Worker log:

```bash
docker compose logs --since 1h report-worker
```

4. Worker metrics:

```bash
docker compose exec report-worker python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9106/metrics').read().decode())"
```

Read `reports_completed`, `reports_failed`, `report_retries`, `reports_scheduled`, `ticks`, `stat_failures`, `schedule_errors`.

### Likely causes

| What you see | Likely cause | What to do |
|---|---|---|
| API answers `503 report_worker_not_configured` | `SOC_REPORTS_ENABLED` is not `true` on the backend | Set it only when the report worker runs, then recreate the backend |
| API answers `503 report_store_not_configured` | `SOC_REPORT_BUCKET` is empty on the backend | Set it from the Terraform output `report_bucket` |
| Backend will not start: `SOC_REPORTS_ENABLED needs SOC_REPORT_BUCKET` | Reports enabled without a bucket | Set `SOC_REPORT_BUCKET` |
| `report_worker.detail`: `the report worker has never reported in` | The worker was never started (profile `reports`) | Start it, command below |
| `report_worker.detail`: `no heartbeat from the report worker for over 20 minutes` | Worker down, or it cannot reach the database | Restart it; check credentials |
| Worker exits with `configuration error: SOC_REPORT_BUCKET is required` | Bucket not set for the worker | Set it and recreate the worker |
| Log `report <id> will be retried (attempt <n>): <error>` then `report <id> failed (attempt 3): <error>` | Rendering or the S3 write failed three times | Read the error. S3 or KMS permission errors are infrastructure: **REQUIRES APPROVAL** from the AWS account owner |
| Log `schedule <name> skipped: <error>` | A schedule definition is invalid | Correct the schedule in the interface |
| Log `daily statistics not stored: <error>` | OpenSearch could not be read. Reports then state that statistics are missing | Section [2](#2-logs-arriving-but-not-searchable) |
| Scheduled reports missing, on-demand reports work | No scheduler ticks arrive. Without `SOC_REPORT_QUEUE_URL` the worker uses its own 5-minute timer | Check `ticks` is rising; check the queue alarms |
| API answers `429 too_many_reports` | Too many reports already waiting | Wait for them to finish |
| API answers `409 report_not_ready` | The report is still `queued` or `running`, or it failed | Wait, or request it again |
| API answers `404 report_file_missing` | The file is no longer in the bucket (expired after `report_retention_days`) | Generate the report again |
| API answers `500 report_integrity` | The stored file does not match its recorded checksum | Do not use the file. Tell `<security lead>`. The bucket is versioned |

Start or recreate the worker:

```bash
docker compose --profile reports up -d report-worker
```

A failed report can be requested again from the interface.

---

## 9. Disk filling

Alarms: `soc-prod-host-root-disk-high`, `soc-prod-host-data-disk-high`, `soc-prod-collector-spool-warning`, `soc-prod-collector-spool-critical`, `soc-prod-search-storage-low`, `soc-prod-db-storage-low`.

There are five different "disks". Find out which one first.

| Disk | Where | Alarm | Continue with |
|---|---|---|---|
| Host root volume | `/` on the host | `host-root-disk-high` (>= 85 %) | This section |
| Application data volume | `/var/lib/soc/appdata` | `host-data-disk-high` (>= 85 %) | This section |
| Spool volume | `/var/lib/soc/spool` | `collector-spool-warning` (>= 50 %), `collector-spool-critical` (>= 80 %) | [05 Spool recovery](runbooks/05_Spool_Recovery.md) |
| OpenSearch data nodes | AWS | `search-storage-low` | [08](runbooks/08_OpenSearch_Recovery.md) Fix step 5 |
| RDS storage | AWS | `db-storage-low` | [10](runbooks/10_RDS_Recovery.md) Fix step 4 |

### Confirm

All host file systems:

```bash
df -h
```

Spool volume:

```bash
df -h /var/lib/soc/spool
```

Spool content and level:

```bash
docker compose exec kinesis-publisher python -m soc_collector.replay status
```

Read `spool.level` (`ok`, `warning` at 60 %, `critical` at 75 %, `emergency` at 85 %, `full`), `spool.pending_bytes`, `spool.free_bytes`, and the `quarantine` and `deadletter` lists.

### Likely causes

| Disk | Likely cause | What to do |
|---|---|---|
| Spool | The publisher is not delivering, so events queue up | Fix publishing: section [1](#1-no-logs-arriving). The spool drains by itself |
| Spool | A client-side rate limit is set (`SOC_PUBLISH_RATE_BYTES_PER_SEC`); publisher metric `rate_limited_seconds_total` is rising | [05](runbooks/05_Spool_Recovery.md) section A step 4 |
| Spool | Kinesis is throttling (`throttled_records_total` rising) | The publisher retries. More shards is a Terraform change: **REQUIRES APPROVAL** from the AWS account owner |
| Spool | Published segments are kept for replay (`SOC_SPOOL_RETAIN_PUBLISHED_BYTES`) | The receiver removes them by itself under space pressure. Log: `space pressure: removed published segment <name>` |
| Root | Container logs. Each container is capped at 5 files of 50 MB by `docker-compose.yml` | Check that the cap is in effect; look for other large files |
| Root | Old container images | Agree any clean-up with `<platform engineer>`. No clean-up procedure is defined in this repository |
| Application data | As built, only the health probe directory is mounted from this volume | Anything large here was put there by hand. Ask `<platform engineer>` |

Never delete `seg-*.wal` files, `state/checkpoint.json`, or anything under `quarantine/` or `deadletter/` to free space. Unpublished data is never deleted by the collector to make room, and must not be deleted by hand.

Growing a volume is a Terraform change (`spool_volume_gb`, `appdata_volume_gb`, `root_volume_gb`): **REQUIRES APPROVAL** from the AWS account owner. Growing the file system afterwards is not described in this repository (NOT IMPLEMENTED).

---

## 10. A container keeps restarting

There is no alarm on container restarts (NOT IMPLEMENTED). Every long-running service has `restart: unless-stopped`, so a service that exits at start is restarted in a loop.

### Confirm

1. State of all containers, including stopped ones:

```bash
docker compose ps --all
```

2. The last lines the container logged before it exited:

```bash
docker compose logs --since 30m <service>
```

3. Exit code, out-of-memory flag and restart count:

```bash
docker inspect <container> > <container>.inspect.json
```

Read `State.ExitCode`, `State.OOMKilled`, `RestartCount`.

### Likely causes

| Last log line or sign | Cause | What to do |
|---|---|---|
| `missing required setting <NAME>` (collector, publisher) | Environment not passed to the container | Restore `/opt/soc/.env` (template `deployment/compose/soc.env.example`), `/etc/soc/host.env` and `/etc/soc/collector.env`; see [11](runbooks/11_EC2_Rebuild.md) step 4 |
| `configuration error: <NAME> is required` (workers) | A required setting is missing | Same |
| `TLS is not configured (SOC_TLS_CERT/SOC_TLS_KEY). Plain TCP must be enabled explicitly ...` | Collector certificate or key missing | [01](runbooks/01_Collector_Failure.md) |
| A Python traceback that ends in `FileNotFoundError` for `/run/creds/credentials.json` | The credential broker has not written this service's file | Section [11](#11-database-login-failures-after-token-expiry); check `/etc/soc/broker.conf` has a line for the service |
| `another '<consumer>' consumer is already running for <stream>` | A second copy of a stream worker | Stop the extra copy |
| `... the stream appears to have been re-created` | Saved stream positions are invalid | [06](runbooks/06_Kinesis_Replay.md) section D |
| `index template 'soc-events' is missing; run soc_workers.indexer.setup` | OpenSearch set-up not run | [08](runbooks/08_OpenSearch_Recovery.md) Fix step 3 |
| `another process holds <path>` (collector or publisher) | Two containers use the same spool, or `soc_collector.replay rewind` is running | Stop the extra one |
| `SOC_AI_INVOKE_TIMEOUT_SECONDS must be between 30 and 840` | Bad value | Correct it |
| A backend configuration error, for example `SOC_PUBLIC_BASE_URL must be https when secure cookies are on` | Bad backend setting | Correct it |
| `OOMKilled` is true | The container reached its memory limit in `docker-compose.yml` | Tell `<platform engineer>`. Do not raise limits without checking host memory (`soc-prod-host-memory-high`) |
| Health check fails but the process runs | See the unhealthy reasons in the [Monitoring runbook](Monitoring_Runbook.md) section 6 | Follow the reason |
| It started after a new image was deployed | The image | Set `SOC_IMAGE_TAG` back to the previous tag and recreate the service |

Recreate one service after correcting its settings:

```bash
docker compose up -d <service>
```

Stop a service that is looping, to stop the noise while you work. Stopping keeps its logs and file system:

```bash
docker compose stop <service>
```

What stopping each service costs is listed in [13](runbooks/13_Security_Compromise.md) section B step 2. Stopping `collector` means FortiAnalyzer cannot deliver.

---

## 11. Database login failures after token expiry

### How login works

1. No database password is stored. Each service logs in with a short-lived IAM token.
2. The token is signed inside the container, for every new database connection. It is valid for 15 minutes.
3. To sign it, the container needs AWS role credentials. A host service, `soc-credential-broker`, writes them to `/run/soc/creds/<service>/credentials.json` every 15 minutes. They are valid for one hour (`SOC_BROKER_DURATION` default 3600).
4. The containers re-read the file when the credentials near expiry. No restart is needed after a refresh. This is by design and NOT TESTED against AWS.

So if the broker stops, everything keeps working for up to one hour. After that, new database connections fail, and so does every other AWS call from the containers.

### Confirm

1. The API answers `503` with code `database_unavailable`, and `/api/v1/health` answers `503`.
2. Backend log lines `database unavailable on <method> <path>: OperationalError` and `health check: database unavailable: ...`.
3. Worker log line `handler failed for shard <id>; will retry from the checkpoint`.
4. Age of the credential file. It should be younger than 15 minutes:

```bash
ls -l /run/soc/creds/backend/credentials.json
```

5. Is the timer active?

```bash
systemctl status soc-credential-broker.timer
```

6. What did the broker log?

```bash
journalctl -u soc-credential-broker.service --since "1 hour ago"
```

7. Is the RDS certificate bundle present?

```bash
ls -l /etc/soc/rds/global-bundle.pem
```

### Likely causes

| What you see | Likely cause | What to do |
|---|---|---|
| Credential file older than one hour, for every service | The broker timer is stopped or failing | Run the broker once, command below |
| Broker log `ERROR: assume-role failed for <service> (<role>)` | The host cannot assume that role: wrong ARN in `/etc/soc/broker.conf`, an IAM change, or STS unreachable | Check `broker.conf`. Any IAM change **REQUIRES APPROVAL** from the AWS account owner. For STS see [03](runbooks/03_AWS_Outage.md) |
| No directory for the service under `/run/soc/creds` | No line for it in `/etc/soc/broker.conf` | Run `deployment/host/install-host.sh` again with the current `terraform output -json function_role_arns`; it writes one line per function role (`<service> <role ARN> <numeric gid>`) |
| `aws` command not found in the broker log | AWS CLI v2 is not installed. The bootstrap does not install it | [11](runbooks/11_EC2_Rebuild.md) step 4 |
| Credentials are fresh, one service still fails | `rds_iam` not granted to that database user, or the role policy does not allow that user | Re-run `database/roles.sql`, see section [12](#12-migration-or-schema-mismatch) |
| Credentials are fresh, **all** services fail, after a database restore | The IAM login policies name the old instance resource ID | [10](runbooks/10_RDS_Recovery.md) Fix step 5, sub-step 4. This step is not designed in the repository |
| Certificate errors | `/etc/soc/rds/global-bundle.pem` missing or outdated | Restore the bundle |
| A short burst of errors, then recovery | A Multi-AZ failover or restart. Connections are re-opened by themselves | Wait. [10](runbooks/10_RDS_Recovery.md) Fix step 1 |

Run the broker once:

```bash
systemctl start soc-credential-broker.service
```

Then check the file time again. Restart a service only if it stays unhealthy:

```bash
docker compose restart backend
```

Start the timer if it was stopped. First make sure it was not stopped on purpose during a security incident ([13](runbooks/13_Security_Compromise.md) section B step 3):

```bash
systemctl start soc-credential-broker.timer
```

Continue with [10 RDS recovery](runbooks/10_RDS_Recovery.md).

---

## 12. Migration or schema mismatch

The backend expects schema revision `0005` (`EXPECTED_SCHEMA_REVISION` in `backend/soc_backend/api/system.py`). The migrations are in `database/migrations/versions/`, `0001` to `0005`.

### Confirm

1. `GET /api/v1/health` answers `503 {"status":"unavailable"}` although the database is reachable. The health check treats a revision mismatch as unhealthy. That also fails the container health check and fires `soc-prod-api-unavailable`.
2. `GET /api/v1/health/details` (signed in) shows `database.schema_revision` different from `database.expected_schema_revision`.
3. Ask the database directly:

```sql
SELECT version_num FROM alembic_version;
```

### Likely causes

| What you see | Likely cause | What to do |
|---|---|---|
| Revision lower than `0005`, or no `alembic_version` table | A new image was started before the migration job ran, or the database is new | Run the migration job |
| Revision lower than `0005` after a database restore | The restore went back to before a migration | Run the migration job |
| Revision higher than the image expects | An older image was started against a newer schema (image rollback) | Go forward to the matching image. No downgrade procedure is defined in the runbooks; NOT TESTED |
| Errors such as "permission denied for table" after a migration | The grants do not cover new tables | Re-run `database/roles.sql` |
| The migration job fails to log in | No `db-migrator` line in `/etc/soc/broker.conf`, or its credential file is stale | Section [11](#11-database-login-failures-after-token-expiry) |

Run the migration job. It logs in as `soc_migrator` and runs `alembic upgrade head`. It changes the schema: agree it with `<platform engineer>` and take a backup decision first.

```bash
docker compose --profile migrate run --rm db-migrate
```

Then re-run the grants as the master user, so they cover new tables:

```bash
psql "host=$SOC_DB_HOST dbname=soc user=soc_master sslmode=verify-full sslrootcert=/etc/soc/rds/global-bundle.pem" -v ON_ERROR_STOP=1 -v db=soc -f database/roles.sql
```

Then check the API health again:

```bash
docker compose exec backend python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health').read())"
```

On a development machine, `make db-check` fails if the models and the migrations have drifted. It needs a local database at migration head; it is not a production command.

Continue with [10 RDS recovery](runbooks/10_RDS_Recovery.md) Fix step 3.

---

## 13. Error codes and log messages

### API error format

Every API error has the same body. Internal details never reach the client; they are in the backend log.

```json
{"error": {"code": "<code>", "message": "<text>", "correlation_id": "<id>"}}
```

Give the `correlation_id` to `<platform engineer>`. It identifies the request in the backend log.

### API error codes that point to an operational problem

| Status | Code | Meaning |
|---|---|---|
| 500 | `internal_error` | Unhandled error. Traceback is in the log under `unhandled error on <method> <path>` |
| 500 | `report_integrity` | A stored report file does not match its recorded checksum |
| 503 | `database_unavailable` | The database cannot be reached or dropped the connection. Sent with `Retry-After: 15` |
| 503 | `event_store_unavailable` | OpenSearch did not answer |
| 503 | `event_store_not_configured` | `SOC_OPENSEARCH_ENDPOINT` is empty |
| 503 | `ai_not_configured` | `SOC_AI_ENABLED` is not `true` |
| 503 | `login_not_configured` | Single sign-on settings are missing |
| 503 | `identity_provider_unavailable` | The identity provider is not reachable |
| 503 | `metrics_not_configured` | `SOC_MONITORED_RESOURCES` is empty |
| 503 | `metrics_unavailable` | CloudWatch could not be read |
| 503 | `report_worker_not_configured` | `SOC_REPORTS_ENABLED` is not `true` |
| 503 | `report_store_not_configured` | `SOC_REPORT_BUCKET` is empty |
| 503 | `report_store_unavailable` | The reports bucket could not be read |
| 503 | `stream_capacity` | Too many live-update connections. Sent with `Retry-After: 30` |
| 429 | `rate_limited` | Request limit reached |
| 429 | `ai_daily_limit_reached` | Daily AI investigation limit used up |
| 429 | `too_many_reports` | Too many reports are waiting |
| 404 | `report_file_missing` | The report file is no longer in storage |

### API error codes that are normal user feedback

| Status | Code | Meaning |
|---|---|---|
| 400 | `invalid_input` | A value passed validation but the database cannot store it |
| 401 | `not_authenticated` | No session |
| 401 | `session_expired` | Session expired or invalid |
| 401 | `login_failed` | Sign-in could not be completed. The reason is in the log only |
| 401 | `account_disabled` | The account is disabled |
| 403 | `csrf_failed` | Missing or invalid CSRF token, or a cross-site request |
| 403 | `forbidden` | The role lacks the permission |
| 404 | `not_found` | The resource does not exist |
| 405 | `method_not_allowed` | Wrong HTTP method |
| 409 | `version_conflict` | The record was changed by someone else. Reload and retry |
| 409 | `conflict`, `already_linked`, `already_reviewed`, `decision_pending`, `decision_required`, `incident_closed`, `invalid_transition`, `not_reviewable`, `report_not_ready`, `limit_reached` | The action does not fit the current state of the record |
| 409 | `last_admin`, `self_lockout` | The change would remove the last administrator, or lock you out |
| 422 | `validation_error`, `invalid_timezone` | A field is invalid. `details` lists the fields |

### Backend log messages

| Message | Meaning |
|---|---|
| `database unavailable on <method> <path>: <error class>` | Source of `503 database_unavailable` |
| `health check: database unavailable: <error>` | `/api/v1/health` could not read the schema revision |
| `unhandled error on <method> <path>` | Source of `500 internal_error`, with traceback |
| `rejected value on <method> <path>: <error class>` | Source of `400 invalid_input` |
| `login failed: <reason> <detail>` | Source of `401 login_failed` |
| `login start failed: <error>` | Source of `503 identity_provider_unavailable` |
| `CloudWatch read failed: <error class>` | Source of `503 metrics_unavailable` |

### Collector (receiver) log messages

| Message | Meaning |
|---|---|
| `missing required setting <NAME>` | Start refused: a setting is missing |
| `TLS is not configured (SOC_TLS_CERT/SOC_TLS_KEY). Plain TCP must be enabled explicitly with SOC_ALLOW_PLAINTEXT=true; ...` | Start refused: no certificate, and plain TCP not allowed |
| `listening WITHOUT TLS (SOC_ALLOW_PLAINTEXT=true)` | Warning: the listener is not encrypted |
| `rejected connection from unregistered source <ip>` | Source address is not in `SOC_FAZ_SOURCES` |
| `rejected connection from <ip>: connection limit <n> reached` | Too many connections |
| `connection from <faz id> (<ip>)` / `connection closed: <faz id> (<ip>)` | A FortiAnalyzer connected or disconnected |
| `connection error from <ip>: <error>` / `connection from <ip> ended abnormally: <error>` | The connection broke |
| `oversize message from <faz id> preserved in deadletter/<name>` | A message above `SOC_MAX_MESSAGE_BYTES` was kept on disk, not published |
| `spool FULL (<n>% pending, <n> bytes free): applying backpressure` | The receiver stopped reading. FortiAnalyzer is held back over TCP |
| `spool below hard limit again: resuming intake` | The receiver reads again |
| `spool write failed (<error>); will retry, data NOT acknowledged` | A disk write failed |
| `truncating torn tail of <segment>: <n> bytes` | After a crash, bytes that were never confirmed as stored were cut off |
| `space pressure: removed published segment <name>` | An already published segment was deleted to free space |
| `QUARANTINED <segment> at offset <n>: <reason>` | A segment failed its checksum and was moved to `quarantine/`. See [05](runbooks/05_Spool_Recovery.md) section B |
| `connection did not drain within 30 s; cancelling` | During shutdown a connection was cut |

### Publisher log messages

| Message | Meaning |
|---|---|
| `PutRecords: <n> of <m> records not confirmed (<codes>); retry <k> in <s>s` | Kinesis did not confirm records. The error code is in the message. Records stay in the spool and are retried |
| `publisher loop error; retrying` | Unexpected error, with traceback |
| `dead-lettered event for key <key>: <reason>` | An event too large for one Kinesis record was written to `deadletter/` |
| `CloudWatch metric publish failed: <error>` | Metrics were not sent. Delivery is not affected. `soc-prod-collector-offline` will fire if this lasts |

Publisher `delivery_status` values on `/metrics`: `ok`, `idle`, `retrying`, `blocked` (8 or more failed attempts in a row; it keeps retrying), `error`.

### Worker log messages

| Message | Service | Meaning |
|---|---|---|
| `configuration error: <NAME> is required` | All workers | Start refused: a setting is missing |
| `another '<consumer>' consumer is already running for <stream>` | Detection, indexer | A second copy was started. Only one per consumer may run |
| `... the stream appears to have been re-created` | Detection, indexer | Saved positions do not match the stream. The worker stops rather than guess |
| `handler failed for shard <id>; will retry from the checkpoint` | Detection, indexer | Processing failed (database or OpenSearch). The batch is read again |
| `<n> record(s) could not be processed by <consumer>; first reason: <reason>: <error>` | Detection, indexer | Records were written to `pipeline_dead_letters` |
| `metric emission failed` | All workers | CloudWatch metrics were not sent. Processing is not affected |
| `index template 'soc-events' is missing; run soc_workers.indexer.setup` | Indexer | The set-up job has not been run on this domain |
| `rules in the database without a rule file (not evaluated): <ids>` | Detection | Rules exist in the database but not in the image |
| `alert <key> failed (attempt <n>): <error>` | Detection | One SNS publish attempt failed. It is retried |
| `alert <key> abandoned after <n> attempts: <error>` | Detection | The alert will not be sent. Fires `soc-prod-alert-delivery-abandoned` |
| `alert dispatch failed; will retry` | Detection | The alert loop hit an error, with traceback |
| `AI investigation not queued for <reference>: daily limit of <n> reached` | Detection | Automatic AI requests are capped by `SOC_AI_AUTO_DAILY_LIMIT` |
| `could not queue investigation <id>; it stays pending and is retried` | AI worker | SQS send failed |
| `queue receive failed` | AI worker | SQS receive failed |
| `unreadable queue message <id>; leaving it for the dead-letter queue` | AI worker | Invalid message |
| `dispatcher pass failed` | AI worker | The queueing loop hit an error, with traceback |
| `report <id> will be retried (attempt <n>): <error>` / `report <id> failed (attempt <n>): <error>` | Report worker | A report attempt failed. Three attempts at most |
| `schedule <name> skipped: <error>` | Report worker | A schedule could not be evaluated |
| `daily statistics not stored: <error>` | Report worker | Event counts could not be copied from OpenSearch |
| `report worker loop error` | Report worker | Unexpected error, with traceback. The loop continues after 15 seconds |
| `database gauges not collected: <error class>` | Health worker | The database could not be read. Only host and probe metrics are sent |
| `metric publish failed: <error class>` | Health worker | CloudWatch rejected or did not receive the metrics. `soc-prod-health-worker-silent` will fire if this lasts |

### Credential broker message

| Message | Meaning |
|---|---|
| `ERROR: assume-role failed for <service> (<role>)` | The host could not get credentials for that service. The old file is kept until it expires |

### Tool exit codes

| Tool | Exit code | Meaning |
|---|---|---|
| `python -m soc_pipeline.verify` | 0 | No corrupt, malformed or error-prefix objects in the window |
| | 1 | A problem was found; see `problems` in the report |
| | 2 | Bad arguments |
| `python -m soc_pipeline.replay` | 0 | Finished. Without `--execute` nothing was written |
| | 1 | Stopped; `failed` is set in the report. Run again with the same `--state` file |
| | 2 | Bad arguments |
| `python -m soc_collector.replay rewind --seq <N>` | 2 | Segment `<N>` is not on disk. Older data must come from Kinesis or the S3 archive |
