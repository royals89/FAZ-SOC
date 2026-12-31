# 08 — OpenSearch recovery

Status: written from the code and Terraform in this repository. NOT TESTED against a deployed environment.

## Purpose

Restore event search. OpenSearch holds a 7-day searchable copy of events in daily indices `soc-events-YYYY.MM.DD`. It is written by the `opensearch-indexer` container and read by the `backend` API and by the AI agent.

OpenSearch is not the system of record. The S3 archive is.

## How you find out

- The search-unavailable alarm or the domain-health alarm (cluster status, free storage).
- The indexer-lag alarm.
- The interface shows event search as not available. The API answers `503 event_store_unavailable`, or `503 event_store_not_configured` if `SOC_OPENSEARCH_ENDPOINT` is empty.
- `GET /api/v1/health/details` shows `event_store.ok: false`.
- The `opensearch-indexer` container is unhealthy.

Alarm names: `soc-prod-search-cluster-red`, `soc-prod-search-cluster-yellow`, `soc-prod-search-storage-low`, `soc-prod-search-writes-blocked`, `soc-prod-worker-lag`. Names assume `environment = "prod"` (prefix `soc-<environment>-`); alarms are defined in `infrastructure/terraform/modules/monitoring` and notify the operations topic. They exist only after Terraform is applied (NOT APPLIED). Thresholds are starting values.

## Impact

- Lost: nothing permanent. Events are in the Kinesis stream (default 168 hours) and in S3 (90 days).
- Analysts cannot search events, or results are stale.
- AI investigations still run, but the search tools return an error and the result lists missing evidence.
- Not affected: collection, the archive, detection, incidents and alerts. Detection has no OpenSearch dependency.
- The stream retention (168 hours) and the search window (7 days) are the same length. If the indexer is down for days, the oldest unread events leave the stream before they are indexed. They stay in S3. There is no tool in this repository that indexes from S3.

## Diagnose

Domain state (NOT TESTED against AWS):

```bash
aws opensearch describe-domain --domain-name <domain-name>
```

Check `Processing`, `UpgradeProcessing`, the endpoint, and the cluster configuration.

Indexer:

```bash
docker compose ps opensearch-indexer
```

```bash
docker compose logs --since 30m opensearch-indexer
```

```bash
docker compose exec opensearch-indexer python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9104/metrics').read().decode())"
```

Read:

- `indexed` rising: indexing works.
- `lag_ms`: how far behind the stream.
- `handler_failures` rising: bulk requests are failing and batches are re-read.
- `item_retries` rising: OpenSearch is overloaded and rejects part of each request.
- `rejected` and `dead_letters` rising: documents are refused for a reason other than overload.

Rejected documents (event ID and reason only):

```sql
SELECT consumer, reason, count(*) FROM pipeline_dead_letters WHERE consumer = 'indexer' GROUP BY 1, 2;
```

Indexer credentials:

```bash
ls -l /run/soc/creds/opensearch-indexer/credentials.json
```

```bash
journalctl -u soc-credential-broker.service --since "1 hour ago"
```

Domain logs are in the CloudWatch log groups `/soc/<environment>/opensearch/application` and `/soc/<environment>/opensearch/audit`:

```bash
aws logs tail /soc/<environment>/opensearch/application --since 1h
```

### Likely causes

| Sign | Likely cause |
|---|---|
| `403` in the indexer log | Role mapping missing in OpenSearch (set-up not run or lost), or the IAM policy path does not match. The IAM resource paths for OpenSearch requests are UNVERIFIED |
| Timeouts | Security group, domain processing a change, or a service event |
| `item_retries` high, `lag_ms` growing | Domain too small for the load. Sizing is a hypothesis, never measured |
| Index template or retention policy missing | Set-up not run after the domain was created or re-created |
| Storage full | The 7-day retention policy is not deleting old indices. Deletion after 7 days was never observed in a test |

## Fix

1. Indexer stopped or unhealthy, domain healthy: restart it. It continues after its saved position and documents use the event ID, so nothing is duplicated.

```bash
docker compose restart opensearch-indexer
```

2. Credential problem: run the broker once and check `/etc/soc/broker.conf` has a line for `opensearch-indexer`.

```bash
systemctl start soc-credential-broker.service
```

3. Template, retention policy or access roles missing: run the one-shot set-up again. It is safe to repeat. Set `SOC_INDEXER_ROLE_ARN` and `SOC_READER_ROLE_ARN` first (Terraform output `function_role_arns`, keys `opensearch-indexer` and `backend`; add the output `ai_agent_role_arn` after the backend role, comma separated, if AI is in use). It needs a `opensearch-admin` line in `/etc/soc/broker.conf`.

```bash
docker compose --profile setup run --rm opensearch-setup --security
```

This changes configuration inside the OpenSearch domain (index template `soc-events`, policy `soc-events-retention`, roles `soc_indexer` and `soc_reader`). Agree it with `<platform engineer>`.

4. Domain degraded because of a service event: wait ([03](03_AWS_Outage.md)). The indexer retries by itself.

5. Domain too small, storage full, or node failure that does not heal: resizing or replacing the domain is a Terraform change (`opensearch_data_instance_type`, `opensearch_data_instance_count`, `opensearch_volume_size_gb`). **REQUIRES APPROVAL from the AWS account owner.**

6. Domain lost or re-created (**REQUIRES APPROVAL from the AWS account owner**; destroying a domain deletes the 7-day search copy, which can be rebuilt only from what the stream still holds):

   1. Set `SOC_OPENSEARCH_ENDPOINT` to `https://<Terraform output opensearch_endpoint>` in the host environment.
   2. Run the set-up job (step 3).
   3. Re-index from the stream: [06 Kinesis replay](06_Kinesis_Replay.md) section B.
   4. Recreate the `backend` and `opensearch-indexer` containers so they use the new endpoint:

```bash
docker compose up -d backend opensearch-indexer
```

7. To take load off a struggling domain, the stored raw message can be switched off for new documents with `SOC_INDEX_STORE_RAW=false` and a recreate of the indexer. Analysts then no longer see the original message in search. Decision of `<on-call SOC lead>`.

## Verify

- Indexer metrics: `indexed` rising, `lag_ms` falling to near zero, `handler_failures` flat.
- `GET /api/v1/health/details` shows `event_store.ok: true`.
- `GET /api/v1/events/search?start=...&end=...` returns `backend: "opensearch"` and recent events.
- After a re-index: a search for a time range several days back returns events.

```bash
docker compose ps opensearch-indexer backend
```

## Rollback / if it does not work

- Restarting the indexer and re-running the set-up job have no rollback and need none.
- **Do not delete indices by hand** to free space unless `<on-call SOC lead>` and `<platform engineer>` agree. A deleted day can be re-indexed only while the stream still holds it. There is no rollback after that.
- If search cannot be restored quickly, stop the indexer so it does not add load. Detection is not affected:

```bash
docker compose stop opensearch-indexer
```

Remember the stream retention: an indexer stopped for longer than 168 hours misses events.

- Analysts can still query history through Athena on the archive (workgroup `soc-prod`, table `soc_prod.raw_events`). Always filter on the partition columns.

## Escalate to

- `<platform engineer>` for indexer errors, role mapping and set-up.
- `<AWS account owner>` for any change to the domain, and to open an AWS Support case.
- `<on-call SOC lead>` when search is unavailable or stale for analysts.
