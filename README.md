# FAZ-SOC — FortiAnalyzer AI SOC Platform

Centralized SOC platform for FortiAnalyzer 7.6.9 logs on AWS (ap-south-1): durable log collection, raw archive, detection, AI-assisted investigation (Amazon Bedrock AgentCore) and a SOC dashboard.

## Current status

| Milestone | Status |
|---|---|
| 0 — Discovery and design | Documents done; AWS inventory and Direct Connect report **NOT PERFORMED** (no AWS access). See [docs/milestone-0](docs/milestone-0/) |
| 1 — Foundation | Terraform modules and host/Docker baseline written and validated offline; **not planned against or applied to AWS**. See [report](docs/milestone-1/Milestone_1_Report.md) |
| 2 — Collector | Receiver, durable spool, Kinesis publisher written; 78 tests pass with **synthetic** logs and a simulated Kinesis; **not built as an image, not deployed, not tested with a real FortiAnalyzer**. See [report](docs/milestone-2/Milestone_2_Report.md) |
| 3 — Streaming and archive | Terraform for Kinesis, Firehose, S3 archive, Glue/Athena and optional VPC endpoints written and validated offline; archive verification tool tested against emulated services; **not planned against or applied to AWS**. OpenSearch not included. See [report](docs/milestone-3/Milestone_3_Report.md) |
| 4 — Backend and database | API, PostgreSQL schema and migrations, single sign-on (OIDC), role-based access, audit trail written; 121 tests pass against a local PostgreSQL and a **fake** identity provider; RDS Terraform validated offline; **not deployed, no real identity provider tested**. Event search, AI and report generation answer "not available". See [report](docs/milestone-4/Milestone_4_Report.md) |
| 5 — Detection and OpenSearch | Deterministic rule engine (16 rules, all **unverified hypotheses**), incident creation, SNS alerting, OpenSearch indexer and event search, Terraform for the search domain and alert topics written; 126 worker tests pass on **synthetic** events with a local PostgreSQL and emulated Kinesis/SNS; OpenSearch code also passes against a real local OpenSearch 3.9.0 node; **not deployed, no real logs, not tested on the AWS OpenSearch service**. See [report](docs/milestone-5/Milestone_5_Report.md) |
| 6 — AI investigation | Investigation agent (Strands Agents on Bedrock AgentCore Runtime) with nine read-only tools, evidence checks, SQS queue worker, API and analyst review, Terraform for the queue, roles and runtime written; 72 tests pass with the real agent SDKs, a local PostgreSQL and OpenSearch node, emulated SQS and a **FAKE model**; **no real model called, no model chosen, not deployed, investigation quality NOT TESTED**. Off by default. See [report](docs/milestone-6/Milestone_6_Report.md) |
| 7 — Frontend | React/TypeScript interface with ten pages, role-aware navigation, live updates, light/dark mode, nginx TLS reverse proxy and compose services written; 18 unit and 13 browser tests pass against the real API with **DEMO DATA** and a dev-only identity provider; **images not built, not deployed**. See [report](docs/milestone-7/Milestone_7_Report.md) |
| 8 — Reporting and monitoring | Report worker (daily/weekly/monthly and five other reports as PDF/CSV/XLSX, scheduled through EventBridge), health worker, AI-outcome notices, 30 CloudWatch alarms, dashboard, operations topic, gated budget and 13 runbooks written; 155 backend, 159 worker, 51 Terraform and 15 browser tests pass with **DEMO DATA** and emulated AWS services; **not deployed, alarms never evaluated in AWS, no real logs**. See [report](docs/milestone-8/Milestone_8_Report.md) |
| 9 — Hardening and testing | Security scans and fixes (dependency upgrade, image digest pins, separate indexer database role, container process limits), hostile-input and container-policy tests, performance and outage-recovery measurements on synthetic data, failure-recovery matrix with two fixes, archive replay tool, database restore drill, cost validation. Local only; nothing deployed | [report](docs/milestone-9/Milestone_9_Report.md) |
| 10 — Deployment readiness | Hash-locked image dependencies, image build/scan/push script, pre-plan check, host install script and settings template, deployment guide, rollback plan, the 21-document set ([index](docs/README.md)), production readiness review. Eleven defects found by the review were fixed. **Verdict: NOT READY** — Terraform plan, image build and every AWS-side test are **NOT PERFORMED**; 12 blockers listed | [report](docs/milestone-10/Milestone_10_Report.md), [checklist](docs/Production_Readiness_Checklist.md) |

No AWS resources have been created. No FortiAnalyzer has been touched. Nothing here is deployed.

## Repository layout

| Path | Content | Milestone |
|---|---|---|
| `infrastructure/terraform/modules/` | `network`, `kms`, `iam`, `ec2`, `ebs`, `ecr`, `kinesis`, `firehose`, `s3`, `glue-athena`, `vpc-endpoints`, `rds`, `opensearch`, `sns`, `sqs`, `ai-runtime` | 1, 3, 4, 5, 6 |
| `infrastructure/terraform/environments/prod/` | Root module, example tfvars/backend, offline tests | 1 |
| `infrastructure/terraform/bootstrap/` | Remote-state bucket | 1 |
| `deployment/` | Host bootstrap, Docker daemon config, credential broker | 1–2 |
| `docker-compose.yml` | Application stack (collector, publisher, backend, migration job, detection worker, indexer, AI queue worker, frontend, reverse proxy so far) | 2, 4, 5, 6, 7 |
| `backend/` | FastAPI backend and its tests | 4 |
| `database/` | Alembic migrations and database role script | 4 |
| `workers/` | Detection engine, incident and alert logic, OpenSearch indexer, and their tests | 5 |
| `detection-rules/` | Detection rules (YAML) and indicator lists | 5 |
| `ai/` | AI investigation: read-only evidence tools, Strands agent for Bedrock AgentCore Runtime, queue worker, and their tests | 6 |
| `collector/` | Log collector and its tests | 2 |
| `pipeline/` | Archive reader, end-to-end verification, synthetic test sender | 3 |
| `scripts/discovery/` | Read-only AWS discovery | 0 |
| `frontend/` | Web interface (React, TypeScript), its unit and browser tests | 7 |
| `reverse-proxy/` | nginx TLS edge for the interface and API | 7 |
| `docs/` | Milestone documents | 0–8 |
| `docs/runbooks/` | Operational runbooks | 8 |
| `monitoring/`, `tests/` | Not created yet | 8–9 |

## Collector tests (offline, synthetic data)

```bash
make collector-test
```

```bash
make collector-bench
```

## Pipeline tests (offline, emulated AWS services)

```bash
make pipeline-test
```

## Backend tests (local PostgreSQL, fake identity provider)

```bash
eval "$(./scripts/dev/start-test-postgres.sh)"
```

```bash
make backend-test
```

## Detection and indexer tests (local PostgreSQL, emulated Kinesis/SNS, OpenSearch stub)

Needs the same test database as the backend tests.

```bash
make rules-test
```

```bash
make workers-test
```

Optional: the same OpenSearch code against a real throwaway local node (downloads about 1 GB once).

```bash
eval "$(scripts/dev/start-test-opensearch.sh plain)"
```

```bash
make workers-test
```

```bash
scripts/dev/start-test-opensearch.sh stop
```

## AI investigation tests (local PostgreSQL, emulated SQS, stub AgentCore, FAKE model)

Needs the same test database as the backend tests and the agent SDKs. No model is called and no AWS credentials are used.

```bash
pip install -e ./collector -e ./backend -e ./workers -e "./ai[runtime,test]"
```

```bash
make ai-test
```

With `SOC_TEST_OPENSEARCH_URL` set (see above), two more tests run the event tools against the real local node.

## Terraform checks (offline, no credentials)

```bash
make tf-fmt-check
```

```bash
make tf-validate
```

```bash
make tf-test
```

There is no `apply` target by design.

## Milestone 0 deliverables

| # | Deliverable | Status |
|---|---|---|
| 01 | [AWS environment inventory](docs/milestone-0/01_AWS_Environment_Inventory.md) | **NOT PERFORMED** — no AWS access; script provided |
| 02 | [Direct Connect and routing report](docs/milestone-0/02_Direct_Connect_Routing_Report.md) | **NOT PERFORMED** — depends on 01 |
| 03 | [FortiAnalyzer forwarding compatibility](docs/milestone-0/03_FortiAnalyzer_Forwarding_Compatibility.md) | Done from official PDFs (7.6.7 CLI ref, 7.6.9 release notes); 7 items need a real unit |
| 04 | [AWS service availability](docs/milestone-0/04_AWS_Service_Availability.md) | Done; region presence from price files, limits PARTIAL |
| 05 | [Bedrock AgentCore and models](docs/milestone-0/05_Bedrock_AgentCore_Model_Availability.md) | Done; needs account confirmation |
| 06 | [Architecture](docs/milestone-0/06_Architecture.md) | Design |
| 07 | [Security threat model](docs/milestone-0/07_Security_Threat_Model.md) | Design |
| 08 | [Resource inventory (planned)](docs/milestone-0/08_Resource_Inventory.md) | Design |
| 09 | [Cost estimate](docs/milestone-0/09_Cost_Estimate.md) | Done from Mumbai list prices (Dec 2026) |
| 10 | [Missing prerequisites](docs/milestone-0/10_Missing_Prerequisites.md) | 16 items |
| 11 | [Risk register](docs/milestone-0/11_Risk_Register.md) | 20 risks |
| 12 | [Milestone plan](docs/milestone-0/12_Implementation_Milestone_Plan.md) | Done |

## Read-only AWS discovery

```bash
AWS_REGION=ap-south-1 ./scripts/discovery/aws_readonly_discovery.sh
```

Uses only `describe-*`, `list-*` and `get-*` calls and refuses anything else. Minimum IAM policy: [`scripts/discovery/discovery-readonly-policy.json`](scripts/discovery/discovery-readonly-policy.json). Output goes to `discovery-output/` (git-ignored — it contains account IDs and CIDRs).

## Evidence labels used in the documents

- **VERIFIED** — read in an official document for the stated version.
- **PRICED-IN-MUMBAI** — a SKU exists in the ap-south-1 AWS price file.
- **PARTIAL** — official source for another version, or seen only as a search summary.
- **UNVERIFIED** — not confirmed; must not be relied on.
- **NOT PERFORMED / NOT IMPLEMENTED** — not done.

## Change control

No `terraform apply`, paid resource, FortiAnalyzer change, push or merge without explicit approval.
