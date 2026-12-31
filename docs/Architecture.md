# Architecture (as built)

**Status: NOTHING IS DEPLOYED.** This document describes the code in this repository. All tests ran
locally with synthetic data and emulated AWS services. Every AWS resource named here exists only as
Terraform that has never been applied.

Status words: **VERIFIED** = shown by a named test that runs locally. **NOT APPLIED** = defined in
Terraform only. **UNVERIFIED** = depends on something not available here. **NOT IMPLEMENTED** = not
built. **NOT TESTED** = built, never exercised.

Related documents: [Data_Flow.md](Data_Flow.md), [Security_Architecture.md](Security_Architecture.md),
[AI_Agent_Design.md](AI_Agent_Design.md). The original design is `docs/milestone-0/06_Architecture.md`;
section 6 lists where the build differs from it.

## 1. Pipeline in one paragraph

FortiAnalyzer 7.6.9 forwards syslog over TCP (TLS expected) to a collector container. The collector
writes every message to a disk spool before it reads more from the socket. A second container
publishes the spool to Kinesis Data Streams. Firehose copies the stream to an S3 raw archive. Two
independent consumers on the host read the same stream: a detection worker (rules, incidents,
alerts) and an indexer (OpenSearch, 7 days). An AI worker hands queued investigations to an agent
that runs in Bedrock AgentCore Runtime. A FastAPI backend with PostgreSQL serves a React interface
through an nginx reverse proxy.

## 2. Diagram

```mermaid
flowchart LR
  FAZ["FortiAnalyzer 7.6.9"] -- "syslog over TCP/TLS" --> RX

  subgraph HOST["One EC2 host, Docker Compose (docker-compose.yml)"]
    RX["collector<br/>soc_collector.receiver"] --> SPOOL[("spool<br/>/var/lib/soc/spool")]
    SPOOL --> PUB["kinesis-publisher<br/>soc_collector.publisher"]
    DET["detection-worker"]
    IDX["opensearch-indexer"]
    AIW["ai-worker<br/>(profile: ai)"]
    REP["report-worker<br/>(profile: reports)"]
    HW["health-worker"]
    PROXY["reverse-proxy<br/>nginx, TLS :443"] --> FE["frontend<br/>static files"]
    PROXY --> API["backend<br/>FastAPI"]
  end

  USERS["Analysts' browsers"] -- "HTTPS" --> PROXY
  PUB -- "PutRecords" --> KDS["Kinesis Data Streams"]
  KDS --> FH["Firehose"] --> S3RAW[("S3 raw archive<br/>90 days")]
  S3RAW --- ATH["Glue table + Athena workgroup"]
  KDS --> DET
  KDS --> IDX
  IDX -- "bulk index" --> OS[("OpenSearch<br/>7 days")]
  DET --> RDS[("RDS PostgreSQL")]
  DET -- "alerts" --> SNS["SNS alerts / escalation"]
  API --> RDS
  API -- "search" --> OS
  AIW --> RDS
  AIW <--> SQS["SQS ai-investigations + DLQ"]
  AIW -- "InvokeAgentRuntime" --> AC["AgentCore Runtime<br/>soc_ai.runtime_app"]
  AC -- "read only" --> RDS
  AC -- "search" --> OS
  AC -- "bounded queries" --> ATH
  AC -- "Converse" --> BR["Bedrock model<br/>NOT CHOSEN"]
  EB["EventBridge Scheduler"] --> RQ["SQS report-ticks"] --> REP
  REP --> RDS
  REP --> S3REP[("S3 reports")]
  API -- "download" --> S3REP
  HW -- "metrics" --> CW["CloudWatch alarms"] --> OPS["SNS operations"]
```

## 3. Components and where they run

### 3.1 Containers on the shared host

Source: `docker-compose.yml`. The file header states it was **NOT TESTED** with `docker compose up`
(no Docker daemon was available). Static policy checks on it are VERIFIED by
`hardening/tests/test_container_policy.py`.

| Service | Code | UID | Database role | Networks | CPU / memory limit | Starts by default |
|---|---|---|---|---|---|---|
| collector | `collector/soc_collector/receiver.py` | 2001 | none | ingest | 4 / 8g | yes |
| kinesis-publisher | `collector/soc_collector/publisher.py` | 2002 | none | aws-egress | 2 / 4g | yes |
| backend | `backend/soc_backend/main.py` | 2004 | soc_api | app, aws-egress | 2 / 2g | yes |
| detection-worker | `workers/soc_workers/detection/worker.py` | 2003 | soc_worker | aws-egress | 4 / 8g | yes |
| opensearch-indexer | `workers/soc_workers/indexer/worker.py` | 2010 | soc_indexer | aws-egress | 2 / 4g | yes |
| ai-worker | `ai/soc_ai/worker.py` | 2005 | soc_ai | aws-egress | 0.5 / 512m | no, profile `ai` |
| report-worker | `workers/soc_workers/reports/worker.py` | 2006 | soc_report | aws-egress | 1 / 1g | no, profile `reports` |
| health-worker | `workers/soc_workers/health/worker.py` | 2007 | soc_health | app, aws-egress | 0.25 / 256m | yes |
| frontend | `frontend/` (static build served by nginx) | 2008 | none | app | 0.5 / 128m | yes |
| reverse-proxy | `reverse-proxy/nginx.conf` | 2009 | none | edge, app | 1 / 256m | yes |
| db-migrate | alembic, `database/migrations/` | 2004 | soc_migrator | aws-egress | 1 / 512m | one-shot, profile `migrate` |
| opensearch-setup | `workers/soc_workers/indexer/setup.py` | 2010 | none | aws-egress | 1 / 512m | one-shot, profile `setup` |

Notes:

- Only two services publish a port: the collector (the FortiAnalyzer listener) and the reverse
  proxy (443, bound to one named private address). VERIFIED (static) by
  `test_only_the_collector_and_the_proxy_publish_ports_and_never_on_all_interfaces_for_the_ui`.
- The collector and the publisher share one image and the spool volume, and nothing else. The
  receiver has no AWS credentials and no network route to AWS APIs.
- The detection worker, indexer, AI worker, report worker and health worker share one image
  (`workers/Dockerfile`). The agent has its own image (`ai/Dockerfile`).
- The `app` network is internal. The backend has no published port.

### 3.2 AWS resources (all NOT APPLIED)

Source: `infrastructure/terraform/environments/prod/main.tf` and `variables.tf`. Values are the
variable defaults. They are sizing hypotheses, not measurements.

| Resource | Module | Default |
|---|---|---|
| EC2 host | `modules/ec2` | r7i.2xlarge, Ubuntu 24.04, private subnet, no public IP, IMDSv2 with hop limit 1 |
| EBS data volumes | `modules/ebs` | spool 500 GB, application data 100 GB, encrypted |
| Kinesis stream | `modules/kinesis` | provisioned, 6 shards, 168 h retention, KMS |
| Firehose | `modules/firehose` | GZIP, 128 MB or 300 s buffers, hourly `year=/month=/day=/hour=` prefixes |
| S3 buckets | `modules/s3` | raw archive (90 days, versioned, delete denied), Athena results (30 days), reports (365 days), access logs |
| Glue + Athena | `modules/glue-athena` | table `raw_events` with partition projection; workgroup with a 10 GiB scan limit per query |
| RDS PostgreSQL | `modules/rds` | version 17, db.m7g.large, Multi-AZ, IAM authentication, 14-day backups |
| OpenSearch | `modules/opensearch` | 2.19, VPC domain, 3 data nodes r7g.xlarge.search with 400 GB each, 3 dedicated masters |
| SNS | `modules/sns` | topics `alerts`, `escalation`, `operations` |
| SQS | `modules/sqs` | `ai-investigations` and `report-ticks`, each with a dead-letter queue |
| EventBridge Scheduler | `modules/report-scheduler` | one tick every 5 minutes to `report-ticks` |
| AgentCore Runtime | `modules/ai-runtime` | execution role and security group always; the runtime only when `ai_runtime_image` is set |
| IAM | `modules/iam` | one instance role plus one role per workload |
| KMS | `modules/kms` | eight keys: data, ebs, rds, opensearch, secrets, ecr, ops, logs |
| ECR | `modules/ecr` | immutable tags, scan on push |
| CloudWatch | `modules/monitoring` | alarms and one dashboard, to the operations topic |
| VPC endpoints | `modules/vpc-endpoints` | **none by default** (`interface_endpoint_services = []`) |
| Network | `modules/network` | reads an existing VPC; adds optional private subnets and security groups only |

Terraform tests under `infrastructure/terraform/environments/prod/tests/*.tftest.hcl` run against a
mocked provider. They check the plan, not AWS.

## 4. How the parts connect

| From | To | Protocol | Authentication |
|---|---|---|---|
| FortiAnalyzer | collector | syslog over TCP, TLS 1.2+ when a certificate is configured | source address allow-list; optional client certificate |
| collector | kinesis-publisher | files on the shared spool volume | Unix group `soc-spool` (GID 2100) |
| kinesis-publisher | Kinesis | HTTPS `PutRecords` | role `collector-publisher` |
| Kinesis | Firehose, S3 | AWS managed | Firehose delivery role |
| detection-worker, opensearch-indexer | Kinesis | HTTPS `GetRecords` polling | per-workload role |
| workers, backend | PostgreSQL | TLS `verify-full` | IAM database token, one database role each |
| opensearch-indexer, backend, report-worker, agent | OpenSearch | HTTPS | SigV4, mapped to `soc_indexer` or `soc_reader` |
| detection-worker | SNS | HTTPS | role `detection-worker` |
| ai-worker | SQS, AgentCore | HTTPS | role `ai-worker` |
| agent runtime | PostgreSQL, OpenSearch, Athena, Bedrock | TLS | AgentCore execution role `ai-agent`, database role `soc_ai_reader` |
| browser | reverse-proxy | HTTPS | session cookie after OIDC login |
| reverse-proxy | backend, frontend | HTTP on the internal `app` network | none (network isolation) |

The backend never calls SQS, Kinesis, Bedrock or AgentCore. Its IAM policy
(`data.aws_iam_policy_document.backend` in `main.tf`) allows only the database login, event search,
report download and reading CloudWatch metrics.

## 5. Design decisions actually taken

| Decision | Evidence in code | Consequence |
|---|---|---|
| One shared host running Docker Compose | `module "host"` in `main.tf`, tagged `poc-single-point-of-failure`; all services in `docker-compose.yml` | Single point of failure for ingestion and for the interface. CPU and memory limits and `oom_score_adj: -500` protect the collector from the other services. Behaviour of the limits at run time: NOT TESTED |
| No load balancer | No `aws_lb` resource in any module. The reverse proxy publishes 443 on `SOC_UI_BIND_IP`. Security group rule `ui_https` in `modules/network/main.tf` admits `ui_client_cidrs` only | TLS ends at the nginx container. The certificate and key are files in `/etc/soc/tls`; their source is an open decision (`reverse-proxy/nginx.conf` header) |
| Spool before Kinesis | `receiver.py` awaits `spool.append` (write + fsync) before the next socket read. `publisher.py` moves the checkpoint only after every record is confirmed | An AWS outage does not stop intake until the spool is full. Then the receiver stops reading and TCP pushes back on FortiAnalyzer. VERIFIED: `collector/tests/test_failure.py::test_aws_outage_spools_then_delivers_everything`, `::test_spool_full_applies_backpressure_end_to_end` |
| Receiver and publisher are separate processes | Two services, two UIDs; only the publisher mounts credentials | A compromised listener holds no AWS permission |
| Deterministic detection before AI | `detection/engine.py` is pure in-memory rule evaluation. Queueing an investigation is one INSERT in the incident's transaction (`detection/sink.py`, `_queue_investigation`). The ai-worker is behind a Compose profile | Incidents and alerts are produced with the AI switched off. VERIFIED: `workers/tests/test_detection_pipeline.py::test_stream_to_incident_end_to_end` |
| Detection starts in observe mode | `SOC_DETECTION_MODE` defaults to `observe` (`docker-compose.yml`, `sink.py`) | Detections are recorded; no incident and no alert until the mode is set to `enforce` |
| Detection and indexing are separate consumers | Two services, consumer names `detection` and `indexer`, separate rows in `stream_checkpoints` (`workers/soc_workers/stream.py`) | An OpenSearch outage does not delay detection. VERIFIED: `workers/tests/test_stream.py::test_consumers_have_independent_positions` |
| One consumer instance per name | PostgreSQL advisory lock in `stream.py` (`acquire_lock`); no lease balancing | No horizontal scaling of a consumer. One detection process per shard is NOT IMPLEMENTED |
| IAM database tokens through a credential broker | `backend/soc_backend/db.py` (`_iam_token`), `awsauth.py`, `deployment/host/soc-credential-broker.sh`, `modules/iam/main.tf`, IMDS hop limit 1 in `modules/ec2/main.tf` | No database password and no AWS key in any container. The broker is NOT TESTED against AWS. The host bootstrap template does not install it; `deployment/host/install-host.sh` does, run by hand on the host |
| Database outbox for alerts and AI requests | `notification_records` and `ai_investigations` rows are written in the transaction that creates the incident; separate loops deliver them (`workers/soc_workers/alerts.py`, `ai/soc_ai/worker.py`) | An SNS or SQS outage delays delivery; it does not lose the request |
| Archive stores the envelope, not the bare line | `collector/soc_collector/envelope.py`; Glue columns in `modules/glue-athena/main.tf` | The original bytes are recoverable from `raw` or `raw_b64`, with an event ID and a hash |
| No model default | `AgentSettings.from_env` raises without `SOC_AI_MODEL_ID` (`ai/soc_ai/agent.py`); `ai_model_id` is null in Terraform | The agent cannot start until a model is chosen and approved |

## 6. Differences from the original design

Compared with `docs/milestone-0/06_Architecture.md`.

| # | Original design | As built | Where to check |
|---|---|---|---|
| 1 | Internal ALB in front of the reverse proxy | No load balancer. nginx publishes 443 on the host's private address | `docker-compose.yml` (reverse-proxy), `modules/network/main.tf` |
| 2 | The detection worker also indexes into OpenSearch ("one read of the stream") | Separate `opensearch-indexer` service with its own checkpoint, UID and database role | `workers/soc_workers/indexer/worker.py` |
| 3 | Detection worker writes normalized NDJSON to an S3 "normalized" bucket | NOT IMPLEMENTED. No such bucket. Normalization is repeated in memory by each consumer | `workers/soc_workers/normalize.py`, `module "s3"` in `main.tf` |
| 4 | AI tools call read-only endpoints of the SOC API; the agent holds no data-store credentials | The agent reads PostgreSQL, OpenSearch and Athena directly, with a read-only database role and its own IAM role | `ai/soc_ai/data.py`, `ai/soc_ai/runtime_app.py`, `data.aws_iam_policy_document.ai_agent` |
| 5 | The API sends the investigation request to SQS | The API (or the detection worker) inserts a database row. The ai-worker sends it to SQS and later consumes it | `backend/soc_backend/api/records.py`, `ai/soc_ai/worker.py` (`Dispatcher`) |
| 6 | The API queries Athena for archive data | NOT IMPLEMENTED in the backend. Only the agent's `query_historical_events` tool queries Athena. The interface searches the 7-day store only | `backend/soc_backend/eventstore.py`, `ai/soc_ai/archive.py` |
| 7 | EventBridge Scheduler invokes the report worker | The scheduler puts a tick on an SQS queue that the report worker polls. Without a queue the worker uses its own 5-minute timer | `modules/report-scheduler/main.tf`, `workers/soc_workers/reports/worker.py` |
| 8 | Publisher on networks `ingest` and `aws-egress`; workers and backend on a `data` network; health worker on all networks | Publisher on `aws-egress` only. The `data` network is declared and used by no service. Health worker on `app` and `aws-egress` | `docker-compose.yml` |
| 9 | Separate `collector` and `application` Terraform compute modules on one instance | One `modules/ec2` instance named `host` | `main.tf`, `module "host"` |
| 10 | Default model: Sonnet 5 through an India inference profile, pending confirmation | No default at all. `ai_model_id = null` | `variables.tf`, `ai/soc_ai/agent.py` |
| 11 | All images pinned by digest | Base images are pinned by digest in the Dockerfiles. Application images are referenced by a tag variable; ECR tags are immutable | `*/Dockerfile`, `modules/ecr/main.tf` |
| 12 | Collector is "receiver + parser" | The receiver only extracts the device serial for the partition key. Full parsing happens in the consumers, which import `soc_collector.parser` | `collector/soc_collector/receiver.py`, `workers/soc_workers/normalize.py` |
| 13 | Envelope fields as listed | Same fields, plus an optional `truncated` flag for a message cut off by a connection loss or shutdown | `collector/soc_collector/envelope.py` |
| 14 | "Live feed over SSE" | `/api/v1/stream` sends incident created/updated notifications. There is no live event feed | `backend/soc_backend/api/system.py` |
| 15 | Health alarms go to "SNS" | A separate `operations` topic with its own KMS key, distinct from the analysts' alert topics | `module "ops_sns"` in `main.tf` |

Unchanged from the design: purpose-built collector with a write-ahead spool, partition key (device
serial, else FortiAnalyzer ID), ULID event IDs assigned at receipt, per-shard checkpoints, SQS with a
dead-letter queue between detection and AI, PostgreSQL 17, administration through SSM Session
Manager (role policy only, NOT APPLIED), no public IP addresses.

## 7. Capacity: what was measured

All numbers below come from `docs/milestone-9/Performance_Test_Report.md`. They were measured in
one 4-CPU sandbox with synthetic events, a loopback network and an in-memory stand-in for Kinesis.
They are not a production capacity statement.

| Measure | Sandbox result |
|---|---|
| Collector intake at the 60 GB/day baseline (about 990 events/s) | 0 events lost; receiver about 2.3% of one core |
| Collector intake at 10x | 9,905 events/s, 0 lost |
| Detection engine, one process, all 16 rules | 8,951 events/s (below the 10x burst rate; it lags and catches up) |
| Indexer, one process, one local node | 6,155 events/s |
| Spool overhead | 1.41 bytes on disk per raw byte for 700-byte events |
| Collector killed with SIGKILL | 500 events lost per crash (one sender write; TCP syslog has no acknowledgement) |

A five-day spool backlog was NOT TESTED; the report extrapolates it. The mean event size of real
FortiAnalyzer traffic is UNVERIFIED, and the 500 GB spool does not hold five days if the mean event
is smaller than about 500 bytes (same report, section 3).

## 8. Known limits of this architecture

- One host, one Availability Zone for collection and the interface. Recovery is a rebuild
  (`docs/runbooks/11_EC2_Rebuild.md`).
- If the collector or the link from FortiAnalyzer is down, only FortiAnalyzer's own forwarding
  buffer protects the data. Its size and behaviour are UNVERIFIED (no device was available).
- The exact line layout and TCP framing FortiAnalyzer 7.6.9 forwards are UNVERIFIED. The framer
  accepts both RFC 6587 framings and the parser tolerates an unknown header
  (`collector/soc_collector/framing.py`, `parser.py`).
- With no VPC endpoints created by default and no egress outside the VPC in the host security
  group, no container can reach an AWS API until `interface_endpoint_services` is decided.
- The identity provider is not chosen. Login was tested with a fake provider only
  (`backend/tests/fake_idp.py`).
- The rate limiter in the API is in memory, per process (`backend/soc_backend/middleware.py`). It
  is correct for one backend container only.
