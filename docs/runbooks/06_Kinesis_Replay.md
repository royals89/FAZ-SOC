# 06 — Kinesis replay

Status: written from the code and Terraform in this repository. NOT TESTED against a deployed environment.

## Purpose

Read data from the Kinesis stream again, or catch up after a consumer was stopped.

What exists and what does not:

| Need | Mechanism | State |
|---|---|---|
| A worker was stopped and must catch up | Workers save a position per shard in the `stream_checkpoints` table and continue from it after a restart | Implemented. Tested against an emulated stream only |
| Rebuild the search index from the stream | Remove the `indexer` positions; the indexer reads again from the oldest record | Implemented by design (documents use the event ID, so replays overwrite). NOT TESTED against AWS |
| Run detection again over the stream | Remove the `detection` positions | Possible, with side effects. Read section C first |
| Send events into the stream again from the collector | `soc_collector.replay rewind` | Only for segments still in the spool. See [05](05_Spool_Recovery.md) section D |
| Replay from the S3 archive into the stream or into detection | — | NOT IMPLEMENTED |
| Make Firehose deliver older stream data again | — | No procedure in this repository. UNVERIFIED |

The stream keeps records for `var.kinesis_retention_hours` (default 168 hours). Nothing older can be replayed from the stream.

## How you find out

- The consumer-lag alarm for detection or indexing.
- A worker stops with the message `... the stream appears to have been re-created`.
- A decision after another incident: for example the index was lost (runbook 08).

Alarm names: `soc-prod-kinesis-consumer-lag`, `soc-prod-worker-lag`, `soc-prod-kinesis-read-throttled`, `soc-prod-kinesis-write-throttled`. Names assume `environment = "prod"` (prefix `soc-<environment>-`); alarms are defined in `infrastructure/terraform/modules/monitoring` and notify the operations topic. They exist only after Terraform is applied (NOT APPLIED). Thresholds are starting values.

## Impact

- While a consumer catches up, its output is late: detections and alerts are late, or search is stale.
- Replays produce duplicates of events that were already processed. Writes are idempotent: a detection has a unique key, an indexed document uses the event ID, an alert has a unique key per incident and channel. This claim rests on tests against emulated services, not on a real stream.
- Not lost: the S3 archive is written by Firehose and is not affected by consumer positions.
- If a consumer was stopped longer than the retention, the unread events are gone from the stream for that consumer. They remain in S3.

## Diagnose

Stream state and retention (NOT TESTED against AWS):

```bash
aws kinesis describe-stream-summary --stream-name <stream-name>
```

Saved positions:

```sql
SELECT consumer, shard_id, sequence_number, arrival_at, updated_at FROM stream_checkpoints;
```

`consumer` is `detection` or `indexer`. `arrival_at` is the stream arrival time of the last processed record. If `arrival_at` is older than the retention, data has been missed.

Worker lag:

```bash
docker compose exec detection-worker python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9103/metrics').read().decode())"
```

```bash
docker compose exec opensearch-indexer python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9104/metrics').read().decode())"
```

Read `lag_ms`, `handler_failures`, `read_throttled`, `iterator_expired`.

Worker logs:

```bash
docker compose logs --since 1h detection-worker
```

```bash
docker compose logs --since 1h opensearch-indexer
```

## Fix

### A. Catch up after a stop (normal case)

Start or restart the worker. It continues after its saved position. No other action.

```bash
docker compose up -d detection-worker opensearch-indexer
```

The detection worker first re-reads the previous hour to rebuild its counters. Detections found in that re-read are not reported again.

### B. Re-index the stream into OpenSearch

Use when the index was lost or is incomplete. This re-reads up to the full retention.

1. Stop the indexer.

```bash
docker compose stop opensearch-indexer
```

2. Remove the indexer positions. This is a deliberate change to stored state. Get agreement from `<platform engineer>`. Run as the break-glass database user (see the README):

```sql
DELETE FROM stream_checkpoints WHERE consumer = 'indexer' AND stream = '<stream-name>';
```

3. Confirm `SOC_STREAM_INITIAL_POSITION` is not set to `LATEST` for the indexer. The default `TRIM_HORIZON` starts at the oldest record. `LATEST` skips history.

4. Start the indexer.

```bash
docker compose start opensearch-indexer
```

Rollback note: the deleted positions cannot be restored. The only effect of losing them is a full re-read, which overwrites existing documents with the same content.

### C. Run detection again over the stream

Do this only on the decision of the `<on-call SOC lead>`.

Side effects to accept first:

- The detection worker keeps its window state in memory. A replay from the oldest record may trigger a rule on a different event than the first time. That produces a new detection key, so new detections, and in `enforce` mode new incidents and alerts, are possible.
- To avoid new incidents and alerts during a replay, run in `observe` mode. Detections recorded in `observe` mode are then treated as duplicates later and will not create incidents.
- Events older than a rule's window relative to the newest event are ignored for that rule.

Steps:

1. Stop the worker.

```bash
docker compose stop detection-worker
```

2. Set `SOC_DETECTION_MODE=observe` in the host environment if incidents and alerts must not be created.

3. Remove the detection positions (break-glass database user):

```sql
DELETE FROM stream_checkpoints WHERE consumer = 'detection' AND stream = '<stream-name>';
```

4. Start the worker.

```bash
docker compose up -d detection-worker
```

5. When `lag_ms` is near zero, set the mode back if it was changed, and recreate the container again.

### D. The stream was deleted and re-created under the same name

The worker refuses to guess a position and stops. After confirming that the stream really was re-created, delete that stream's rows and start the workers:

```sql
DELETE FROM stream_checkpoints WHERE stream = '<stream-name>';
```

Re-creating a stream is an infrastructure change. **REQUIRES APPROVAL from the AWS account owner.** Data that was only in the old stream is gone from the stream.

### E. Shard split or merge

The workers finish parent shards before reading child shards. This was tested against a stub only, not a real re-shard. Changing the shard count is a Terraform change: **REQUIRES APPROVAL from the AWS account owner.**

## Verify

- `lag_ms` falls to near zero for the worker that was replayed.
- `stream_checkpoints.updated_at` is recent for every shard.
- `handler_failures` and `dead_letters` are not rising.

```sql
SELECT consumer, reason, count(*) FROM pipeline_dead_letters GROUP BY 1, 2;
```

- For a re-index: `GET /api/v1/events/search?start=...&end=...` returns events for the whole 7-day range.
- For detection: detections per rule in the last day.

```sql
SELECT r.rule_key, count(*) FROM detection_results d
  JOIN detection_rule_versions v ON v.id = d.rule_version_id
  JOIN detection_rules r ON r.id = v.rule_id
 WHERE d.created_at > now() - interval '24 hours' GROUP BY 1 ORDER BY 2 DESC;
```

## Rollback / if it does not work

- Stopping a worker is always safe. Its position is kept.
- Deleted positions cannot be put back. Before deleting, save the current rows (the `SELECT` in Diagnose) in the incident record.
- If a replay floods alerts, the storm limit applies (see [12](12_Incident_Escalation.md)). Stop the worker and set `observe` mode.
- If a second copy of a worker is started by mistake it refuses to start (`another '<consumer>' consumer is already running`). That is expected.

## Escalate to

- `<platform engineer>` before deleting any position.
- `<on-call SOC lead>` before any detection replay, and when unread events have passed the retention.
- `<AWS account owner>` for any change to the stream.
