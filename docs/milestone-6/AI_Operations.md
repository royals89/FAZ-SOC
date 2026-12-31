# AI investigation — how it works and how to run it

**Nothing here is deployed.** Steps that create AWS resources need explicit approval and a reviewed Terraform plan.

## 1. Flow

```
analyst (POST /api/v1/ai/investigations)          detection worker (new incident, optional)
                 \                                    /
                  v                                  v
           PostgreSQL  ai_investigations (status queued)          <- the request is durable here first
                              |
                 ai-worker: dispatcher  --SendMessage-->  SQS soc-prod-ai-investigations  (+ dead-letter queue)
                 ai-worker: consumer   <--ReceiveMessage--
                              |
                              |  InvokeAgentRuntime { investigation_id, incident_id }
                              v
        Bedrock AgentCore Runtime (VPC mode)  —  agent container (Strands Agents)
              |  read-only tools                         |  Converse API
              v                                          v
   RDS (soc_ai_reader) · OpenSearch (soc_reader) · Athena archive      Amazon Bedrock model
                              |
                              v  structured result (JSON)
                 ai-worker: validate, store result + tool calls + evidence references, audit
```

- **Detection does not wait for AI.** The incident and its alert exist before an investigation is even queued. If every AI component is down, detection, incidents and alerts are unaffected.
- **The message carries two identifiers and nothing else.** The agent reads the incident itself.
- **Two roles, split on purpose.** The queue worker can start an investigation and store its result but cannot call a model or read events. The agent can read evidence and call the model but cannot write to any SOC data store, queue or topic.

## 2. What the agent can do

Nine functions, defined in `ai/soc_ai/tools.py`. Nothing else is reachable: there is no shell, HTTP, SQL, file or AWS tool in the agent.

| Tool | Reads | Limits |
|---|---|---|
| `get_incident_context` | The incident under investigation: detection, rule, severity, correlation, firewalls, sites | Own incident only |
| `get_incident_timeline` | Events linked to the incident | Paged, up to 50 per page |
| `search_security_events` | OpenSearch (7 days): security events by time range, firewall, addresses, action, message words | Range ≤ 7 days per call, up to 50 per page, traffic logs excluded |
| `get_device_security_events` | OpenSearch: security events of one firewall | Same |
| `query_historical_events` | S3 archive through Athena (90 days) | Range ≤ 24 hours per call, fixed statement, values passed as parameters, workgroup scan limit, query cancelled after 60 s |
| `get_firewall_details` | Firewall inventory record | By serial number |
| `get_detection_rule_details` | Rule definition and version | By rule ID |
| `get_related_incidents` | Other incidents sharing firewall, rule or correlation values | 30 days by default (90 at most), up to 25 per page |
| `submit_investigation` | — hands in the assessment | Once; ends the investigation |

Every call goes through one guarded path: allowlist → budget (30 calls) and deadline → input schema (unknown fields rejected) → scope check → run with a timeout (20 s) → output schema → clean-up of log text → audit record. Failures come back as a structured error the model can read; a failed search is reported as missing evidence, never as "no events".

## 3. Guardrails and where each is enforced

| Requirement | Enforced by |
|---|---|
| No firewall change, IP block, account disable | No such tool exists; the agent role has no EC2, SSM, IAM, SNS or SQS permission and no route to a FortiGate or FortiAnalyzer |
| No shell, no arbitrary SQL, no AWS CLI | No such tool; database access is a fixed set of read-only queries in read-only transactions as `soc_ai_reader` (SELECT on nine tables); the Athena statement is fixed text |
| No access to AWS credentials | Credentials never appear in tool input or output; the image has no credential files; no tool reads the environment or the file system |
| No unrelated systems | Security group: database, search domain and VPC endpoints only; IAM limited to the listed resources |
| No invented log evidence | Cited event IDs that no tool returned in this investigation are removed from the result and listed under `validation.unverified_event_ids`; the same for firewalls and sites |
| No "confirmed" without evidence | The schema has no "confirmed" value (`likely_malicious`, `suspicious`, `likely_benign`, `inconclusive`); confidence is lowered to `low` when no cited event was verified |
| Log data is untrusted | Tool output is wrapped with a notice, control and invisible characters are removed, long values are cut, instruction-like text is flagged to the model and counted; the system prompt says how to treat it. **The real protection is that following an injected instruction achieves nothing: there is no tool to act with and the result is checked in code** |
| Analyst approval for response actions | Recommended actions are text for a person. Every result is stored `pending` review; an analyst or lead accepts or rejects it (`ai.review`), and that decision is audited |
| AI severity separate from detection severity | Stored as `suggested_severity` inside the AI result; the incident's severity is never written by AI code and the AI database roles cannot update `incidents` |
| Cost and runaway control | 16 turns, 600,000 tokens, 30 tool calls, 240 s per investigation; daily limits for analyst requests (200) and automatic ones (100); model limited by IAM |

## 4. Configuration

No secrets. Credentials come from IAM roles.

**Backend**

| Variable | Default | Meaning |
|---|---|---|
| `SOC_AI_ENABLED` | `false` | `false`: requests answer `503 ai_not_configured` |
| `SOC_AI_DAILY_LIMIT` | `200` | Analyst-requested investigations per 24 hours |

**Detection worker**

| Variable | Default | Meaning |
|---|---|---|
| `SOC_AI_AUTO_SEVERITIES` | empty | e.g. `critical,high`. Empty: nothing is queued automatically. Only in `enforce` mode |
| `SOC_AI_AUTO_DAILY_LIMIT` | `100` | Automatic investigations per 24 hours |

**AI worker (`ai-worker` service, health and metrics on port 9105)**

| Variable | Default | Meaning |
|---|---|---|
| `SOC_AI_QUEUE_URL` | required | Terraform output `ai_queue_url` |
| `SOC_AI_RUNTIME_ARN` | required | Terraform output `ai_runtime_arn` |
| `SOC_AI_RUNTIME_QUALIFIER` | `live` | Terraform output `ai_runtime_endpoint_name` |
| `SOC_AI_INVOKE_TIMEOUT_SECONDS` | `300` | 30–840. Keep equal to Terraform `ai_invoke_timeout_seconds` (the queue visibility timeout is derived from it) |
| `SOC_AI_MAX_ATTEMPTS` | `2` | Attempts for timeouts and throttling. Permission and validation errors are not retried |
| `SOC_AI_PRICE_INPUT_PER_MTOK`, `SOC_AI_PRICE_OUTPUT_PER_MTOK` | empty | For the stored cost estimate. Empty: no estimate |
| `SOC_AI_RUNTIME_URL` | empty | Development only: call an agent container directly over HTTP instead of AgentCore |

**Agent container (set by Terraform on the runtime)**

| Variable | Default | Meaning |
|---|---|---|
| `SOC_AI_MODEL_ID` | **required, no default** | See `Model_Selection.md` |
| `SOC_AI_MODEL_REGION` | deployment Region | |
| `SOC_AI_MAX_TOKENS` / `SOC_AI_MAX_TURNS` / `SOC_AI_MAX_TOTAL_TOKENS` / `SOC_AI_TIMEOUT_SECONDS` | 8000 / 16 / 600000 / 240 | Per investigation |
| `SOC_AI_MAX_TOOL_CALLS` / `SOC_AI_TOOL_TIMEOUT_SECONDS` / `SOC_AI_ARCHIVE_TIMEOUT_SECONDS` | 30 / 20 / 60 | |
| `SOC_AI_ALLOWED_TOOLS` | all | Comma-separated subset, to switch a tool off without a new image |
| `SOC_AI_GUARDRAIL_ID`, `SOC_AI_GUARDRAIL_VERSION` | empty | Optional Bedrock guardrail; set both or neither |
| `SOC_DB_*`, `SOC_OPENSEARCH_*`, `SOC_ATHENA_*` | from Terraform | Database user is `soc_ai_reader` |

## 5. Bring-up order (each AWS step needs approval)

1. **Decide the model** — `Model_Selection.md` steps 1–3.
2. **Database** — apply migration `0003` (`db-migrate`), re-run `database/roles.sql` (adds `soc_ai`, `soc_ai_reader`), then as the master user:
   ```sql
   GRANT rds_iam TO soc_ai, soc_ai_reader;
   ```
3. **Terraform, first pass** (no runtime yet): creates the queue and dead-letter queue, the `ai-worker` role, the agent role and its security group with the three ingress rules. Review the plan.
4. **OpenSearch** — re-run the set-up with both reader roles so the agent role is mapped to `soc_reader`: set `SOC_READER_ROLE_ARN` to `<backend role ARN>,<ai_agent_role_arn>` and run
   ```bash
   docker compose --profile setup run --rm opensearch-setup --security
   ```
5. **Agent image** — place the RDS certificate bundle at `ai/certs/global-bundle.pem`, then build for ARM64 and push to the `ai-agent` repository:
   ```bash
   docker buildx build --platform linux/arm64 -f ai/Dockerfile -t <registry>/ai-agent:<tag> .
   ```
6. **Terraform, second pass** — set `ai_runtime_image`, `ai_model_id`, `ai_model_resource_arns`. Creates the AgentCore runtime and endpoint.
7. **Host** — add an `ai-worker` line to `/etc/soc/broker.conf` (role `soc-prod-ai-worker`, group of user `soc-ai`), set `SOC_AI_QUEUE_URL`, `SOC_AI_RUNTIME_ARN` in `/etc/soc/host.env`, then
   ```bash
   docker compose --profile ai up -d ai-worker
   ```
8. **Backend** — set `SOC_AI_ENABLED=true` and restart `backend`. Request one investigation by hand and read the result before anything else.
9. **Automatic queueing** — only after the evaluation in `Model_Selection.md`: set `SOC_AI_AUTO_SEVERITIES` on the detection worker.

**Network prerequisite (UNVERIFIED).** In VPC mode the runtime's network interfaces sit in the SOC private subnets with no internet route. The agent then needs private paths to Bedrock Runtime, Athena, Glue, S3, CloudWatch Logs and ECR. Which interface endpoints exist is still an open item from Milestone 3 (`interface_endpoint_services` is empty by default). Confirm before step 6, or the runtime will start and every model call will time out.

## 6. Checks

```bash
docker compose exec ai-worker python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9105/metrics').read().decode())"
```

| Metric | Meaning | Look when |
|---|---|---|
| `ai_queue_backlog` | Requests not finished | Grows while `ai_completed` does not |
| `ai_completed`, `ai_failed`, `ai_timed_out` | Outcomes | Failures above a few percent |
| `ai_retries` | Timeouts or throttling retried | Steady growth: quota or network |
| `ai_unverified_citations` | Event IDs the model cited without having received them | Any sustained number: model or prompt problem |
| `ai_bad_messages` | Queue messages that are not valid requests | Should be 0: something else is writing to the queue |
| `ai_enqueue_failures`, `ai_receive_errors` | SQS unreachable | Should be 0 |

`GET /api/v1/health/details` shows queue state under `ai_investigation`. Two CloudWatch alarms exist per queue (oldest message age, dead-letter queue not empty); they notify nobody until `ai_alarm_topic_arns` is set.

## 7. Failures

| Symptom | What happens | Action |
|---|---|---|
| Model or runtime does not answer in time | Retried once; then the investigation is stored as `timed_out`. Incident untouched | Check runtime logs, Bedrock quotas, VPC endpoints |
| Throttling | Retried after a delay | Lower `SOC_AI_AUTO_DAILY_LIMIT`, or request a quota increase |
| Access denied / runtime not found | Stored as `failed` at once, not retried | Fix IAM or `SOC_AI_RUNTIME_ARN` |
| SQS unavailable | Requests stay `queued` in PostgreSQL and are sent when SQS returns | None; watch `ai_enqueue_failures` |
| Worker killed mid-investigation | The message reappears after the visibility timeout. The row is closed as `failed` after 25 minutes (three invoke timeouts plus 10 minutes) and can be requested again | Restart the worker |
| OpenSearch down | Search tools return an error; the result lists it under missing evidence | Restore OpenSearch; re-request |
| Message in the dead-letter queue | Alarm. The message body holds two IDs only | Read it, find the cause; nothing is lost because the request row still exists |
| Model stops without an assessment | Asked once to hand in; then `failed` | Check the model's tool-use behaviour (`Model_Selection.md`) |

## 8. Changing the prompt

Edit `ai/soc_ai/prompts.py` and change `PROMPT_VERSION` in `ai/soc_ai/__init__.py` in the same commit. The version is stored with every investigation. Re-run the evaluation set before deploying a prompt change.
