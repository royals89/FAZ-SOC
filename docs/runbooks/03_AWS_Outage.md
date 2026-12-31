# 03 — AWS outage

Status: written from the code and Terraform in this repository. NOT TESTED against a deployed environment.

## Purpose

Decide what to do when an AWS service in ap-south-1, or the host's Availability Zone, is degraded. Mostly: confirm it is AWS, let the platform buffer, watch the buffers, and do not make it worse.

## How you find out

- Several alarms at once: collector-silent, consumer-lag, archive-freshness, database-unavailable, search-unavailable.
- Publisher or worker logs show timeouts or service errors on more than one AWS service.
- AWS Health reports an event for ap-south-1.

Alarm names: `soc-prod-collector-offline`, `soc-prod-worker-lag`, `soc-prod-archive-delivery-delayed`, `soc-prod-search-cluster-red`, `soc-prod-api-unavailable`, `soc-prod-health-worker-silent`. Names assume `environment = "prod"` (prefix `soc-<environment>-`); alarms are defined in `infrastructure/terraform/modules/monitoring` and notify the operations topic. They exist only after Terraform is applied (NOT APPLIED). Thresholds are starting values. There is no alarm on database or search availability as such (NOT IMPLEMENTED). If CloudWatch or SNS is the affected service, alarms may not arrive at all.

## Impact

What the platform does by itself, per service:

| Service unavailable | Behaviour (from the code) | Data at risk |
|---|---|---|
| Kinesis (writes) | Publisher retries without limit, with backoff up to 30 seconds. Status becomes `blocked` after 8 failed attempts but it keeps retrying. Events stay in the spool | None until the spool reaches its hard limit (95 % by default). Then the receiver stops reading and FortiAnalyzer is back-pressured; FortiAnalyzer buffering is UNVERIFIED |
| Kinesis (reads) | Workers back off and retry from their saved positions | None while the outage is shorter than stream retention (default 168 hours) |
| Firehose or S3 | Detection and search continue. Firehose behaviour during an outage is UNVERIFIED in this project | None expected while the stream retains the data |
| RDS | Detection holds found detections in memory, does not advance its position, and retries. The API answers `503` on `/api/v1/health`. Sign-in and the interface do not work | Detections held in memory are lost if the worker also crashes; the events are read again from the stream |
| OpenSearch | Indexer retries, then fails the batch and re-reads it. Event search answers `503 event_store_unavailable`. Detection continues | None while within stream retention |
| SNS | Alerts stay `pending` in `notification_records` and are retried up to 8 times with growing delay (at most one hour between attempts), then marked `failed` | Alerts that reach `failed` are not sent. The incidents still exist |
| SQS, Bedrock, AgentCore | Investigation requests stay `queued` in PostgreSQL. Detection and alerts are not affected | None. See [09](09_AI_Service_Failure.md) |
| STS | The credential broker cannot refresh. Existing credentials last up to one hour (`SOC_BROKER_DURATION` default 3600) | After expiry every AWS call from the containers fails until STS returns |
| CloudWatch | Metric publishing fails and is logged. Processing is not affected | Monitoring is blind |
| EC2 or EBS in the host's Availability Zone | The single shared host is down. Ingestion and the interface stop | See [11 EC2 rebuild](11_EC2_Rebuild.md). The spool volume is in the same Availability Zone as the host |

The single host is a known single point of failure for this proof of concept.

## Diagnose

1. Check the AWS Health Dashboard for ap-south-1.

2. Which alarms are firing (NOT TESTED against AWS):

```bash
aws cloudwatch describe-alarms --state-value ALARM
```

3. Does the host still have working credentials?

```bash
journalctl -u soc-credential-broker.service --since "1 hour ago"
```

4. Per service (all NOT TESTED against AWS):

```bash
aws kinesis describe-stream-summary --stream-name <stream-name>
```

```bash
aws firehose describe-delivery-stream --delivery-stream-name <delivery-stream-name>
```

```bash
aws rds describe-db-instances --db-instance-identifier <db-instance-identifier>
```

```bash
aws opensearch describe-domain --domain-name <domain-name>
```

```bash
aws sqs get-queue-attributes --queue-url <ai-queue-url> --attribute-names All
```

5. How much buffer is left on the host:

```bash
docker compose exec kinesis-publisher python -m soc_collector.replay status
```

Read `spool.level` (`ok`, `warning` at 60 %, `critical` at 75 %, `emergency` at 85 %, `full`), `spool.pending_bytes` and `spool.free_bytes`.

6. Is it the network path instead of the service? If private DNS is off on the VPC endpoints, the containers use endpoint URLs (`SOC_KINESIS_ENDPOINT_URL`, `AWS_ENDPOINT_URL_CLOUDWATCH`, and `AWS_ENDPOINT_URL_STS` for the broker). A wrong or removed endpoint looks like an outage.

## Fix

1. If AWS confirms a service event: do not restart containers in a loop, do not change configuration, do not apply Terraform. Leave the collector and publisher running so the spool keeps accepting data.
2. Watch the spool level every 30 minutes. If it reaches `critical`, tell `<on-call SOC lead>` and `<FortiAnalyzer administrator>`. If it reaches `full`, follow [05 Spool recovery](05_Spool_Recovery.md).
3. If only the host or its Availability Zone is affected and the outage is long, a rebuild is the only path in this design. **REQUIRES APPROVAL from the AWS account owner.** See [11](11_EC2_Rebuild.md).
4. If the cause is a missing endpoint, a changed security group or an IAM change on your side, the correction is an infrastructure change. **REQUIRES APPROVAL from the AWS account owner.**
5. Record the start and end time (UTC) of the outage. You need them for the gap check.

## Verify

When AWS reports recovery:

- Publisher: `delivery_status` is `ok` and `queue_depth_bytes` falls.
- Workers: `lag_ms` falls to near zero.

```bash
docker compose ps
```

- Alerts that were waiting:

```sql
SELECT status, event_type, count(*) FROM notification_records GROUP BY 1, 2;
```

Rows with status `failed` were not delivered. Give the list of affected incidents to `<on-call SOC lead>`.

- AI requests: `GET /api/v1/health/details`, field `ai_investigation`.
- Archive completeness for the outage window: use `soc_pipeline.verify` as in [07](07_S3_Delivery_Failure.md).

## Rollback / if it does not work

Nothing was changed, so there is nothing to roll back. If a service does not recover by itself after AWS reports the event closed, use the runbook for that service: 01, 07, 08, 09 or 10.

## Escalate to

- `<AWS account owner>` to open an AWS Support case and to approve any change.
- `<on-call SOC lead>` at the start of the outage and when the spool passes `critical`.
- `<FortiAnalyzer administrator>` if intake may block. FortiAnalyzer-side step — performed by the FortiAnalyzer administrator; exact procedure UNVERIFIED in this project (see docs/milestone-0). Outcome needed: confirmation of how much forwarding backlog the FortiAnalyzer holds and that it resumes sending when the collector accepts again.
