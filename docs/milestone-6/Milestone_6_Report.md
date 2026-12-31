# Milestone 6 — AI investigation

**Status: code written and tested offline. Nothing deployed. No AWS resource created or changed. No FortiAnalyzer touched. No model was called.**

The agent loop, tools, queue worker and storage were tested with the real Strands Agents SDK and the real AgentCore application wrapper, against real PostgreSQL and a real local OpenSearch node. **The language model was replaced by a scripted FAKE model in every test.** Whether a real model investigates well is therefore unknown: investigation quality is **NOT TESTED**. Amazon Bedrock, AgentCore Runtime, SQS, Athena and IAM in AWS are **NOT TESTED**.

## 1. What was built

| Area | Delivered | Evidence |
|---|---|---|
| AgentCore Runtime service | `soc_ai.runtime_app`: `BedrockAgentCoreApp` with one entry point; accepts `{investigation_id, incident_id}` only, returns the structured result | Runtime contract (`POST /invocations`, `GET /ping`) tested in-process and over HTTP on a local port. **Not deployed to AgentCore** |
| Strands integration | Real Strands `Agent` loop with nine tools, turn / token / time limits, one reminder if the model stops without an assessment | Tested with strands-agents 1.71.0 and a scripted FAKE model |
| Read-only tools | The eight tools from the plan plus `submit_investigation`; each with input schema, output schema, validation, scope check, timeout, pagination, error reporting, audit record | 26 tool tests + 2 on real OpenSearch |
| Evidence retrieval | PostgreSQL (incident, timeline, firewall, rule, related incidents), OpenSearch (7 days), Athena archive (90 days) | PostgreSQL: real. OpenSearch: stub and real local 3.9.0 node. Athena: hand-written stub only — **NOT TESTED on Athena** |
| Structured results | All 18 fields of plan section 8.4; AI-suggested severity stored next to, never instead of, detection severity | Tested end to end |
| Guardrails | No acting tools exist; evidence checked in code (invented event IDs, firewalls, sites removed and reported); no "confirmed" verdict; confidence capped without verified evidence; log text cleaned and flagged; analyst review recorded | Tested, including planted instructions in log fields |
| Audit | Every tool call (arguments, status, duration) logged in the runtime and stored with the investigation; request, completion, abandonment and review written to the append-only audit table | Tested |
| Queue | PostgreSQL outbox → SQS → worker → `InvokeAgentRuntime`; dead-letter queue; retry for timeouts and throttling only; duplicate delivery safe | Tested on emulated SQS (moto) and a stub AgentCore client validated against the boto3 service model |
| API | Request an investigation, list, read, review (`ai.review` for analyst and lead); daily limit; one active investigation per incident; queue state in health details | 6 new API tests |
| Automatic queueing | Optional, off by default, per severity, daily limit, never in observe mode | Tested |
| Database | Migration `0003`; roles `soc_ai` (worker) and `soc_ai_reader` (agent, SELECT on nine tables) | Role privileges tested on PostgreSQL 16 |
| Terraform | `sqs` module (queue, DLQ, KMS, TLS-only policy, two alarms), `ai-runtime` module (execution role, security group, runtime and endpoint only when an image is given), `ai-worker` role | fmt, validate, 9 new plan tests (mocked provider). **Never planned or applied against AWS** |
| Packaging | Agent image definition (ARM64), `ai-worker` compose service behind profile `ai`, workers image extended | **NOT BUILT** (no Docker daemon) |

Design choices worth knowing:

- **The assessment is handed in through a tool, not forced output.** Strands' built-in structured output forces a tool choice, which several current Claude models reject. `submit_investigation` with automatic tool choice works on any model with tool use and lets the code validate the content before accepting it.
- **Trust the checks, not the prompt.** The prompt tells the model how to treat log text, but nothing depends on it obeying: there is no tool that changes anything, and what it claims is checked against what the tools actually returned.
- **No default model.** The agent will not start and Terraform will not create the runtime without an explicitly chosen model and an explicit list of model ARNs.
- **Two IAM roles and two database roles.** The part that talks to the queue and stores results cannot read evidence or call a model; the part that reads evidence and calls the model cannot write anywhere.
- **Off by default.** `SOC_AI_ENABLED=false`, automatic queueing empty, `ai-worker` behind a compose profile, runtime not created.

## 2. Files

| Path | Content |
|---|---|
| `ai/soc_ai/schemas.py` | Request, assessment, result, tool-call and evidence models |
| `ai/soc_ai/tools.py`, `data.py`, `archive.py`, `sanitize.py` | Guarded tool layer, read-only database queries, Athena archive query, log-text clean-up |
| `ai/soc_ai/agent.py`, `prompts.py` | Settings, model construction, Strands agent, evidence check, system prompt (versioned) |
| `ai/soc_ai/runtime_app.py` | AgentCore Runtime entry point |
| `ai/soc_ai/worker.py`, `invoker.py` | Outbox dispatcher, SQS consumer, result storage; AgentCore and development HTTP invokers |
| `ai/tests/` | 72 tests in 8 files; `conftest.py` holds the synthetic incident and the labelled FAKE model |
| `ai/pyproject.toml`, `Dockerfile`, `Dockerfile.dockerignore`, `certs/README.md` | Packaging |
| `database/migrations/versions/0003_ai_investigation.py`, `database/roles.sql` | Queue bookkeeping, trigger, review columns, `ai.review` permission; two new roles |
| `backend/soc_backend/api/records.py`, `api/system.py`, `models.py`, `rbac.py`, `config.py`, `eventstore.py` | AI endpoints, queue health, columns, permission, settings, event-type filter |
| `backend/tests/test_ai_api.py` | 6 tests |
| `workers/soc_workers/detection/sink.py`, `detection/worker.py` | Optional automatic queueing |
| `workers/soc_workers/indexer/setup.py` | `soc_reader` can be mapped to several roles (backend and agent) |
| `infrastructure/terraform/modules/sqs/`, `modules/ai-runtime/` | New modules |
| `infrastructure/terraform/environments/prod/` | Wiring, variables, outputs, `tests/ai.tftest.hcl` |
| `docker-compose.yml`, `workers/Dockerfile`, `Makefile`, `README.md`, `.gitignore` | Service `ai-worker`, target `ai-test`, `*.egg-info/` ignored |
| `docs/milestone-6/` | This report, `Model_Selection.md`, `AI_Operations.md` |

## 3. Tests performed and results

All data is synthetic. Environment: one container, Python 3.13, PostgreSQL 16 (real, local), SQS emulated by moto, AgentCore data plane as a stub that validates calls against the boto3 service model and forwards them to the real application, OpenSearch as a stub and as a real local 3.9.0 node, Terraform 1.17.3 with a mocked AWS provider. SDK versions installed from PyPI: strands-agents 1.71.0, bedrock-agentcore 1.30.0.

| Suite | Result |
|---|---|
| AI (`make ai-test`) | **70 passed**, 2 skipped without a local OpenSearch node; with the node: **72 passed, 0 failed** |
| Backend (`make backend-test`) | **135 passed, 0 failed** (129 before + 6) |
| Workers (`make workers-test`) | **128 passed**, 5 skipped without a node; with the plain node **132 passed, 1 skipped** (126 before + 2) |
| Real OpenSearch 3.9.0, security plugin on (role test) | **NOT RUN in this milestone** (passed in Milestone 5; the role definitions did not change, the mapping now accepts several roles and is tested on the stub) |
| Rule self-tests | 16 rules, 40 cases, 0 failures (unchanged) |
| Collector / Pipeline | 78 passed / 14 passed (unchanged) |
| Terraform `fmt -check`, `validate` | pass |
| Terraform `test` | **43 passed, 0 failed** (34 before + 9) |
| Migration drift (`alembic check`) | no drift; 0003 down and up again passes |
| Compose file | parses as YAML; **not run** through `docker compose config` |

What the AI tests cover:

| Area | Cases |
|---|---|
| Tools | exactly nine tools; context, timeline, firewall, rule from the database; search filters and paging; traffic excluded; 12 kinds of invalid input refused before anything runs; unknown tool refused and audited; scope limited to the own incident and incidents a tool returned; allowlist; call budget, deadline, nothing after submission; slow tool times out; broken tool reports without internals; event-store outage reported as missing evidence; every call audited; control characters stripped, long values cut, instruction-like text flagged; no tool can write (transaction is read-only) |
| Archive | partition predicate built from digits only; statement text fixed, values as parameters; 4 groups of statement-altering values rejected; slow query cancelled; failures classified; scan-limit error named |
| Agent | full run produces all result fields; invented event IDs, firewalls and sites removed and reported; high confidence without evidence lowered; malformed assessment refused and correctable; planted instructions in a log message change nothing and are flagged; model that never hands in fails cleanly; timeout, turn limit, model error, missing incident; assessment handed in just before the timeout is kept; no model default; Bedrock model object built without calling AWS |
| Runtime contract | `/ping`; `/invocations` with valid, invalid and free-text payloads |
| Queue worker | outbox sent exactly once; result, tool calls, evidence, tokens, cost estimate and audit stored; duplicate delivery runs once; **AI timeout** retried once then `timed_out` with the incident untouched; throttling retried then succeeds; three permanent errors fail without retry; wrong-investigation and malformed answers rejected; unreadable messages reach the dead-letter queue; **backlog** of five worked off in order; SQS outage keeps requests pending; dead worker's investigation closed, a busy one left alone |
| Process level | real `python -m soc_ai.worker` entry point against the agent application served over HTTP: queued row → SQS → agent → stored result, stops on SIGTERM; missing settings named |
| Database roles | `soc_ai_reader`: all five database tools work, 15 statements outside its role denied. `soc_ai`: stores a result, 11 statements denied (including any change to incidents). `soc_worker`: can queue, cannot alter |
| Real OpenSearch | event tools return real search results with paging and the security-event filter; query syntax in the text filter is a literal; one full investigation on the real store |

**Defects found by these tests and fixed before commit**

1. Calls to tools that do not exist never reached the audit trail (the SDK rejects them first). A hook now records them.
2. The `soc_ai` role could not write audit rows (`INSERT … RETURNING` needs column SELECT). Granted on `id` and `occurred_at` only; audit content stays unreadable to it.
3. Adding the event-type filter in the middle of a positional data class shifted two arguments in the event search API (five existing tests failed). Moved to the end.
4. The worker's queue visibility timeout was derived implicitly; it is now an explicit setting.

### Not tested / not performed

| Item | Status |
|---|---|
| Any real model: tool-use behaviour, quality of findings, resistance to injected text, latency, token use | **NOT TESTED** |
| Model discovery and evaluation in ap-south-1 (plan 8.5) | **NOT PERFORMED** — no AWS access. Procedure in `Model_Selection.md` |
| AgentCore Runtime: deployment, VPC mode in ap-south-1, session behaviour, execution-role trust and permissions, `InvokeAgentRuntime` from the worker | **NOT TESTED** |
| Amazon SQS, KMS-encrypted queue, IAM policies, redrive in AWS | **NOT TESTED** (moto only) |
| Athena archive query against the real table | **NOT TESTED** |
| Amazon OpenSearch Service with the agent role mapped to `soc_reader` | **NOT TESTED** |
| RDS IAM login as `soc_ai` / `soc_ai_reader` | **NOT TESTED** |
| Bedrock guardrail integration | **NOT TESTED** (settings are passed through; no guardrail exists) |
| Agent image build (ARM64), `docker compose up` | **NOT PERFORMED** |
| `terraform plan` / `apply` | **NOT PERFORMED** |
| Evaluation set of reviewed incidents | **NOT IMPLEMENTED** — needs real incidents |
| Investigation views in the UI | **NOT IMPLEMENTED** — Milestone 7 |

## 4. Known limitations

- Investigation quality is unmeasured. Until the evaluation in `Model_Selection.md` is done, treat output as an unevaluated aid; keep automatic queueing off.
- One worker runs one investigation at a time: at the 300-second ceiling that is at least 12 per hour. More workers can run in parallel (the claim is atomic) but that was tested for duplicates, not for throughput.
- The agent needs private network paths to Bedrock, Athena, Glue, S3, CloudWatch Logs and ECR from the SOC subnets. Which VPC endpoints exist is still open from Milestone 3.
- Tool-call records reach PostgreSQL only when the runtime returns. If the runtime dies mid-investigation they exist only in the runtime's own log stream.
- The Athena tool reads raw archive lines and parses them in the agent; a 24-hour range per call bounds cost, together with the workgroup scan limit.
- The instruction-like-text detector is a short list of patterns. It raises a flag; it is not a defence.
- Analyst review is one decision (accepted / rejected) with a note. There is no per-finding feedback yet.
- The cost estimate is tokens × configured prices. It does not include AgentCore Runtime compute or Athena scans.
- Trust policy and platform permissions of the AgentCore execution role follow AWS documentation as recalled; they are **UNVERIFIED** until a plan and a first start in the account.

## 5. Security findings

| # | Finding | Severity | State |
|---|---|---|---|
| 1 | Log content (user names, addresses, host names, messages) is sent to the model. Where that is processed depends on the inference profile | High (compliance) | **Open decision**: India-only or global profile. No model is configured until decided |
| 2 | Attacker-written log fields reach the model (indirect prompt injection) | High | Mitigated by design: no acting tools, read-only roles, scope checks, evidence validation, analyst review. Residual: a manipulated *summary* could mislead a reader — which is why review is mandatory and severity is never changed by AI. Not tested with a real model |
| 3 | `soc_ai_reader` can read every incident and its links, not only the one being investigated | Medium | Scope is enforced in the tool layer (tested). Row-level security would move it into the database; not implemented |
| 4 | The agent role maps to the same OpenSearch role as the backend (`soc_reader`: read on all `soc-events-*` fields, including the stored raw message) | Medium | Accepted for now; a narrower role with field-level security is possible on OpenSearch Service and untested |
| 5 | Bedrock model invocation logging, if enabled in the account, would store prompts containing log excerpts | Medium | To check during discovery |
| 6 | The two SDKs pull in a large dependency tree (telemetry, HTTP servers) into the agent image | Medium | Versions pinned for the two SDKs; transitive versions not pinned or audited. Scan the image in ECR; pin with a lock file before production |
| 7 | Anyone holding `bedrock-agentcore:InvokeAgentRuntime` on the runtime can start investigations (cost) | Low | Only the `ai-worker` role gets it; the payload accepts two UUIDs and nothing else; per-investigation limits apply |
| 8 | `SOC_AI_RUNTIME_URL` lets the worker call an agent over plain HTTP | Low | Development only; not set in compose. Leave unset in production |
| 9 | No Bedrock guardrail configured | Low | Optional hook exists; decision listed in `Model_Selection.md` |
| 10 | Dead-letter queue and backlog alarms notify nobody by default | Low | Set `ai_alarm_topic_arns` |

No credentials, account identifiers or real log data are in the repository. Test identifiers are synthetic (`111122223333`, `FGTESTSN…`, documentation address ranges).

## 6. Cost impact

Nothing was created, so the cost so far is zero. If applied later:

| Item | Driver | Note |
|---|---|---|
| Model tokens | Per investigation | The only significant item. Milestone 0 assumed about USD 0.18 per investigation with Sonnet 5 on an India profile — an **estimate from assumed sizes, UNVERIFIED** |
| Hard ceilings in code | 600,000 tokens per investigation; 200 analyst + 100 automatic investigations per day by default | At the assumed USD 0.18: at most about USD 54 per day if both limits were exhausted every day. Real figures come from `input_tokens` / `output_tokens` stored per investigation |
| AgentCore Runtime | vCPU and memory time while a session is active | Price and which SKU generation applies: UNVERIFIED (Milestone 0, doc 05) |
| SQS, two alarms | Requests / alarm count | Small |
| Athena | Bytes scanned per archive query | Bounded by the workgroup limit and the 24-hour range |
| VPC interface endpoints, if needed for the runtime | Per endpoint per AZ per hour | Not in this milestone's Terraform; decision still open |
| Execution role, security group, IAM | — | No charge |

No budget is implied or approved by this section.

## 7. Decisions needed

1. India-only or global inference; then the model (after `aws bedrock list-inference-profiles --region ap-south-1`).
2. Confirm AgentCore Runtime with VPC mode is usable in the account in ap-south-1.
3. VPC endpoint approach for the SOC subnets (now also needed by the agent).
4. Who receives the AI queue alarms.
5. Whether a Bedrock guardrail is required.

Still open from earlier milestones: sample FortiAnalyzer 7.6.9 logs, alert recipients, OpenSearch sizing, discovery script output, OIDC provider details, FAZ source addresses and port.

## 8. Next milestone

**Milestone 7 — Frontend**: React and TypeScript application with the ten pages of the plan, including the incident view that shows the AI assessment next to the detection, with its evidence links, validation notes and the review action built on the endpoints added here.
