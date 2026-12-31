# 02 — Log ingestion interruption

Status: written from the code and Terraform in this repository. NOT TESTED against a deployed environment.

## Purpose

Find which stage of the pipeline stopped, then hand over to the runbook for that stage.

```
FortiAnalyzer -> Direct Connect -> collector -> spool -> kinesis-publisher -> Kinesis
                                                                               |-> Firehose -> S3 raw archive
                                                                               |-> detection-worker -> PostgreSQL, SNS
                                                                               |-> opensearch-indexer -> OpenSearch
```

## How you find out

- The collector-silent alarm.
- The per-FortiAnalyzer silence alarm (no events from one FortiAnalyzer for a period).
- The consumer-lag alarm for detection or indexing.
- The archive-freshness alarm.
- Analysts see no new events, or the interface shows event search as not available.

Alarm names: `soc-prod-collector-offline`, `soc-prod-ingestion-stopped`, `soc-prod-worker-lag`, `soc-prod-kinesis-consumer-lag`, `soc-prod-archive-delivery-delayed`. Names assume `environment = "prod"` (prefix `soc-<environment>-`); alarms are defined in `infrastructure/terraform/modules/monitoring` and notify the operations topic. They exist only after Terraform is applied (NOT APPLIED). Thresholds are starting values. There is no per-FortiAnalyzer silence alarm: the collector does not publish a per-source metric (NOT IMPLEMENTED). Use the Inventory page (last seen per firewall) to see which sources stopped.

## Impact

| Stage that stopped | Lost | Not lost |
|---|---|---|
| Before the collector (FortiAnalyzer, network) | Depends on FortiAnalyzer buffering, which is UNVERIFIED | Everything already received |
| Collector receiver | Same as above | Spool content |
| Publisher or Kinesis | Nothing while the spool has room (500 GB volume by default) | Events wait in the spool |
| Firehose | Nothing while Kinesis retention (default 168 hours) covers the gap | Detection and search continue |
| Detection worker | Nothing while Kinesis retention covers the gap. No detections or alerts during the stop | Archive and search continue |
| Indexer or OpenSearch | Nothing while Kinesis retention covers the gap. Search is stale | Detection and archive continue |

A consumer that stays down longer than the stream retention loses the unread events for that consumer. They remain in S3. Replay from S3 into the stream is possible with `soc_pipeline.replay` (see [06](06_Kinesis_Replay.md) section E; NOT TESTED against AWS).

## Diagnose

Work from left to right. Stop at the first stage that fails.

1. All containers:

```bash
docker compose ps
```

2. Is FortiAnalyzer sending? Receiver metrics:

```bash
docker compose exec collector python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9101/metrics').read().decode())"
```

- `received_events_per_sec` is zero and `faz_sources.<faz id>.connections` is zero: the problem is before the collector. Go to [04](04_Direct_Connect_Outage.md).
- `spool.blocked` is true: go to [05](05_Spool_Recovery.md).

3. Is the publisher delivering? Publisher metrics:

```bash
docker compose exec kinesis-publisher python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9102/metrics').read().decode())"
```

- `delivery_status` is `retrying`, `blocked` or `error`, or `queue_depth_bytes` keeps growing: go to [01](01_Collector_Failure.md), then [03](03_AWS_Outage.md).

4. Is the stream active? (NOT TESTED against AWS)

```bash
aws kinesis describe-stream-summary --stream-name <stream-name>
```

5. Is detection reading?

```bash
docker compose exec detection-worker python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9103/metrics').read().decode())"
```

Expect `events` rising, `lag_ms` near zero, `handler_failures` and `dead_letters` not rising.

6. Is the indexer reading?

```bash
docker compose exec opensearch-indexer python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9104/metrics').read().decode())"
```

Expect `indexed` rising and `lag_ms` near zero. If not, go to [08](08_OpenSearch_Recovery.md).

7. Consumer positions in the database:

```sql
SELECT consumer, shard_id, sequence_number, arrival_at, updated_at FROM stream_checkpoints;
```

`updated_at` should be recent for both `detection` and `indexer`.

8. Records the workers could not process:

```sql
SELECT consumer, reason, count(*) FROM pipeline_dead_letters GROUP BY 1, 2;
```

9. Is Firehose delivering? Go to [07](07_S3_Delivery_Failure.md).

10. Component view from the API (signed in, permission `dashboard.read`): `GET /api/v1/health/details`. It reports `database`, `event_store` and `ai_investigation`.

### Worker log messages

| Message | Meaning |
|---|---|
| `another '<consumer>' consumer is already running for <stream>` | A second copy was started. Only one instance per consumer may run |
| `... the stream appears to have been re-created` | Saved positions do not match the stream. See [06](06_Kinesis_Replay.md) |
| `handler failed for shard <id>; will retry from the checkpoint` | Processing failed (database or OpenSearch). The batch is read again |
| `configuration error: <NAME> is required` | A required setting is missing |

## Fix

Use the runbook for the failing stage:

| Finding | Runbook |
|---|---|
| No connection from FortiAnalyzer | [04 Direct Connect outage](04_Direct_Connect_Outage.md) |
| Receiver or publisher down or failing | [01 Collector failure](01_Collector_Failure.md) |
| Spool full, quarantine, dead letters | [05 Spool recovery](05_Spool_Recovery.md) |
| AWS API errors or timeouts on several services | [03 AWS outage](03_AWS_Outage.md) |
| Consumer behind or position invalid | [06 Kinesis replay](06_Kinesis_Replay.md) |
| Archive not growing | [07 S3 delivery failure](07_S3_Delivery_Failure.md) |
| Search stale or failing | [08 OpenSearch recovery](08_OpenSearch_Recovery.md) |
| Workers cannot reach the database | [10 RDS recovery](10_RDS_Recovery.md) |
| Host down | [11 EC2 rebuild](11_EC2_Rebuild.md) |

A worker that is simply stopped or unhealthy can be restarted. It continues after its saved position:

```bash
docker compose restart detection-worker
```

```bash
docker compose restart opensearch-indexer
```

After a restart the detection worker re-reads the previous hour to rebuild its counters. Detections found in that re-read are not reported again.

## Verify

- Receiver: `received_events_per_sec` above zero.
- Publisher: `delivery_status` is `ok`, `queue_depth_bytes` falling to near zero.
- Detection and indexer: `lag_ms` falling to near zero.
- `GET /api/v1/events/search?start=...&end=...` returns recent events with `backend: "opensearch"`.
- Archive: see the verification in runbook 07.

Then check for a gap. Events per FortiAnalyzer per hour in Athena (workgroup `soc-prod`; always filter on the partition columns):

```sql
SELECT faz_id, count(*) AS events, count(DISTINCT event_id) AS unique_events
FROM soc_prod.raw_events
WHERE year = '<yyyy>' AND month = '<mm>' AND day = '<dd>' AND hour = '<hh>'
GROUP BY faz_id;
```

Partition values are the time Firehose received the data (UTC), not the event time. Data that waited in the spool lands in later hours.

## Rollback / if it does not work

Restarting a container has no rollback. Do not delete checkpoints, spool files or indices to "unstick" the pipeline unless a specific runbook says so.

## Escalate to

- `<platform engineer>` if the failing stage cannot be identified.
- `<on-call SOC lead>` as soon as detection has had no new events for longer than the team accepts (no target is defined in this repository).
- `<FortiAnalyzer administrator>` and `<network team>` when the collector is healthy and nothing arrives.
