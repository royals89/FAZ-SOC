# Detection, indexing and alerting — operations

Nothing described here has been deployed. Commands that touch AWS need your approval first.

## Services

| Service | Reads | Writes | Health |
|---|---|---|---|
| `detection-worker` | Kinesis stream | PostgreSQL (detections, incidents, alert queue, checkpoints), SNS | `:9103/healthz`, `:9103/metrics` |
| `opensearch-indexer` | Kinesis stream | OpenSearch (`soc-events-YYYY.MM.DD`), PostgreSQL (checkpoints, dead letters) | `:9104/healthz`, `:9104/metrics` |
| `opensearch-setup` (one-shot) | — | OpenSearch index template, retention policy, access roles | exit code |

The two workers are independent consumers with their own positions. If OpenSearch is down, detection continues. Neither waits for AI.

## Settings

| Variable | Service | Default | Meaning |
|---|---|---|---|
| `SOC_KINESIS_STREAM`, `AWS_REGION` | both | required | stream to read |
| `SOC_DB_HOST`, `SOC_DB_USER` (`soc_worker` for detection, `soc_indexer` for the indexer since Milestone 9), `SOC_DB_AUTH=iam` | both | set in compose | database login (IAM token, TLS verified) |
| `SOC_DETECTION_MODE` | detection | `observe` | `observe`: record detections only. `enforce`: also create incidents and alerts |
| `SOC_ALERT_TOPIC_ARN` | detection | empty | SNS topic for alerts. Empty: alerts are recorded as `suppressed`, nothing is sent |
| `SOC_ALERT_ESCALATION_TOPIC_ARN` | detection | empty | SNS topic for escalations. Empty: no escalation |
| `SOC_ALERT_MIN_SEVERITY` | detection | `high` | lowest incident severity that alerts |
| `SOC_ALERT_MAX_PER_10MIN` | detection | `30` | storm cap; beyond it alerts are recorded as suppressed and one "alert storm" notice is sent |
| `SOC_ESCALATE_CRITICAL_MINUTES` / `SOC_ESCALATE_HIGH_MINUTES` | detection | `15` / `60` | escalate incidents still `new` and unassigned after this long |
| `SOC_DETECTION_MAX_KEYS` | detection | `100000` | cap on tracked correlation keys (oldest dropped, counted) |
| `SOC_STREAM_INITIAL_POSITION` | both | `TRIM_HORIZON` | where to start with no saved position (`LATEST` skips history) |
| `SOC_OPENSEARCH_ENDPOINT` | indexer, setup, backend | required / empty | `https://<domain endpoint>` |
| `SOC_INDEX_STORE_RAW` | indexer | `true` | keep the original message in the index (stored, not searchable) |
| `SOC_INDEX_SHARDS`, `SOC_INDEX_REPLICAS` | setup | `3`, `1` | per daily index. UNVERIFIED sizing |

No credentials are configured anywhere: each container gets short-lived credentials for its own IAM role from the host credential broker (`/etc/soc/broker.conf` needs one line each for `detection-worker`, `opensearch-indexer`, `opensearch-admin`).

## First-time set-up (after Terraform is approved and applied)

1. Database: run the migration job, then `database/roles.sql` as before (it now also creates `soc_worker`; since Milestone 9 the indexer has its own role `soc_indexer`, so run `roles.sql` again after upgrading).

```bash
docker compose --profile migrate run --rm db-migrate
```

2. OpenSearch: apply the index template, the 7-day retention policy and the two access roles. Set `SOC_INDEXER_ROLE_ARN` and `SOC_READER_ROLE_ARN` (Terraform output `function_role_arns`, keys `opensearch-indexer` and `backend`) first.

```bash
docker compose --profile setup run --rm opensearch-setup --security
```

3. Start the workers in `observe` mode.

```bash
docker compose up -d detection-worker opensearch-indexer
```

## Verify

```bash
docker compose exec detection-worker python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9103/metrics').read().decode())"
```

Expect `events` rising, `lag_ms` near zero, `handler_failures` and `dead_letters` not rising, `mode` as configured. In the database:

```sql
SELECT consumer, shard_id, sequence_number, arrival_at, updated_at FROM stream_checkpoints;
SELECT r.rule_key, count(*) FROM detection_results d
  JOIN detection_rule_versions v ON v.id = d.rule_version_id JOIN detection_rules r ON r.id = v.rule_id
 WHERE d.matched_at > now() - interval '24 hours' GROUP BY 1 ORDER BY 2 DESC;
SELECT consumer, reason, count(*) FROM pipeline_dead_letters GROUP BY 1, 2;
SELECT status, event_type, count(*) FROM notification_records GROUP BY 1, 2;
```

Search: `GET /api/v1/events/search?start=...&end=...` returns `backend: "opensearch"`; `GET /api/v1/health` shows `event_store.ok: true`.

## Going from observe to enforce

1. Run in `observe` on real logs. Review `detection_results` per rule; tune thresholds; disable noisy rules (`UPDATE detection_rules SET enabled = false WHERE rule_key = '...'`, or `PATCH /api/v1/detections/rules/{id}` as an administrator; picked up within 30 seconds).
2. Record what was validated in each rule file (`validation`).
3. Decide alert recipients and add SNS subscriptions (Terraform `alert_subscriptions`, `escalation_subscriptions`). None exist by default.
4. Set `SOC_DETECTION_MODE=enforce` and `SOC_ALERT_TOPIC_ARN`, restart `detection-worker`.

Rollback: set `SOC_DETECTION_MODE=observe` and restart. Existing incidents stay; no new ones are created.

## Behaviour to know

| Situation | What happens |
|---|---|
| Worker restart | Continues after its saved position. The detection worker first re-reads the previous hour to rebuild its counters; anything found in that replay is not reported again |
| Database unavailable | Detections found are held in memory, the stream position does not advance, the batch is retried. After a crash in this state the events are read again |
| OpenSearch unavailable or overloaded | Indexer retries, then fails the batch and re-reads it; indexing uses the event ID as document ID, so replays overwrite |
| Document rejected by OpenSearch (not overload) | Recorded in `pipeline_dead_letters` (event ID and reason, no log content), indexing continues |
| Unreadable record on the stream | Recorded in `pipeline_dead_letters`, processing continues |
| Second copy of a worker started | Refuses to start (database advisory lock); one instance per consumer |
| Stream deleted and re-created with the same name | Worker stops with "stream appears to have been re-created". After confirming, delete that consumer's rows: `DELETE FROM stream_checkpoints WHERE stream = '<name>';` |
| Events arriving late | Counted on their event time when it has a time zone and is within 24 hours before / 5 minutes after receipt; otherwise on receive time. Events older than the rule window are ignored for that rule and counted (`engine_late_events`) |
| Shard split or merge | Parent shards are finished before child shards start. Tested against a stub only, not a real re-shard |
| More than 30 alerts in 10 minutes | Further alerts are recorded as `suppressed`; one "alert storm" message is sent; incidents are still created |
| SNS publish fails | Retried with increasing delay up to 8 attempts, then marked `failed` |

## Delivery guarantee

At-least-once from the stream, with idempotent writes: a detection has a unique key (rule, correlation values, triggering event), an indexed document has the event ID as its ID, an alert has a unique key per incident and channel. **Not proven by measurement on a real stream**; the claim rests on the tests listed in the milestone report.

Known gap: if the worker is stopped for longer than the stream retention (7 days by default), unread events are gone from the stream. They remain in the S3 archive, but replay from S3 into detection is NOT IMPLEMENTED.
