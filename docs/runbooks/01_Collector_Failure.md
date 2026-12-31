# 01 — Collector failure

Status: written from the code and Terraform in this repository. NOT TESTED against a deployed environment.

## Purpose

Restore the two collector containers on the shared host:

- `collector` — the receiver. Accepts syslog from FortiAnalyzer and writes it to the spool.
- `kinesis-publisher` — reads the spool and sends to Kinesis.

## How you find out

- The collector-silent alarm (no events published for a period).
- The spool-utilisation alarm, if the publisher is down while the receiver still works.
- The publisher-failure alarm (failed records or retries rising).
- `docker compose ps` shows `collector` or `kinesis-publisher` as unhealthy, restarting or exited.
- Analysts report no new events in the interface.

Alarm names: `soc-prod-collector-offline`, `soc-prod-collector-spool-warning`, `soc-prod-collector-spool-critical`, `soc-prod-collector-dead-letters`, `soc-prod-ingestion-stopped`. Names assume `environment = "prod"` (prefix `soc-<environment>-`); alarms are defined in `infrastructure/terraform/modules/monitoring` and notify the operations topic. They exist only after Terraform is applied (NOT APPLIED). Thresholds are starting values.

The publisher sends these CloudWatch metrics in namespace `SOC/Collector`: `PublishedEvents`, `PublishedBytes`, `FailedRecords`, `Retries`, `SpoolPendingBytes`, `SpoolUtilization`, `SpoolFreeBytes`, `DeadLettered`, `SecondsSinceLastPublish`. The receiver sends no CloudWatch metrics.

## Impact

| Failure | Lost | Not lost |
|---|---|---|
| Receiver down | FortiAnalyzer cannot deliver. Whether FortiAnalyzer buffers and re-sends is UNVERIFIED. Data in transit when the receiver was killed is lost (measured in synthetic tests: about one sender batch at normal rate) | Everything already in the spool |
| Publisher down, receiver up | Nothing, while the spool has room | Events keep arriving and are stored in the spool. They are published when the publisher returns |
| Both down | Same as receiver down | Spool content. A stop does not touch the spool volume |

Detection, search and the archive receive no new events until publishing resumes.

## Diagnose

Container state:

```bash
docker compose ps collector kinesis-publisher
```

Receiver log:

```bash
docker compose logs --since 30m collector
```

Publisher log:

```bash
docker compose logs --since 30m kinesis-publisher
```

Receiver metrics:

```bash
docker compose exec collector python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9101/metrics').read().decode())"
```

Read in the output:

- `faz_sources.<faz id>.connections`, `last_event_ts`, `last_connect_ts`, `last_disconnect_ts` — is each FortiAnalyzer connected and sending.
- `rejected_connections_total` — a rising value means a source address is not in `SOC_FAZ_SOURCES`, or the connection limit is reached.
- `spool.blocked`, `spool.level`, `spool.write_errors_total`.

Publisher metrics:

```bash
docker compose exec kinesis-publisher python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9102/metrics').read().decode())"
```

Read in the output:

- `delivery_status` — `ok`, `idle`, `retrying`, `blocked` (8 or more failed attempts in a row) or `error`.
- `last_error`, `last_error_ts`, `consecutive_failures`, `throttled_records_total`.
- `queue_depth_bytes` and `spool.level`.

Spool status:

```bash
docker compose exec kinesis-publisher python -m soc_collector.replay status
```

Disk:

```bash
df -h /var/lib/soc/spool
```

Publisher credentials (written by the host credential broker every 15 minutes):

```bash
ls -l /run/soc/creds/kinesis-publisher/credentials.json
```

```bash
systemctl status soc-credential-broker.timer
```

```bash
journalctl -u soc-credential-broker.service --since "1 hour ago"
```

Kinesis stream state (NOT TESTED against AWS):

```bash
aws kinesis describe-stream-summary --stream-name <stream-name>
```

### What the log messages mean

| Message | Cause |
|---|---|
| `missing required setting SOC_COLLECTOR_PORT` (or `SOC_FAZ_SOURCES`, `SOC_KINESIS_STREAM`) | Environment not passed to the container |
| `TLS is not configured (SOC_TLS_CERT/SOC_TLS_KEY). Plain TCP must be enabled explicitly ...` | Certificate or key missing under `/etc/soc/tls`, or the variables are empty |
| `rejected connection from unregistered source <ip>` | Source address not in `SOC_FAZ_SOURCES` |
| `PutRecords: N of M records not confirmed (...)` | Kinesis call failed. The error code is in the message |
| `publisher loop error; retrying` | Unexpected error in the publisher loop. Read the traceback |

## Fix

1. A container exited or is unhealthy: restart only that container.

```bash
docker compose restart collector
```

```bash
docker compose restart kinesis-publisher
```

2. The publisher reports access or credential errors: run the broker once, then check the file time.

```bash
systemctl start soc-credential-broker.service
```

If the broker logs `ERROR: assume-role failed for kinesis-publisher`, the host cannot assume the role. Check `/etc/soc/broker.conf` (line format: `kinesis-publisher <collector-publisher role ARN> 2002`). Any IAM change is a change to infrastructure: **REQUIRES APPROVAL from the AWS account owner**.

3. The publisher cannot reach Kinesis (timeouts): go to [03 AWS outage](03_AWS_Outage.md). Check `SOC_KINESIS_ENDPOINT_URL` in `/etc/soc/collector.env` if the VPC endpoints have private DNS off.

4. The publisher is throttled (`throttled_records_total` rising): it retries by itself. Do not restart it. Changing the shard count is a Terraform change: **REQUIRES APPROVAL from the AWS account owner**.

5. The spool is full or has write errors: go to [05 Spool recovery](05_Spool_Recovery.md).

6. The receiver runs but no FortiAnalyzer is connected: go to [04 Direct Connect outage](04_Direct_Connect_Outage.md).

7. The host itself is down: go to [11 EC2 rebuild](11_EC2_Rebuild.md).

## Verify

```bash
docker compose ps collector kinesis-publisher
```

Both show `healthy`.

- Receiver metrics: `received_events_per_sec` above zero, `faz_sources.<faz id>.connections` at least 1 for each FortiAnalyzer.
- Publisher metrics: `delivery_status` is `ok`, `published_events_per_sec` above zero, `queue_depth_bytes` falling.
- After the Firehose buffering interval (default 300 seconds) new objects appear in the archive. See [07 S3 delivery failure](07_S3_Delivery_Failure.md) for the check.

## Rollback / if it does not work

- A restart changes nothing on disk. There is nothing to roll back.
- If a new image caused the failure, set `SOC_IMAGE_TAG` back to the previous tag and recreate the two containers:

```bash
docker compose up -d collector kinesis-publisher
```

- To stop both without losing spooled data:

```bash
docker compose stop collector kinesis-publisher
```

Unpublished events stay on disk and are published at the next start. While the receiver is stopped FortiAnalyzer cannot deliver.

- Do not delete files under `/var/lib/soc/spool` to "reset" the collector. See runbook 05.

## Escalate to

- `<platform engineer>` if a restart does not restore both containers.
- `<AWS account owner>` for any IAM, Kinesis or endpoint change.
- `<FortiAnalyzer administrator>` if the receiver is healthy but a FortiAnalyzer does not reconnect. FortiAnalyzer-side step — performed by the FortiAnalyzer administrator; exact procedure UNVERIFIED in this project (see docs/milestone-0). Outcome needed: log forwarding to the collector address and port is enabled and connected.
- `<on-call SOC lead>` when ingestion has been down long enough that detection coverage is affected.
