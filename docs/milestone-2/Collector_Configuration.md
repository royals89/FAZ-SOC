# Collector configuration and operation

Applies to the `collector` (receiver) and `kinesis-publisher` containers in `docker-compose.yml`. **Not yet run on a real host** — steps marked (untested) have only been syntax-checked.

## Environment variables

Set in `/etc/soc/collector.env` (no secrets, no AWS keys).

| Variable | Default | Used by | Meaning |
|---|---|---|---|
| `SOC_COLLECTOR_PORT` | — (required) | receiver | Listener port |
| `SOC_FAZ_SOURCES` | — (required) | receiver | JSON map of FAZ id to source CIDRs, e.g. `{"faz-dc1": ["10.10.5.20/32"]}` |
| `SOC_FRAMING` | `auto` | receiver | `auto`, `octet` or `lf` |
| `SOC_TLS_CERT`, `SOC_TLS_KEY` | unset | receiver | Server certificate and key (mounted under `/tls`) |
| `SOC_TLS_CLIENT_CA` | unset | receiver | If set, clients must present a certificate signed by this CA |
| `SOC_ALLOW_PLAINTEXT` | `false` | receiver | Must be `true` to listen without TLS |
| `SOC_MAX_MESSAGE_BYTES` | `262144` | receiver | Larger messages go to `deadletter/oversize-*` |
| `SOC_MAX_CONNECTIONS` | `64` | receiver | Connection cap |
| `SOC_SOCKET_RCVBUF` | `0` (OS default) | receiver | Kernel receive buffer per connection |
| `SOC_SPOOL_DIR` | `/var/lib/soc/spool` | both | Spool directory |
| `SOC_SPOOL_CAPACITY_BYTES` | `0` (volume size) | both | Capacity used for the percentage levels |
| `SOC_SPOOL_HARD_LIMIT_RATIO` | `0.95` | receiver | Intake blocks at this utilisation |
| `SOC_SPOOL_MIN_FREE_BYTES` | 1 GiB | receiver | Intake blocks below this free space |
| `SOC_SPOOL_SEGMENT_BYTES` | 64 MiB | receiver | Segment file size |
| `SOC_SPOOL_RETAIN_PUBLISHED_BYTES` | `0` | publisher | Keep this much already-published data for `rewind` |
| `SOC_KINESIS_STREAM` | — (required) | publisher | Stream name |
| `AWS_REGION` | `ap-south-1` | publisher | Region |
| `SOC_AWS_CREDENTIALS_FILE` | unset | publisher | Credential file written by the host broker |
| `SOC_PUBLISH_RATE_BYTES_PER_SEC`, `SOC_PUBLISH_RATE_RECORDS_PER_SEC` | `0` (off) | publisher | Rate limits |
| `SOC_BACKOFF_BASE_SECONDS`, `SOC_BACKOFF_CAP_SECONDS` | `0.2`, `30` | publisher | Retry backoff |
| `SOC_CLOUDWATCH_NAMESPACE` | unset | publisher | Publishes metrics when set (`SOC/Collector`) |

## Health and metrics

| Container | Endpoint | Healthy when |
|---|---|---|
| `collector` | `:9101/healthz`, `:9101/metrics` | Spool writable and not at hard limit |
| `kinesis-publisher` | `:9102/healthz`, `:9102/metrics` | Delivery status not `blocked` |

```bash
docker compose exec collector python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9101/metrics').read().decode())"
```

Metrics include: uptime, received events and bytes (total and per second), last event time overall and per FortiAnalyzer, spool pending/free bytes and level, blocked seconds, rejected connections, published events per second, failed and throttled records, retries, queue depth, last successful publish.

## Spool layout

| Path | Content |
|---|---|
| `seg-<n>.wal` | Event segments |
| `state/checkpoint.json` | Publisher position |
| `deadletter/oversize-*.bin` + `.json` | Messages above `SOC_MAX_MESSAGE_BYTES`, verbatim |
| `deadletter/unpublishable-<date>.ndjson` | Events too large for one Kinesis record |
| `quarantine/` | Sealed segments that failed checksum, with a sidecar describing where |

## Operations

Spool status:

```bash
docker compose exec kinesis-publisher python -m soc_collector.replay status
```

Re-publish retained segments from segment N (stop the publisher first; the tool refuses while it runs):

```bash
docker compose stop kinesis-publisher
```

```bash
docker compose run --rm kinesis-publisher soc_collector.replay rewind --seq N
```

```bash
docker compose start kinesis-publisher
```

Recover intact records from a quarantined segment and publish them:

```bash
docker compose run --rm kinesis-publisher soc_collector.replay salvage /spool/quarantine/seg-<n>.wal --publish
```

## Host credential broker (untested)

1. Copy `deployment/host/soc-credential-broker.sh` to `/opt/soc/bin/` (mode `0750`, root) and the `.service` / `.timer` units to `/etc/systemd/system/`.
2. Create `/etc/soc/broker.conf` with one line: `kinesis-publisher <collector-publisher role ARN from terraform output> 2002`.
3. Enable the timer:

```bash
systemctl daemon-reload
```

```bash
systemctl enable --now soc-credential-broker.timer
```

4. Verify: `/run/soc/creds/kinesis-publisher/credentials.json` exists with mode `0440 root:2002`.

Requires AWS CLI v2 on the host (not installed by the bootstrap yet).

## FortiAnalyzer side

Unchanged from `docs/milestone-0/03_FortiAnalyzer_Forwarding_Compatibility.md`. No FortiAnalyzer command is to be run until the listener, port and TLS decision are approved.

## Rollback

```bash
docker compose stop collector kinesis-publisher
```

The spool volume is untouched by a stop. Unpublished events stay on disk and are published at the next start.
