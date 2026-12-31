# Monitoring runbook

**Status: nothing is deployed.** No Terraform has been applied, so no alarm, dashboard or SNS topic in this document exists yet (NOT APPLIED). Every alarm, metric and procedure below is written from the code and Terraform in this repository and is NOT TESTED against AWS. Thresholds are starting values, to be tuned after go-live.

Sources of truth:

- Alarms and dashboard: `infrastructure/terraform/modules/monitoring/main.tf` and `variables.tf`.
- Queue alarms: `infrastructure/terraform/modules/sqs/main.tf`.
- Custom metrics: `collector/soc_collector/publisher.py`, `workers/soc_workers/runtime.py`, `workers/soc_workers/*/worker.py`, `workers/soc_workers/health/worker.py`, `ai/soc_ai/worker.py`.
- Health endpoints: `docker-compose.yml`.
- Health page: `backend/soc_backend/api/system.py`, `backend/soc_backend/platform_metrics.py`.

Runbooks are in [`docs/runbooks/`](runbooks/README.md). Symptoms are in [Troubleshooting](Troubleshooting.md). Recovery is in [Disaster recovery](Disaster_Recovery.md).

## 1. How an alarm reaches a person

1. A container or an AWS service publishes a metric to CloudWatch.
2. A CloudWatch alarm changes state.
3. The alarm sends one message on `ALARM` and one on `OK` to the SNS topic `soc-prod-operations` (Terraform output `operations_topic_arn`).
4. The topic delivers to the recipients in `var.operations_subscriptions`.

Facts to know before you rely on this:

| Fact | Consequence |
|---|---|
| `operations_subscriptions` is empty by default | Alarms change state but nobody is notified until recipients are added. Adding them is a Terraform change: **REQUIRES APPROVAL** from the AWS account owner |
| An alarm notifies once per state change | A long outage is one message, not a stream. Nobody is reminded |
| All custom metrics come from containers on the one EC2 host | If the host is down, the custom metrics stop. Alarms with missing data set to `breaching` then fire. Alarms with `missing` or `notBreaching` stay silent |
| If CloudWatch or SNS is the failing service | Alarms may not arrive at all |
| Whether email or SMS delivery from SNS works for the chosen recipients | UNVERIFIED |

List the alarms that are firing (NOT TESTED against AWS):

```bash
aws cloudwatch describe-alarms --state-value ALARM
```

## 2. Alarms in the monitoring module

There are 30 alarms. The name is `soc-<environment>-<key>`; the table uses `prod`. The alarm fires only when every evaluation period breaches (`datapoints_to_alarm` equals `evaluation_periods`). The period is 300 seconds unless shown.

"Missing data" column: `breaching` means silence fires the alarm. `notBreaching` means silence is treated as healthy. `missing` means the alarm keeps its last state.

Custom metrics are published without dimensions. AWS metrics use the resources named in the resource table of [`docs/runbooks/README.md`](runbooks/README.md).

### Host

| Alarm | Namespace / metric (statistic) | Default threshold and evaluation | Missing data | What it means | Runbook |
|---|---|---|---|---|---|
| `soc-prod-host-cpu-high` | `AWS/EC2` `CPUUtilization` (Average) | >= 85 % for 3 x 5 min | missing | The host CPU has been high for 15 minutes | [11](runbooks/11_EC2_Rebuild.md), Diagnose. Check load first |
| `soc-prod-host-memory-high` | `SOC/Platform` `HostMemoryUsedPercent` (Maximum) | >= 90 % for 3 x 5 min | missing | Host memory is nearly used up. Containers have memory limits; the one over its limit is killed and restarted | None named in the module. See [Troubleshooting](Troubleshooting.md), "A container keeps restarting" |
| `soc-prod-host-root-disk-high` | `SOC/Platform` `RootDiskUsedPercent` (Maximum) | >= 85 % for 2 x 5 min | missing | The root volume is filling | None named. See [Troubleshooting](Troubleshooting.md), "Disk filling" |
| `soc-prod-host-data-disk-high` | `SOC/Platform` `DataDiskUsedPercent` (Maximum) | >= 85 % for 2 x 5 min | missing | The application data volume (`/var/lib/soc/appdata`) is filling. This is **not** the spool volume | None named. See [Troubleshooting](Troubleshooting.md), "Disk filling" |
| `soc-prod-health-worker-silent` | `SOC/Platform` `HealthWorkerHeartbeat` (Sum) | < 1 for 3 x 5 min | breaching | The health worker has stopped reporting. Every `SOC/Platform` gauge is blind. A dead host also looks like this | [01](runbooks/01_Collector_Failure.md) host checks, then [11](runbooks/11_EC2_Rebuild.md) |

### Collector and ingestion

| Alarm | Namespace / metric (statistic) | Default threshold and evaluation | Missing data | What it means | Runbook |
|---|---|---|---|---|---|
| `soc-prod-collector-offline` | `SOC/Collector` `SecondsSinceLastPublish` (Maximum) | > 600 s for 2 x 5 min | breaching | The publisher has not confirmed a write to Kinesis for 10 minutes, or has stopped reporting | [01](runbooks/01_Collector_Failure.md) |
| `soc-prod-collector-spool-warning` | `SOC/Collector` `SpoolUtilization` (Maximum) | >= 50 % for 2 x 5 min | missing | Logs arrive faster than they reach Kinesis | [05](runbooks/05_Spool_Recovery.md) |
| `soc-prod-collector-spool-critical` | `SOC/Collector` `SpoolUtilization` (Maximum) | >= 80 % for 1 x 5 min | missing | The spool is nearly full. Log loss is close | [05](runbooks/05_Spool_Recovery.md) |
| `soc-prod-collector-dead-letters` | `SOC/Collector` `DeadLettered` (Maximum) | > 0 for 1 x 5 min | notBreaching | The publisher set aside events that Kinesis would not accept | [05](runbooks/05_Spool_Recovery.md) section C |
| `soc-prod-ingestion-stopped` | `AWS/Kinesis` `IncomingRecords` (Sum) | <= 0 for 3 x 5 min (`ingestion_stopped_minutes` = 15) | breaching | No record reached the stream for 15 minutes | [02](runbooks/02_Log_Ingestion_Interruption.md) |

### Kinesis

| Alarm | Namespace / metric (statistic) | Default threshold and evaluation | Missing data | What it means | Runbook |
|---|---|---|---|---|---|
| `soc-prod-kinesis-write-throttled` | `AWS/Kinesis` `WriteProvisionedThroughputExceeded` (Sum) | > 0 for 3 x 5 min | notBreaching | The stream is rejecting writes. The publisher retries by itself | [01](runbooks/01_Collector_Failure.md) Fix step 4, [06](runbooks/06_Kinesis_Replay.md) |
| `soc-prod-kinesis-read-throttled` | `AWS/Kinesis` `ReadProvisionedThroughputExceeded` (Sum) | > 0 for 3 x 5 min | notBreaching | The stream is throttling its readers | [06](runbooks/06_Kinesis_Replay.md) |
| `soc-prod-kinesis-consumer-lag` | `AWS/Kinesis` `GetRecords.IteratorAgeMilliseconds` (Maximum) | > 900000 ms (15 min) for 3 x 5 min | notBreaching | A stream reader is far behind the newest record | [06](runbooks/06_Kinesis_Replay.md) |
| `soc-prod-worker-lag` | `SOC/Platform` `StreamOldestRecordSeconds` (Maximum) | > 900 s for 3 x 5 min | notBreaching | A worker (detection or indexer) has unprocessed records older than 15 minutes, as recorded in `stream_checkpoints` | [02](runbooks/02_Log_Ingestion_Interruption.md), [06](runbooks/06_Kinesis_Replay.md) |

### S3 archive

| Alarm | Namespace / metric (statistic) | Default threshold and evaluation | Missing data | What it means | Runbook |
|---|---|---|---|---|---|
| `soc-prod-archive-delivery-failed` | `AWS/Firehose` `DeliveryToS3.Success` (Minimum) | < 1 for 2 x 5 min | notBreaching | Firehose failed to write to the archive bucket | [07](runbooks/07_S3_Delivery_Failure.md) |
| `soc-prod-archive-delivery-delayed` | `AWS/Firehose` `DeliveryToS3.DataFreshness` (Maximum) | > 1800 s for 2 x 5 min | notBreaching | The oldest record not yet written to S3 is older than 30 minutes | [07](runbooks/07_S3_Delivery_Failure.md) |

### OpenSearch

| Alarm | Namespace / metric (statistic) | Default threshold and evaluation | Missing data | What it means | Runbook |
|---|---|---|---|---|---|
| `soc-prod-search-cluster-red` | `AWS/ES` `ClusterStatus.red` (Maximum) | >= 1 for 2 x 1 min | notBreaching | At least one primary shard is unavailable | [08](runbooks/08_OpenSearch_Recovery.md) |
| `soc-prod-search-cluster-yellow` | `AWS/ES` `ClusterStatus.yellow` (Maximum) | >= 1 for 6 x 5 min (`opensearch_yellow_minutes` = 30) | notBreaching | Replicas have not all been allocated for 30 minutes | [08](runbooks/08_OpenSearch_Recovery.md) |
| `soc-prod-search-storage-low` | `AWS/ES` `FreeStorageSpace` (Minimum) | < 81920 MB for 2 x 5 min. This is 20 % of one node's 400 GB volume | missing | The fullest data node is low on storage | [08](runbooks/08_OpenSearch_Recovery.md) |
| `soc-prod-search-writes-blocked` | `AWS/ES` `ClusterIndexWritesBlocked` (Maximum) | >= 1 for 1 x 5 min | notBreaching | The domain is refusing writes | [08](runbooks/08_OpenSearch_Recovery.md) |

### RDS

| Alarm | Namespace / metric (statistic) | Default threshold and evaluation | Missing data | What it means | Runbook |
|---|---|---|---|---|---|
| `soc-prod-db-cpu-high` | `AWS/RDS` `CPUUtilization` (Average) | >= 85 % for 3 x 5 min | missing | Database CPU has been high for 15 minutes | [10](runbooks/10_RDS_Recovery.md) |
| `soc-prod-db-storage-low` | `AWS/RDS` `FreeStorageSpace` (Minimum) | < 16106127360 bytes for 2 x 5 min. This is 15 % of the 100 GB allocation | missing | Database storage is low | [10](runbooks/10_RDS_Recovery.md) |
| `soc-prod-db-connections-high` | `AWS/RDS` `DatabaseConnections` (Maximum) | >= 150 for 3 x 5 min | missing | Many open database connections | [10](runbooks/10_RDS_Recovery.md) |

### Queues and AI

| Alarm | Namespace / metric (statistic) | Default threshold and evaluation | Missing data | What it means | Runbook |
|---|---|---|---|---|---|
| `soc-prod-ai-queue-depth` | `AWS/SQS` `ApproximateNumberOfMessagesVisible` (Maximum), queue `soc-prod-ai-investigations` | > 100 for 3 x 5 min | notBreaching | Many AI investigation requests are waiting | [09](runbooks/09_AI_Service_Failure.md) |
| `soc-prod-ai-investigation-failures` | `SOC/Platform` `AiInvestigationFailures` (Sum) | >= 3 in 1 x 15 min | notBreaching | Investigations ended as `failed` or `timed_out` | [09](runbooks/09_AI_Service_Failure.md) |

### Application

| Alarm | Namespace / metric (statistic) | Default threshold and evaluation | Missing data | What it means | Runbook |
|---|---|---|---|---|---|
| `soc-prod-api-unavailable` | `SOC/Platform` `ApiAvailable` (Minimum) | < 1 for 3 x 1 min | missing | `http://backend:8000/api/v1/health` did not answer 2xx. That endpoint also fails when the database is unreachable or the schema revision is not the expected one | [10](runbooks/10_RDS_Recovery.md), then [Troubleshooting](Troubleshooting.md) |
| `soc-prod-frontend-unavailable` | `SOC/Platform` `FrontendAvailable` (Minimum) | < 1 for 3 x 1 min | missing | `http://frontend:8080/healthz` did not answer 2xx | None named. See [Troubleshooting](Troubleshooting.md), "UI shows errors" |
| `soc-prod-authentication-failures` | `SOC/Platform` `AuthenticationFailures` (Sum) | >= 50 in 1 x 5 min | notBreaching | Unusual number of failed sign-ins and denied requests in the audit trail | [13](runbooks/13_Security_Compromise.md) section A |
| `soc-prod-alert-delivery-abandoned` | `SOC/Platform` `AlertsAbandoned` (Sum) | > 0 in 1 x 5 min | notBreaching | An incident alert could not be delivered after all retries | [12](runbooks/12_Incident_Escalation.md) |
| `soc-prod-report-failures` | `SOC/Platform` `ReportFailures` (Sum) | > 0 in 1 x 5 min | notBreaching | A report could not be produced after all retries | None. See [Troubleshooting](Troubleshooting.md), "Reports not generated" |

Thresholds can be changed without editing the module, through `var.alarm_threshold_overrides` (for example `{ cpu_percent = 90 }`). That is a Terraform change: **REQUIRES APPROVAL** from the AWS account owner.

### Things to know about specific alarms

| Alarm | Behaviour taken from the code |
|---|---|
| `collector-offline` | Before its first successful write after a start, the publisher reports the time since the process started (`collector/soc_collector/publisher.py`, metric loop). A publisher that starts and can never publish therefore trips this alarm once the value has stayed above 600 seconds for two periods, like one that stops publishing later |
| `collector-offline` | The metric also grows when there is simply nothing to publish, for example when FortiAnalyzer is silent. The alarm does not tell these apart |
| `collector-dead-letters` | `DeadLettered` is a running total since the publisher started, not a per-period count. Once it is above zero the alarm stays in `ALARM` until the publisher is restarted |
| `collector-dead-letters` | Oversize messages set aside by the receiver are not counted. The receiver publishes no CloudWatch metrics |
| `collector-spool-*` | `SpoolUtilization` is unpublished bytes divided by capacity. It is not the file-system usage of the spool volume |
| `host-data-disk-high` | Measures `/var/lib/soc/appdata` only |
| `api-unavailable`, `frontend-unavailable` | Probed from the health worker inside the host's container network. They do not test the reverse proxy, TLS, DNS or the path from the corporate network |
| `health-worker-silent` | The only signal for a dead host. There is no EC2 status-check alarm (NOT IMPLEMENTED) |
| `ai-investigation-failures` | Counts rows in `ai_investigations`. It does not read any Bedrock service metric |

## 3. Queue alarms outside the monitoring module

`infrastructure/terraform/modules/sqs` creates two alarms per queue. They notify the operations topic on `ALARM` only. They send no recovery message (no `ok_actions`). They are not on the dashboard's alarm widget.

| Alarm | Namespace / metric (statistic) | Threshold and evaluation | Meaning | Runbook |
|---|---|---|---|---|
| `soc-prod-ai-investigations-backlog-age` | `AWS/SQS` `ApproximateAgeOfOldestMessage` (Maximum) | > 1800 s for 2 x 5 min | The oldest AI request has waited over 30 minutes | [09](runbooks/09_AI_Service_Failure.md) |
| `soc-prod-ai-investigations-dlq-not-empty` | `AWS/SQS` `ApproximateNumberOfMessagesVisible` (Maximum), queue `soc-prod-ai-investigations-dlq` | > 0 for 1 x 5 min | A request was received 5 times without success | [09](runbooks/09_AI_Service_Failure.md) Fix step 6 |
| `soc-prod-report-ticks-backlog-age` | `AWS/SQS` `ApproximateAgeOfOldestMessage` (Maximum) | > 1200 s for 2 x 5 min | The report worker is not reading its scheduler ticks | [Troubleshooting](Troubleshooting.md), "Reports not generated" |
| `soc-prod-report-ticks-dlq-not-empty` | `AWS/SQS` `ApproximateNumberOfMessagesVisible` (Maximum), queue `soc-prod-report-ticks-dlq` | > 0 for 1 x 5 min | A scheduler tick was received 5 times without being deleted | Same |

## 4. Dashboard

One dashboard: `soc-prod-platform` (Terraform output `dashboard_name`). NOT APPLIED.

The top row is one alarm-status widget with the 30 alarms of section 2. Below it are 24 time-series widgets, three per row, period 5 minutes.

| # | Widget title | Metrics | Statistic |
|---|---|---|---|
| 1 | Collector: events published | `SOC/Collector` `PublishedEvents` | Sum |
| 2 | Collector: spool used (%) | `SOC/Collector` `SpoolUtilization` | Maximum |
| 3 | Collector: seconds since last publish | `SOC/Collector` `SecondsSinceLastPublish` | Maximum |
| 4 | Collector: failed and retried records | `SOC/Collector` `FailedRecords`, `Retries` | Sum |
| 5 | Kinesis: incoming records | `AWS/Kinesis` `IncomingRecords` | Sum |
| 6 | Kinesis: throttled writes and reads | `AWS/Kinesis` `WriteProvisionedThroughputExceeded`, `ReadProvisionedThroughputExceeded` | Sum |
| 7 | Kinesis: consumer lag (ms) | `AWS/Kinesis` `GetRecords.IteratorAgeMilliseconds` | Maximum |
| 8 | Firehose: records delivered to S3 | `AWS/Firehose` `DeliveryToS3.Records` | Sum |
| 9 | Firehose: delivery success (1 = all delivered) | `AWS/Firehose` `DeliveryToS3.Success` | Minimum |
| 10 | Firehose: oldest undelivered record (s) | `AWS/Firehose` `DeliveryToS3.DataFreshness` | Maximum |
| 11 | OpenSearch: cluster status (red, yellow) | `AWS/ES` `ClusterStatus.red`, `ClusterStatus.yellow` | Maximum |
| 12 | OpenSearch: free storage, fullest node (MB) | `AWS/ES` `FreeStorageSpace` | Minimum |
| 13 | RDS: CPU (%) | `AWS/RDS` `CPUUtilization` | Average |
| 14 | RDS: free storage (bytes) | `AWS/RDS` `FreeStorageSpace` | Minimum |
| 15 | RDS: connections | `AWS/RDS` `DatabaseConnections` | Maximum |
| 16 | Host: CPU (%) | `AWS/EC2` `CPUUtilization` | Average |
| 17 | Host: memory used (%) | `SOC/Platform` `HostMemoryUsedPercent` | Maximum |
| 18 | Host: volumes used (%) | `SOC/Platform` `RootDiskUsedPercent`, `DataDiskUsedPercent` | Maximum |
| 19 | AI queue: messages waiting | `AWS/SQS` `ApproximateNumberOfMessagesVisible` | Maximum |
| 20 | AI queue: oldest message (s) | `AWS/SQS` `ApproximateAgeOfOldestMessage` | Maximum |
| 21 | AI investigations failed | `SOC/Platform` `AiInvestigationFailures` | Sum |
| 22 | API and web interface reachable (1 = yes) | `SOC/Platform` `ApiAvailable`, `FrontendAvailable` | Minimum |
| 23 | Sign-in failures and denied requests | `SOC/Platform` `AuthenticationFailures` | Sum |
| 24 | Reports failed, alerts abandoned | `SOC/Platform` `ReportFailures`, `AlertsAbandoned` | Sum |

Not on the dashboard: any metric from `SOC/Detection`, `SOC/Indexer`, `SOC/AI` or `SOC/Reports`.

## 5. Custom metric namespaces

All custom metrics are sent every 60 seconds, without dimensions. A failed send is logged and never stops processing.

### `SOC/Collector` — from `kinesis-publisher`

| Metric | Unit | Meaning | Alarm |
|---|---|---|---|
| `PublishedEvents` | Count | Events confirmed by Kinesis since the last send | None (dashboard) |
| `PublishedBytes` | Bytes | Bytes confirmed since the last send | None |
| `FailedRecords` | Count | Records Kinesis did not confirm since the last send. They are retried | None (dashboard) |
| `Retries` | Count | Retry rounds since the last send | None (dashboard) |
| `SpoolPendingBytes` | Bytes | Unpublished bytes in the spool | None |
| `SpoolUtilization` | Percent | Unpublished bytes divided by spool capacity | `collector-spool-warning`, `collector-spool-critical` |
| `SpoolFreeBytes` | Bytes | Free bytes for the spool | None |
| `DeadLettered` | Count | Running total of events set aside since the publisher started | `collector-dead-letters` |
| `SecondsSinceLastPublish` | Seconds | Time since the last confirmed write. Before the first one, time since the publisher started | `collector-offline` |

The `collector` (receiver) container publishes nothing to CloudWatch. Its figures are on its `/metrics` endpoint only.

### `SOC/Platform` — from `health-worker`

A value that cannot be measured is not sent. The alarm then sees missing data.

| Metric | Unit | Meaning | Alarm |
|---|---|---|---|
| `HealthWorkerHeartbeat` | Count | Always 1 | `health-worker-silent` |
| `HostMemoryUsedPercent` | Percent | From the host's `/proc/meminfo` | `host-memory-high` |
| `RootDiskUsedPercent` | Percent | Usage of the root volume, read through `/etc/soc/health-probe` | `host-root-disk-high` |
| `DataDiskUsedPercent` | Percent | Usage of the application data volume, read through `/var/lib/soc/appdata/health-probe` | `host-data-disk-high` |
| `ApiAvailable` | Count | 1 or 0: HTTP probe of `http://backend:8000/api/v1/health` | `api-unavailable` |
| `FrontendAvailable` | Count | 1 or 0: HTTP probe of `http://frontend:8080/healthz` | `frontend-unavailable` |
| `AuthenticationFailures` | Count | Audit entries since the last run with an outcome other than `success`, for `auth.*` actions or outcome `denied` | `authentication-failures` |
| `AiInvestigationFailures` | Count | Investigations that ended `failed` or `timed_out` since the last run | `ai-investigation-failures` |
| `AiOldestQueuedSeconds` | Seconds | Age of the oldest investigation still `queued` in the database | None |
| `ReportFailures` | Count | Reports that ended `failed` since the last run | `report-failures` |
| `AlertsAbandoned` | Count | Notification records set to `failed` since the last run | `alert-delivery-abandoned` |
| `StreamOldestRecordSeconds` | Seconds | Age of the oldest stream position a worker has not passed | `worker-lag` |

If the health worker cannot read the database it logs `database gauges not collected: <error class>` and sends only the host and probe metrics.

### `SOC/Detection` — from `detection-worker`

No alarm and no dashboard widget uses this namespace.

| Kind | Metrics |
|---|---|
| Counters (increase since last send) | `events`, `bad_envelopes`, `results`, `duplicates`, `incidents_created`, `incidents_joined`, `alerts_queued`, `alerts_suppressed`, `escalations_queued`, `ai_notifications_queued`, `ai_queued`, `ai_skipped_daily_limit`, `alerts_sent`, `alerts_failed_attempts`, `alerts_abandoned`, `handler_failures`, `read_throttled`, `dead_letters`, `engine_keys_evicted`, `engine_entries_evicted` |
| Gauges | `lag_ms`, `tracked_keys` |

### `SOC/Indexer` — from `opensearch-indexer`

No alarm and no dashboard widget uses this namespace.

| Kind | Metrics |
|---|---|
| Counters | `events`, `indexed`, `bad_envelopes`, `rejected`, `item_retries`, `bulk_requests`, `handler_failures`, `read_throttled`, `dead_letters` |
| Gauges | `lag_ms` |

### `SOC/AI` — from `ai-worker` (Compose profile `ai`)

No alarm and no dashboard widget uses this namespace.

| Kind | Metrics |
|---|---|
| Counters | `ai_completed`, `ai_failed`, `ai_timed_out`, `ai_retries`, `ai_duplicates`, `ai_bad_messages`, `ai_receive_errors`, `ai_input_tokens`, `ai_output_tokens`, `ai_unverified_citations`, `ai_enqueued`, `ai_enqueue_failures`, `ai_abandoned` |
| Gauges | `ai_queue_backlog` (not sent when the queue cannot be read) |

### `SOC/Reports` — from `report-worker` (Compose profile `reports`)

No alarm and no dashboard widget uses this namespace.

| Kind | Metrics |
|---|---|
| Counters | `reports_completed`, `reports_failed`, `report_retries`, `reports_scheduled`, `ticks`, `stat_failures`, `schedule_errors` |

## 6. Container health endpoints

Health endpoints are inside the containers. None is published on the host except the reverse proxy's HTTPS port. Docker runs each check every 15 seconds; `docker compose ps` shows the result.

| Service | Port | Paths | Unhealthy when (from the code) |
|---|---|---|---|
| `collector` | 9101 | `/healthz`, `/metrics` | `spool full: intake blocked`, or `spool write errors` |
| `kinesis-publisher` | 9102 | `/healthz`, `/metrics` | `delivery_status` is `blocked` (8 or more failed attempts in a row) or `error` |
| `detection-worker` | 9103 | `/healthz`, `/metrics` | `stream reads or processing are failing`, or `no successful stream read for 5 minutes` |
| `opensearch-indexer` | 9104 | `/healthz`, `/metrics` | `stream reads or indexing are failing`, or `no successful stream read for 5 minutes` |
| `ai-worker` (profile `ai`) | 9105 | `/healthz`, `/metrics` | `the queue has not been read successfully` |
| `report-worker` (profile `reports`) | 9106 | `/healthz`, `/metrics` | No scheduler tick for 20 minutes |
| `health-worker` | 9107 | `/healthz`, `/metrics` | No successful metric send for 5 intervals (5 minutes) |
| `backend` | 8000 | `/api/v1/health` | Database unreachable, or schema revision not `0005`. Answers `503 {"status":"unavailable"}` |
| `frontend` | 8080 | `/healthz` | nginx does not answer |
| `reverse-proxy` | 8443 in the container, 443 on the host's private address | `/healthz` (HTTPS) | nginx does not answer |

`/healthz` answers `200` when healthy and `503` when not, with `{"status": "<reason>"}`. `/metrics` answers JSON counters.

The one-shot jobs `db-migrate` (profile `migrate`) and `opensearch-setup` (profile `setup`) have no health endpoint.

The table in `docs/runbooks/README.md` lists the same ports, 9101 to 9107 and 8000.

State of every container:

```bash
docker compose ps
```

Read the metrics of a Python service. Replace the service name and port:

```bash
docker compose exec health-worker python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9107/metrics').read().decode())"
```

Check the frontend. Exit code 0 means healthy:

```bash
docker compose exec frontend wget -q -O /dev/null http://127.0.0.1:8080/healthz
```

Check the reverse proxy. Exit code 0 means healthy:

```bash
docker compose exec reverse-proxy wget -q --no-check-certificate -O /dev/null https://127.0.0.1:8443/healthz
```

There is no alarm on container health or restarts (NOT IMPLEMENTED). A container that restarts in a loop is seen only through the metric it stops sending.

## 7. The in-app Health page

The web interface has a Health page at `/health`. It needs the permission `dashboard.read`. It reads three API endpoints.

| Endpoint | Sign-in | Returns |
|---|---|---|
| `GET /api/v1/health` | No | `{"status":"ok"}` with `200`, or `{"status":"unavailable"}` with `503`. No details |
| `GET /api/v1/health/details` | Yes, `dashboard.read` | Component status, see below |
| `GET /api/v1/health/metrics` | Yes, `dashboard.read` | Infrastructure figures read from CloudWatch |

Fields of `/api/v1/health/details`:

| Field | Meaning |
|---|---|
| `version` | Application version |
| `database` | `ok`, `schema_revision`, `expected_schema_revision` (`0005`), `latency_ms`. `ok` is false when the revisions differ |
| `identity_provider` | `configured`: whether single sign-on settings are present. It does not test that the provider answers |
| `event_store` | `ok`, `detail`: whether OpenSearch answers |
| `ai_investigation` | `ok` is false when not enabled, or when a request has been `queued` for over 30 minutes. Also `queued`, `running`, `oldest_queued_seconds`, `last_completed_at` |
| `report_worker` | `ok` is false when not enabled, when the worker never reported, or when its heartbeat is older than 20 minutes. Also `heartbeat_age_seconds`, `queued`, `failed_24h`, `last_completed_at` |
| `stream_clients` | Open live-update connections |

`/api/v1/health/metrics` behaviour:

- It needs `SOC_MONITORED_RESOURCES` on the backend (Terraform output `monitored_resources_json`). If empty the API answers `503 metrics_not_configured`.
- If CloudWatch cannot be read the API answers `503 metrics_unavailable`.
- A metric with no data points is shown as "no data". Nothing is estimated.
- The answer is cached for one minute.
- It shows 27 figures in the groups Collector, Kinesis, S3 archive, Queues, Host, Database, Search and Application.

Limits of the Health page:

- It runs on the same host as everything else. If the host or the backend is down, the page is down. It is not a substitute for the CloudWatch alarms.
- Its warning and critical colours do **not** all match the alarm thresholds. Example: host CPU is warning at 80 % and critical at 95 % on the page, and the alarm is at 85 %. Only the spool figures (50 % and 80 %) match. Trust the alarm table in section 2.
- Whether the backend can reach CloudWatch from its container network is UNVERIFIED (see section 9).

## 8. Coverage against the required list

"Covered" means an alarm exists in Terraform. "Dashboard only" means the metric is charted but nothing notifies. All of it is NOT APPLIED.

| Required item | Status | Covered by |
|---|---|---|
| EC2 CPU | Covered | Alarm `soc-prod-host-cpu-high`; widget 16 |
| EC2 memory | Covered | Alarm `soc-prod-host-memory-high` on `SOC/Platform` `HostMemoryUsedPercent`; widget 17 |
| EBS usage | Partly covered | Root volume: `soc-prod-host-root-disk-high`. Application data volume: `soc-prod-host-data-disk-high`. Spool volume: only indirectly through `SpoolUtilization`. `SpoolFreeBytes` is published but has no alarm. A file-system usage alarm for the spool volume is NOT IMPLEMENTED |
| Collector spool | Covered | Alarms `soc-prod-collector-spool-warning` (50 %) and `soc-prod-collector-spool-critical` (80 %); widget 2 |
| Log ingestion rate | Partly covered | A full stop: `soc-prod-ingestion-stopped` and `soc-prod-collector-offline`. The rate itself: widget 1 (`PublishedEvents`) and widget 5, dashboard only. An alarm on a drop in rate is NOT IMPLEMENTED. An alarm per FortiAnalyzer is NOT IMPLEMENTED (no per-source metric is published) |
| Kinesis incoming records | Covered | Alarm `soc-prod-ingestion-stopped` on `IncomingRecords`; widget 5 |
| Kinesis throttling | Covered | Alarms `soc-prod-kinesis-write-throttled` and `soc-prod-kinesis-read-throttled`; widget 6 |
| Kinesis consumer lag | Covered | Alarms `soc-prod-kinesis-consumer-lag` (AWS metric) and `soc-prod-worker-lag` (from worker checkpoints); widget 7 |
| Firehose delivery failures | Covered | Alarm `soc-prod-archive-delivery-failed` on `DeliveryToS3.Success`; widget 9 |
| S3 archive delivery | Covered | Alarm `soc-prod-archive-delivery-delayed` on `DeliveryToS3.DataFreshness`; widgets 8 and 10. Objects under the error prefix `errors/raw/` have no alarm (NOT IMPLEMENTED); check them with `python -m soc_pipeline.verify` |
| OpenSearch health | Covered | Alarms `soc-prod-search-cluster-red`, `soc-prod-search-cluster-yellow`, `soc-prod-search-writes-blocked`; widget 11 |
| OpenSearch storage | Covered | Alarm `soc-prod-search-storage-low`; widget 12 |
| RDS CPU | Covered | Alarm `soc-prod-db-cpu-high`; widget 13 |
| RDS storage | Covered | Alarm `soc-prod-db-storage-low`; widget 14 |
| RDS connections | Covered | Alarm `soc-prod-db-connections-high`; widget 15 |
| SQS queue depth | Covered for the AI queue | Alarm `soc-prod-ai-queue-depth`; widget 19. Dead-letter queues: `soc-prod-ai-investigations-dlq-not-empty`, `soc-prod-report-ticks-dlq-not-empty`. Depth of the report queue itself: NOT IMPLEMENTED |
| SQS oldest message age | Covered, outside the monitoring module | Alarms `soc-prod-ai-investigations-backlog-age` (1800 s) and `soc-prod-report-ticks-backlog-age` (1200 s) in `modules/sqs`; widget 20 (AI queue) |
| Bedrock investigation failures | Covered at application level | Alarm `soc-prod-ai-investigation-failures`, counting `failed` and `timed_out` investigations; widget 21. No alarm on Bedrock or AgentCore service metrics (NOT IMPLEMENTED) |
| API availability | Covered from inside the host only | Alarm `soc-prod-api-unavailable`; widget 22. No probe through the reverse proxy or from outside the host (NOT IMPLEMENTED) |
| Frontend health | Covered from inside the host only | Alarm `soc-prod-frontend-unavailable`; widget 22. The reverse proxy on port 443, which is what users reach, has a Docker health check but no metric and no alarm (NOT IMPLEMENTED) |
| Authentication failures | Covered | Alarm `soc-prod-authentication-failures`; widget 23 |

### Also not monitored (not on the required list)

| Item | Status |
|---|---|
| EC2 status checks | NOT IMPLEMENTED. A dead host shows as `soc-prod-health-worker-silent` |
| RDS availability, failover events | NOT IMPLEMENTED. An unreachable database shows as `soc-prod-api-unavailable` |
| OpenSearch availability as seen by the API | NOT IMPLEMENTED as an alarm. Visible in `/api/v1/health/details`, field `event_store` |
| Container restarts and Docker health state | NOT IMPLEMENTED |
| Credential broker failures (`soc-credential-broker.service`) | NOT IMPLEMENTED. Visible in `journalctl` only |
| TLS certificate expiry (collector listener, reverse proxy) | NOT IMPLEMENTED |
| Suppressed alerts (alert storm) | NOT IMPLEMENTED as an alarm. Counter `alerts_suppressed` in `SOC/Detection` |
| Direct Connect | NOT IMPLEMENTED. This repository does not manage or monitor Direct Connect |
| Receiver figures (connections per FortiAnalyzer, rejected connections) | Not sent to CloudWatch. `/metrics` on port 9101 only |
| Missing notification recipients | An alarm with no subscriber notifies nobody. Nothing warns about this |

## 9. Open risks for monitoring itself

| Risk | Detail | Status |
|---|---|---|
| Metric publishing may not reach CloudWatch | `docker-compose.yml` passes the endpoint variables, `AWS_ENDPOINT_URL_CLOUDWATCH` among them, to every service that calls AWS (block `x-aws-endpoints`). That does not create a route: Terraform creates no interface endpoints by default (`interface_endpoint_services = []`) and VPC endpoint private DNS is off (`endpoint_private_dns_enabled = false`). Until the route to the AWS APIs is decided and the URLs are set in `/opt/soc/.env`, no custom metric is published; `health-worker-silent` and `collector-offline` then fire at once | Open decision. UNVERIFIED. Check at first deployment |
| No recipients by default | `operations_subscriptions = []` | Owner decision |
| Thresholds are untuned | All values are starting values | Tune after a measured baseline |

## 10. When an alarm fires

1. Read the alarm name. Find it in section 2 or 3.
2. Open the runbook in the last column.
3. If several alarms fire at once, start with [03 AWS outage](runbooks/03_AWS_Outage.md). If `health-worker-silent`, `api-unavailable` and `collector-offline` fire together, suspect the host: [11 EC2 rebuild](runbooks/11_EC2_Rebuild.md), Diagnose.
4. If no runbook is named, use [Troubleshooting](Troubleshooting.md).
5. Do not change infrastructure to silence an alarm. Any Terraform, IAM, security group or threshold change **REQUIRES APPROVAL** from the AWS account owner.
6. Record the start and end time in UTC. The gap checks in the runbooks need them.
