# Collector configuration

**Status: nothing is deployed.** The collector has run only in local tests with synthetic data. It has never run on the target host, received from a real FortiAnalyzer, or published to a real Kinesis stream. `docker-compose.yml` itself is NOT TESTED with a Docker daemon.

This is the consolidated settings reference for two containers built from one image: `collector` (the receiver) and `kinesis-publisher`. The lists were generated from `collector/soc_collector/config.py`, `receiver.py`, `publisher.py`, `awsauth.py` and `docker-compose.yml`.

Details: [`milestone-2/Collector_Configuration.md`](milestone-2/Collector_Configuration.md). Runbooks: [01 Collector failure](runbooks/01_Collector_Failure.md), [05 Spool recovery](runbooks/05_Spool_Recovery.md). FortiAnalyzer side: [`FortiAnalyzer_Forwarding.md`](FortiAnalyzer_Forwarding.md).

## 1. Where settings come from

| Layer | File | Notes |
|---|---|---|
| Host settings | `/opt/soc/.env` (template `deployment/compose/soc.env.example`) | Read by `docker compose`. No secrets and no AWS keys |
| Compose | `/opt/soc/docker-compose.yml` | Passes a fixed list of variables into each container |
| Code defaults | `collector/soc_collector/config.py` | Used when a variable is not passed |

Important: a container only sees the variables that `docker-compose.yml` lists for it. The column "Set from `.env`" below shows which ones that is. Any other variable keeps its code default unless the compose file is changed. A compose change is a reviewed change, not an operator action.

Two points to correct before first use (found when checking documents against code):

- Older documents name `/etc/soc/collector.env`. The compose file has no `env_file` entry and does not read it.
- The template shows `SOC_FAZ_SOURCES` as `<id>=<ip>,<id>=<ip>` and the TLS paths as "under /etc/soc/tls". The code requires JSON for `SOC_FAZ_SOURCES`, and this container sees the TLS directory at `/tls` (sections 2 and 3).

AWS credentials are not settings. The publisher reads short-lived credentials from a file written by the host credential broker. The receiver has no AWS permissions and no route to AWS.

## 2. Receiver (`collector` service)

| Variable | Default in code | Set from `.env` | Meaning |
|---|---|---|---|
| `SOC_COLLECTOR_PORT` | none, required | yes | TCP listener port. The receiver exits if it is missing |
| `SOC_FAZ_SOURCES` | none, required | yes | JSON object: FortiAnalyzer identifier to list of source CIDRs, e.g. `{"faz-dc1": ["10.1.2.3/32"]}`. Other sources are rejected. A zero-length prefix is refused |
| `SOC_FRAMING` | `auto` | yes | `auto`, `octet` or `lf` |
| `SOC_TLS_CERT` | unset | yes | Server certificate path inside the container. TLS is on when this and `SOC_TLS_KEY` are both set. Minimum TLS 1.2 |
| `SOC_TLS_KEY` | unset | yes | Private key path inside the container |
| `SOC_TLS_CLIENT_CA` | unset | yes | If set, clients must present a certificate signed by this CA |
| `SOC_ALLOW_PLAINTEXT` | `false` | yes | Must be `true` to listen without TLS. Otherwise the receiver exits when TLS is not configured |
| `SOC_SOCKET_RCVBUF` | `0` (OS default) | yes | Kernel receive buffer per connection, bytes |
| `SOC_LISTEN_HOST` | `0.0.0.0` | no | Listen address inside the container |
| `SOC_MAX_MESSAGE_BYTES` | `262144` | no | Larger messages are kept whole in `deadletter/` |
| `SOC_MAX_CONNECTIONS` | `64` | no | Connection limit |
| `SOC_READ_CHUNK_BYTES` | `262144` | no | Read size per connection |
| `SOC_SPOOL_LINGER_MS` | `2.0` | no | Wait before a spool write group is synced to disk |
| `SOC_HEALTH_HOST` | `127.0.0.1` | fixed `0.0.0.0` | Health listener address |
| `SOC_RECEIVER_HEALTH_PORT` | `9101` | no | Health listener port |
| `SOC_LOG_LEVEL` | `INFO` | no | Log level |

The compose file mounts the host directory `/etc/soc/tls` read-only at `/tls` in this container. `SOC_TLS_CERT` and `SOC_TLS_KEY` must therefore be paths under `/tls`.

## 3. Publisher (`kinesis-publisher` service)

| Variable | Default in code | Set from `.env` | Meaning |
|---|---|---|---|
| `SOC_KINESIS_STREAM` | none, required | yes | Stream name |
| `AWS_REGION` | `ap-south-1` | yes | Region |
| `SOC_KINESIS_ENDPOINT_URL` | unset | yes | Kinesis endpoint URL. Needed when the VPC endpoint has no private DNS |
| `SOC_AWS_CREDENTIALS_FILE` | unset | fixed `/run/creds/credentials.json` | Credential file from the host broker. Unset means the default SDK credential chain |
| `SOC_CLOUDWATCH_NAMESPACE` | unset | fixed `SOC/Collector` | Publishes metrics when set |
| `SOC_PUBLISH_RATE_BYTES_PER_SEC` | `0` (off) | yes | Client-side rate limit. Set to shards × 1 MiB/s or lower |
| `SOC_PUBLISH_RATE_RECORDS_PER_SEC` | `0` (off) | no | Client-side record rate limit |
| `SOC_KINESIS_MAX_RECORD_BYTES` | `262144` | no | Largest aggregated record |
| `SOC_KINESIS_MAX_REQUEST_RECORDS` | `500` | no | Records per request |
| `SOC_KINESIS_MAX_REQUEST_BYTES` | `4194304` | no | Bytes per request |
| `SOC_PUBLISH_WINDOW_BYTES` | `4194304` | no | Spool bytes read per publish window |
| `SOC_BACKOFF_BASE_SECONDS` | `0.2` | no | First retry delay |
| `SOC_BACKOFF_CAP_SECONDS` | `30.0` | no | Longest retry delay |
| `SOC_PUBLISH_IDLE_SECONDS` | `0.2` | no | Sleep when the spool is empty |
| `SOC_CLOUDWATCH_INTERVAL_SECONDS` | `60.0` | no | Metric publish interval |
| `SOC_HEALTH_HOST` | `127.0.0.1` | fixed `0.0.0.0` | Health listener address |
| `SOC_PUBLISHER_HEALTH_PORT` | `9102` | no | Health listener port |
| `SOC_LOG_LEVEL` | `INFO` | no | Log level |

The compose file also passes `AWS_ENDPOINT_URL_KINESIS`, `AWS_ENDPOINT_URL_CLOUDWATCH`, `AWS_ENDPOINT_URL_SQS`, `AWS_ENDPOINT_URL_SNS`, `AWS_ENDPOINT_URL_S3` and `AWS_ENDPOINT_URL_BEDROCK_AGENTCORE` to every AWS-calling service. The collector code does not read them. The publisher's CloudWatch client is created without an explicit endpoint, so for CloudWatch it relies on the SDK reading `AWS_ENDPOINT_URL_CLOUDWATCH`. This is NOT TESTED against AWS.

## 4. Spool (both services)

| Variable | Default in code | Set from `.env` | Meaning |
|---|---|---|---|
| `SOC_SPOOL_DIR` | `/var/lib/soc/spool` | fixed `/spool` | Spool directory. The host directory `/var/lib/soc/spool` is mounted at `/spool` |
| `SOC_SPOOL_SEGMENT_BYTES` | `67108864` (64 MiB) | no | Segment file size |
| `SOC_SPOOL_CAPACITY_BYTES` | `0` | no | Capacity for the fill levels. `0` means 95% of the filesystem size |
| `SOC_SPOOL_HARD_LIMIT_RATIO` | `0.95` | no | Intake blocks when pending data reaches this share of capacity |
| `SOC_SPOOL_MIN_FREE_BYTES` | `1073741824` (1 GiB) | no | Intake blocks at or below this free space |
| `SOC_SPOOL_RETAIN_PUBLISHED_BYTES` | `0` | yes (publisher only) | Keep this much already-published data for `rewind` |

Fill levels (`collector/soc_collector/spool.py`), as pending bytes ÷ capacity: `warning` at 0.60, `critical` at 0.75, `emergency` at 0.85, `full` at the hard limit. At `full` the receiver stops reading from FortiAnalyzer until space is free. Unpublished data is never deleted to make room. Retained (already published) segments are removed first under space pressure.

Spool layout and file formats: [`milestone-2/Collector_Configuration.md`](milestone-2/Collector_Configuration.md), section "Spool layout".

## 5. Spool sizing

**Measured in a sandbox with synthetic data** (4 CPUs, loopback network, in-memory stand-in for Kinesis). Not a production capacity statement. Source: [`milestone-9/Performance_Test_Report.md`](milestone-9/Performance_Test_Report.md).

| Measure | Value | Status |
|---|---|---|
| Baseline | 60 GB/day raw = 0.69 MB/s; about 990 events/s at 700 bytes | Assumption |
| Spool bytes per raw byte, 700-byte events | 1.41 (2.83 GB spool for 2.0 GB raw) | VERIFIED (sandbox, `make perf-outage`) |
| Extra bytes per event in the spool | about 290 | VERIFIED (sandbox) |
| Events lost in the outage test | 0 of 2,868,500; none delivered twice | VERIFIED (sandbox) |
| Drain rate after recovery, no Kinesis limit | 189 MB/s | VERIFIED (sandbox) |
| Five-day backlog (300 GB raw) | about 424 GB of spool at 700 bytes per event | EXTRAPOLATED, not measured |
| Five-day backlog at 330 bytes per event | about 565 GB (ratio about 1.9): does **not** fit | EXTRAPOLATED |
| Break-even mean event size for a 500 GB volume | about 500 bytes | EXTRAPOLATED |
| Time to clear a five-day backlog | 36.6 h at 4 shards, 22.2 h at 6 (Terraform default), 15.9 h at 8 | EXTRAPOLATED; assumes even spread over shards. UNVERIFIED |
| Collector killed mid-stream | 500 events sent but not stored (one sender write) | VERIFIED (sandbox) |

Intake rates measured in the same sandbox (0 events lost at every level): 990 events/s at 1×, 4,952 at 5×, 9,905 at 10×, 35,685 unthrottled.

The spool volume is `spool_volume_gb` in Terraform, default 500. The report and the variable description state 475 GB usable (95% of 500). The code is stricter by default: capacity is 95% of the filesystem and intake blocks at 95% of that capacity, which is about 90% of the filesystem. The 424 GB figure still fits, with less margin than the report states. Re-check the size against the real mean event size before go-live. The real mean event size is UNVERIFIED (no FortiAnalyzer sample logs).

## 6. Health endpoints

The ports are inside the containers. They are not published on the host.

| Service | Port | Path | Result |
|---|---|---|---|
| `collector` | 9101 | `/healthz` | 200 when healthy. 503 when the spool is full (`spool full: intake blocked`) or has write errors |
| `collector` | 9101 | `/metrics` | JSON metrics |
| `kinesis-publisher` | 9102 | `/healthz` | 200 when delivery status is `ok`, `idle` or `retrying`. 503 otherwise |
| `kinesis-publisher` | 9102 | `/metrics` | JSON metrics |

Receiver metrics:

```bash
docker compose exec collector python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9101/metrics').read().decode())"
```

Publisher metrics:

```bash
docker compose exec kinesis-publisher python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9102/metrics').read().decode())"
```

## 7. Metrics

| Source | Main fields |
|---|---|
| Receiver `/metrics` | `received_events_total`, `received_bytes_total`, `received_events_per_sec`, `received_bytes_per_sec`, `last_event_received_ts`, `rejected_connections_total`, `oversize_messages_total`, `truncated_messages_total`, `connection_resets_total`, `messages_without_devid_total`, `active_connections`, `faz_sources` (per FortiAnalyzer: connections, events, bytes, last event, last connect, last disconnect), `spool` (level, pending, free, `blocked`, `blocked_seconds_total`, `write_errors_total`) |
| Publisher `/metrics` | `published_events_total`, `published_records_total`, `published_bytes_total`, `published_events_per_sec`, `put_requests_total`, `failed_records_total`, `throttled_records_total`, `retries_total`, `request_errors_total`, `rate_limited_seconds_total`, `last_success_ts`, `last_error`, `delivery_status`, `consecutive_failures`, `dead_lettered_total`, `quarantined_segments_total`, `checkpoint`, `queue_depth_bytes`, `spool` |
| CloudWatch, namespace `SOC/Collector` (publisher, every 60 s) | `PublishedEvents`, `PublishedBytes`, `FailedRecords`, `Retries`, `SpoolPendingBytes`, `SpoolUtilization`, `SpoolFreeBytes`, `DeadLettered`, `SecondsSinceLastPublish` |

The receiver sends nothing to CloudWatch. Receiver-only values, such as per-FortiAnalyzer last event time, are visible only on its `/metrics` endpoint. A failure to publish CloudWatch metrics never affects delivery. Alarms on these metrics: [`Monitoring_Runbook.md`](Monitoring_Runbook.md) (NOT APPLIED).

## 8. Replay and status commands

Tool: `collector/soc_collector/replay.py`. It has four subcommands and one global option, `--dir` (default: `SOC_SPOOL_DIR`). Full procedures and when to use each: [runbook 05](runbooks/05_Spool_Recovery.md).

| Subcommand | Arguments | What it does |
|---|---|---|
| `status` | none | Prints spool statistics, the publisher position, each segment as `published` or `pending`, and the quarantine and dead-letter file lists |
| `rewind` | `--seq N` (required) | Moves the publisher position back to retained segment N. Fails if the segment is not on disk or the publisher is running |
| `salvage` | `FILE`, optional `--publish` | Recovers intact records from a damaged segment. Dry run without `--publish` |
| `deadletter-export` | none | Writes dead-lettered events that were too large for one Kinesis record to standard output, one JSON line each |

Show the spool status:

```bash
docker compose exec kinesis-publisher python -m soc_collector.replay status
```

`rewind` and `salvage --publish` take the publisher lock. Stop the publisher first:

```bash
docker compose stop kinesis-publisher
```

Replay retained segments from segment N:

```bash
docker compose run --rm kinesis-publisher soc_collector.replay rewind --seq N
```

Check what can be recovered from a quarantined segment (dry run):

```bash
docker compose run --rm kinesis-publisher soc_collector.replay salvage /spool/quarantine/seg-<n>.wal
```

Start the publisher again:

```bash
docker compose start kinesis-publisher
```

Replayed events keep their original event ID. Downstream consumers treat them as duplicates. `rewind` only works for segments still on disk, so it needs `SOC_SPOOL_RETAIN_PUBLISHED_BYTES` above 0 beforehand. Older data comes from the Kinesis stream or the S3 archive: [runbook 06](runbooks/06_Kinesis_Replay.md).

All of these commands are VERIFIED in local tests only (`make collector-test`). They are NOT TESTED on a host with Docker Compose.

## 9. Open items

| Item | Status |
|---|---|
| Values for `SOC_COLLECTOR_PORT` and `SOC_FAZ_SOURCES` | Open decision; see [`FortiAnalyzer_Forwarding.md`](FortiAnalyzer_Forwarding.md) |
| Collector TLS certificate and its trust by FortiAnalyzer | UNVERIFIED |
| Real mean event size, and the spool volume size that follows | UNVERIFIED |
| Run on the target host and in AWS | NOT PERFORMED |
