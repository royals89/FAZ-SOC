# 09 — AI service failure

Status: written from the code and Terraform in this repository. NOT TESTED against a deployed environment.

## Purpose

Handle failures of AI investigation: the `ai-worker` container, the SQS queue and its dead-letter queue, the Bedrock AgentCore Runtime that runs the agent, and the model behind it.

Flow: a request is first stored in PostgreSQL (`ai_investigations`, status `queued`). `ai-worker` sends it to SQS, receives it, calls the agent runtime, validates the result and stores it.

AI investigation is off by default (`SOC_AI_ENABLED=false`, `ai-worker` is in the Compose profile `ai`). No model has been chosen and no real model has been called in this project.

## How you find out

- The AI-queue age alarm and the AI dead-letter alarm. These two exist in Terraform (`infrastructure/terraform/modules/sqs`): one on the age of the oldest message, one on the dead-letter queue not being empty. They notify the operations topic. The monitoring module adds `soc-prod-ai-queue-depth` and `soc-prod-ai-investigation-failures` (NOT APPLIED).
- `GET /api/v1/health/details`, field `ai_investigation`: `ok` is false when requests have waited more than 30 minutes.
- Analysts see investigations stay `queued`, or end as `failed` or `timed_out`.
- The `ai-worker` container is unhealthy (`the queue has not been read successfully`).

## Impact

- Lost: nothing. Each request is a row in PostgreSQL before anything is sent. A failed investigation can be requested again.
- **Detection, incidents and alerts are not affected.** They never wait for AI.
- Analysts work without AI summaries until the service returns.
- Cost risk, not data risk: retries and automatic requests use model tokens. Limits: 200 analyst requests and 100 automatic requests per day by default.

## Diagnose

Worker state:

```bash
docker compose --profile ai ps ai-worker
```

```bash
docker compose logs --since 30m ai-worker
```

Worker metrics:

```bash
docker compose exec ai-worker python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9105/metrics').read().decode())"
```

| Metric | Meaning |
|---|---|
| `ai_queue_backlog` | Requests not finished. A problem when it grows while `ai_completed` does not |
| `ai_completed`, `ai_failed`, `ai_timed_out` | Outcomes |
| `ai_retries` | Timeouts or throttling that were retried |
| `ai_enqueue_failures`, `ai_receive_errors` | SQS not reachable. Should be 0 |
| `ai_bad_messages` | Queue messages that are not valid requests. Should be 0 |
| `ai_unverified_citations` | Event IDs the model cited without having received them |
| `ai_abandoned` | Rows closed as `failed` because they were stuck |

State in the database:

```sql
SELECT status, trigger, count(*), min(created_at) FROM ai_investigations
 WHERE created_at > now() - interval '24 hours' GROUP BY 1, 2;
```

```sql
SELECT id, incident_id, status, attempts, error, created_at FROM ai_investigations
 WHERE status IN ('failed', 'timed_out') ORDER BY created_at DESC LIMIT 20;
```

Queues (NOT TESTED against AWS). The dead-letter queue is the main queue name with `-dlq`:

```bash
aws sqs get-queue-attributes --queue-url <ai-queue-url> --attribute-names All
```

```bash
aws sqs get-queue-attributes --queue-url <ai-dlq-url> --attribute-names All
```

Worker credentials:

```bash
ls -l /run/soc/creds/ai-worker/credentials.json
```

Agent runtime logs are in CloudWatch log groups under `/aws/bedrock-agentcore/runtimes/` (the agent role is allowed to write there; the exact group name is created by the service and is UNVERIFIED).

### Symptoms

| Symptom | What the code does | Likely cause |
|---|---|---|
| Model or runtime does not answer in time | Retried once (`SOC_AI_MAX_ATTEMPTS=2`), then stored as `timed_out` | Runtime cannot reach Bedrock or other endpoints from the private subnets (the endpoint set is UNVERIFIED), model slow, quota |
| Throttling | Retried after a delay | Bedrock quota |
| Access denied, or runtime not found | Stored as `failed` at once, no retry | IAM, or wrong `SOC_AI_RUNTIME_ARN` / `SOC_AI_RUNTIME_QUALIFIER` |
| SQS unavailable | Requests stay `queued` and are sent when SQS returns | Service event or endpoint |
| Worker killed during an investigation | The message reappears after the visibility timeout. The row is closed as `failed` after about 25 minutes with default settings | Host or container restart |
| Message in the dead-letter queue | Received 5 times without success. Body holds two IDs only | Repeated crash or invalid message |
| Model stops without an assessment | Asked once more, then `failed` | Model behaviour |
| API answers `503 ai_not_configured` | `SOC_AI_ENABLED` is not `true` on the backend | Configuration |
| API answers `429 ai_daily_limit_reached` | Daily analyst limit used up | `SOC_AI_DAILY_LIMIT` |
| OpenSearch down | Search tools return an error; the result lists missing evidence | Runbook 08 |

## Fix

1. Worker stopped or unhealthy:

```bash
docker compose --profile ai up -d ai-worker
```

2. Credential problem: run the broker once and check `/etc/soc/broker.conf` has an `ai-worker` line.

```bash
systemctl start soc-credential-broker.service
```

3. Wrong runtime ARN or qualifier: correct `SOC_AI_RUNTIME_ARN` (Terraform output `ai_runtime_arn`) and `SOC_AI_RUNTIME_QUALIFIER` (output `ai_runtime_endpoint_name`) in the host environment, then recreate the worker with the command in step 1.

4. Throttling or cost concern: lower `SOC_AI_AUTO_DAILY_LIMIT`, or stop automatic requests by setting `SOC_AI_AUTO_SEVERITIES` to empty, then recreate the detection worker. A quota increase is a request to AWS by the `<AWS account owner>`.

```bash
docker compose up -d detection-worker
```

5. Runtime, model access, IAM, security group or VPC endpoint problem: these are infrastructure. **REQUIRES APPROVAL from the AWS account owner.** Produce a plan for review with `make tf-plan`.

6. Messages in the dead-letter queue: read one to get the two identifiers, then find the row in `ai_investigations`. Nothing is lost because the request row still exists. An analyst can request the investigation again from the incident. Reading a message does not delete it:

```bash
aws sqs receive-message --queue-url <ai-dlq-url>
```

7. Switch AI off cleanly if it cannot be fixed soon. This removes nothing and does not touch detection:

```bash
docker compose --profile ai stop ai-worker
```

Then set `SOC_AI_ENABLED=false` and recreate the backend, so the API answers `503 ai_not_configured` instead of queueing requests:

```bash
docker compose up -d backend
```

## Verify

- `docker compose --profile ai ps ai-worker` shows `healthy`.
- Worker metrics: `ai_completed` rises, `ai_queue_backlog` falls, `ai_enqueue_failures` and `ai_receive_errors` stay flat.
- `GET /api/v1/health/details`: `ai_investigation.ok` is true.
- Request one investigation by hand from an incident (`POST /api/v1/ai/investigations`) and read the result before turning automatic requests back on.
- The dead-letter alarm returns to OK once the queue is empty. Dead-letter messages expire after 14 days. Purging the queue deletes data: **REQUIRES APPROVAL from the AWS account owner.**

## Rollback / if it does not work

- Every step above is reversed by restoring the previous environment value and recreating the container.
- A new agent image or prompt that made results worse: the runtime image is a Terraform variable (`ai_runtime_image`). Going back is an apply: **REQUIRES APPROVAL from the AWS account owner.**
- Leaving AI off is always a safe state. Tell the analysts.

## Escalate to

- `<platform engineer>` for worker, queue and runtime errors.
- `<AWS account owner>` for quotas, model access, IAM, the runtime and AWS Support.
- `<on-call SOC lead>` to tell analysts that AI investigation is unavailable, and for any sustained `ai_unverified_citations` (a quality problem, not an outage).
