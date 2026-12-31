# Production Readiness Checklist

**Verdict: NOT READY for production.** The software is built and tested locally. Nothing has been deployed, no
Terraform plan has been run against the account, no container image has been built, and no real FortiAnalyzer log
has been seen. This document lists what is proven, what is not, and what must happen before go-live.

Status words: **PASS** (evidence named), **PARTIAL** (part proven, the gap is stated), **NOT PERFORMED** (could not
be done without AWS, Docker or approval), **UNVERIFIED** (depends on information not yet provided),
**NOT IMPLEMENTED**, **OPEN** (a decision the project owner must make). No row is marked PASS without evidence in
this repository.

## 1. Blockers (must be closed before any deployment)

| # | Blocker | Why it blocks | Who closes it | Status |
|---|---|---|---|---|
| B1 | Approval to create paid AWS resources, and a budget amount | Change-control rules 5 and 6; `monthly_budget_limit_usd` is unset, so no budget alarm would exist | Project owner | OPEN |
| B2 | Read-only AWS discovery has not been run | VPC, subnets, existing endpoints, routes and the security baseline are unknown | Operator with read-only access (`scripts/discovery/`) | NOT PERFORMED |
| B3 | No route from the host to AWS service APIs is defined | Terraform creates no interface endpoints by default and host egress is limited to the VPC and S3; without a route no service can reach Kinesis, CloudWatch, SQS, SNS, STS, ECR, SSM or Bedrock | Network team + discovery output (`interface_endpoint_services`, private DNS decision) | OPEN |
| B4 | No route from the host to package sources | The bootstrap installs Docker from the vendor repository; AWS CLI must also be installed; neither is reachable with the default egress | Network team (proxy, mirror or pre-built machine image) | OPEN |
| B5 | Identity provider not chosen; no network path to it | Nobody can sign in. Authentication was tested with a fake provider only | Identity team | OPEN |
| B6 | TLS certificates (web interface, collector) and the UI host name | The reverse proxy and the TLS listener cannot start without them | PKI owner | OPEN |
| B7 | FortiAnalyzer inputs: source addresses, port, sample 7.6.9 logs | Two Terraform variables have no default; the parser was written from documentation and has never seen a real log line | FortiAnalyzer administrator | OPEN / UNVERIFIED |
| B8 | Container images never built or scanned | No Docker in the authoring environment. A Dockerfile error would only appear at build time | Build machine with Docker and Trivy (`deployment/images/build-images.sh`) | NOT PERFORMED |
| B9 | Terraform plan never run | Only offline validation and mocked-provider tests exist. Real provider errors, quotas and name clashes are unknown | Operator, after B1–B3, B7 | NOT PERFORMED |
| B10 | Security baseline of the account (CloudTrail, GuardDuty, Security Hub, Config) | Not in this Terraform. If the organisation does not provide it, API activity in the account is unaudited | Cloud security team | UNVERIFIED |
| B11 | Alert, escalation and operations recipients | The three SNS topics would have no subscribers: alarms and alerts would reach nobody | SOC lead | OPEN |
| B12 | Host bootstrap and credential broker never run on a real instance | cloud-init script, volume mounting and `aws sts assume-role` per service are untested | First deployment in a non-production window | NOT PERFORMED |

## 2. Required before go-live (after first deployment)

| # | Item | Status |
|---|---|---|
| G1 | End-to-end test in AWS with real FortiAnalyzer logs: counts compared at FortiAnalyzer, collector, Kinesis, S3, OpenSearch | NOT PERFORMED |
| G2 | Load test in AWS at 1×, 5× and 10× of the measured rate | NOT PERFORMED (sandbox results only) |
| G3 | Failure tests in AWS: Direct Connect loss, endpoint loss, host restart, OpenSearch outage, RDS failover | NOT PERFORMED (local emulation only) |
| G4 | Restore tests in AWS: RDS snapshot restore, archive replay, host rebuild from `docs/runbooks/11_EC2_Rebuild.md` | NOT PERFORMED |
| G5 | Spool size confirmed against the real mean event size (500 GB is too small below about 500 bytes per event for five days) | UNVERIFIED |
| G6 | One week in detection `observe` mode; rules reviewed against real traffic before `enforce` | NOT PERFORMED |
| G7 | AI model chosen, evaluated and approved (`ai_model_id` is unset); AI stays disabled until then | OPEN |
| G8 | Recovery objectives accepted; EBS snapshot schedule and a backup for `/etc/soc` decided | OPEN |
| G9 | Penetration test of the deployed web interface and API | NOT PERFORMED |
| G10 | Runbooks walked through by the operations team on the real system | NOT PERFORMED |
| G11 | Direct Connect encryption and FortiAnalyzer buffering during an outage confirmed | UNVERIFIED |

## 3. Requirement status by area

### 3.1 Ingestion and archive

| Requirement | Evidence | Status |
|---|---|---|
| Collector receives syslog over TCP/TLS, allow-lists sources, stores before acknowledging | `collector/tests/` (79 tests) | PASS (local) |
| Parses FortiAnalyzer 7.6.9 forwarded logs | Tests use synthetic lines built from vendor documentation | UNVERIFIED |
| Durable spool, replay after outage, no duplicates downstream | `docs/milestone-9/Performance_Test_Report.md` (0 lost, 0 duplicated of 2,868,500 synthetic events) | PASS (sandbox) |
| Crash safety | A collector crash loses the in-flight batch (about 500 events measured) | PARTIAL |
| Kinesis → Firehose → S3, 90-day archive, Glue/Athena | Terraform + `pipeline/tests/` with emulated AWS | NOT APPLIED |
| Five-day outage recovery | Extrapolated to about 22 hours at 6 shards; not measured | UNVERIFIED |

### 3.2 Detection, search, incidents

| Requirement | Evidence | Status |
|---|---|---|
| Deterministic rules with self-tests | 16 rules, 40 cases (`detection-rules/`, selftest runs in the image build) | PASS |
| Incident lifecycle, correlation, deduplication | `backend/tests/`, `workers/tests/` on real PostgreSQL | PASS (local) |
| OpenSearch 7-day index | `workers/tests/` on a local OpenSearch node without security | PARTIAL (secured domain NOT TESTED) |
| Throughput at 10× burst | Detection 8,951 events/s, indexer 6,155 events/s single process, below a 10× burst | PARTIAL (backlog drains after the burst; scaling NOT TESTED) |

### 3.3 Web interface, API, access control

| Requirement | Evidence | Status |
|---|---|---|
| OIDC login, sessions, CSRF | `backend/tests/` with a fake identity provider | PARTIAL (real provider UNVERIFIED) |
| RBAC enforced in the API | `backend/tests/test_authz.py`, `test_security.py` | PASS (local) |
| Audit trail append-only | Trigger + privileges; restore drill probes | PASS (local) |
| React interface | typecheck, lint, 19 unit tests, 15 browser tests through the shipped proxy configuration | PASS (local) |
| API reference | `docs/API_Documentation.md`, generated from the running application (71 operations) | PASS |

### 3.4 AI investigation

| Requirement | Evidence | Status |
|---|---|---|
| Agent with allow-listed read-only tools, evidence validation, budgets | `ai/tests/` (72 tests) with a scripted model | PASS (local) |
| Runs on Bedrock AgentCore Runtime with an approved model | No model chosen; runtime never created | NOT PERFORMED |
| No OpenAI | Code and lock files searched | PASS |

### 3.5 Reporting, alerting, monitoring

| Requirement | Evidence | Status |
|---|---|---|
| Scheduled and on-demand reports (PDF, XLSX, CSV) | `workers/tests/test_reports.py` | PASS (local) |
| SNS alerts with rate limit and escalation | `workers/tests/` with emulated SNS | PASS (local); delivery NOT PERFORMED |
| CloudWatch alarms and dashboard | 30 alarms in Terraform; coverage table in `docs/Monitoring_Runbook.md` | NOT APPLIED; partial coverage for EBS file-system use, ingestion-rate drop and the public listener |
| 13 runbooks | `docs/runbooks/` | Written; NOT exercised |

### 3.6 Security

| Requirement | Evidence | Status |
|---|---|---|
| Dependency audit of every package in every Python image | `hardening/security-scan.sh` over the four lock files: no known vulnerabilities, 1 documented exception (pillow CVE-2026-137940, no fix published) | PASS |
| Hash-locked image dependencies | `*/requirements.lock`, `hardening/tests/test_container_policy.py` | PASS |
| Static analysis, Terraform and Dockerfile policy scans | Same script: no findings, documented skips in `hardening/.checkov.yaml` | PASS |
| Container hardening (non-root, read-only, no capabilities, limits) | Policy tests (33) | PASS (definition); runtime NOT TESTED |
| Image vulnerability scan | Script step exists | NOT PERFORMED |
| Least-privilege IAM and database roles | `docs/IAM_Permissions.md`; role tests on local PostgreSQL | PARTIAL (IAM NOT APPLIED) |
| Secrets | No secrets in the repository or in `/opt/soc/.env`; TLS key and OIDC secret are host files without backup | PARTIAL |
| Encryption in transit and at rest | TLS settings and KMS keys in code and Terraform | NOT APPLIED |

### 3.7 Infrastructure and deployment

| Requirement | Evidence | Status |
|---|---|---|
| Terraform for all resources | `terraform fmt`, `terraform test` 51 passed (mocked provider) | NOT APPLIED |
| Terraform plan | `infrastructure/terraform/preplan-check.sh` fails here as designed (no input files) | NOT PERFORMED |
| Container images | Six Dockerfiles, digest-pinned bases; each lock file installs cleanly and all suites pass on the locked versions | PARTIAL (images NOT BUILT) |
| Deployment procedure | `docs/Deployment_Guide.md`; host install script tested on files only | NOT PERFORMED |
| Rollback | `docs/Rollback_Plan.md`; migration round trip and restore drill local | NOT TESTED in AWS |
| Cost | `docs/Cost_Estimation.md`: list prices × code defaults; no budget approved | UNVERIFIED |
| High availability of collection | One EC2 host. Collection stops while it is down; FortiAnalyzer-side buffering UNVERIFIED | NOT IMPLEMENTED (accepted for the proof of concept; decision needed for production) |

### 3.8 Documentation (PART 20)

All 21 required documents exist. Index: `docs/README.md`. They were written from the code; operational documents
describe procedures that have not been run.

## 4. Known design limits to accept or change

| Limit | Consequence |
|---|---|
| Single shared host, no load balancer | Host loss stops collection, API and interface until rebuild |
| No cross-region copy of archive or database | A regional event loses the platform |
| Host root can assume every workload role | Host compromise is full platform compromise (`docs/Security_Architecture.md`) |
| AI archive tool selects partitions by receive time | Late-published events can be missed by an archive query |
| Retention | Only sessions and the search index expire automatically. Audit, incidents, detections, notifications and dead letters are kept indefinitely |
| Health-page thresholds are separate from CloudWatch alarm thresholds | The page and the alarms can disagree |

## 5. Suggested order to reach go-live

1. Close B1, B2, B7, B11 (decisions and discovery).
2. Decide B3, B4 with the network team; set `interface_endpoint_services`.
3. Run the pre-plan check and the plan (B9); review; approve.
4. Build and scan images (B8).
5. Apply in a maintenance window; host bootstrap and install (B12); follow `docs/Deployment_Guide.md`.
6. Forward from one FortiAnalyzer; run G1–G5.
7. One week in `observe` mode (G6); operations walk-through (G10); penetration test (G9).
8. Go-live decision by the project owner with this checklist updated.
