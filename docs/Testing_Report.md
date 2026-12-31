# Testing Report

**Status: all tests were run locally in a sandbox (4 CPUs, 15 GB), with synthetic data and emulated AWS services.**
No test has run in AWS, against a real FortiAnalyzer, or with a real identity provider. Results from the last full
run on 2026-12-31 (Milestone 10). All fixtures are synthetic. No production data was used.

## 1. Automated suites — last run

| Suite | Command | What it runs against | Result |
|---|---|---|---|
| Backend API | `make backend-test` | Real PostgreSQL 16, fake OIDC provider | 177 passed |
| Workers (detection, indexer, reports, health) | `make workers-test` | Real PostgreSQL, real local OpenSearch (no security), emulated Kinesis/SNS/SQS/S3/CloudWatch | 159 passed, 1 skipped |
| Collector | `make collector-test` | Real sockets and files, emulated Kinesis | 79 passed |
| Pipeline (archive, verify, replay) | `make pipeline-test` | Emulated S3 and Kinesis | 22 passed |
| AI | `make ai-test` | Real PostgreSQL, scripted model, emulated SQS | 72 passed |
| Container, Compose and supply-chain policy | `make hardening-test` | Repository files | 33 passed |
| Detection rule self-tests | `make rules-test` | Each rule's own cases | 16 rules, 40 cases, 0 failures |
| Terraform | `make tf-fmt-check`, `make tf-test` | Mocked provider, no AWS | clean; 51 passed, 0 failed |
| Web interface | typecheck, lint, unit, build | - | clean; 19 passed |
| Browser end-to-end | `scripts/dev/run-ui-e2e.sh` | Real backend and database behind the shipped proxy configuration over TLS | 15 passed |
| Security scan | `make security-scan` | Lock files, source, Terraform, Dockerfiles | no findings (1 documented exception) |
| Same Python suites on the locked image dependencies | fresh environment from `ai/requirements.lock` | as above | 171 / 159+1 skipped / 79 / 22 / 72 passed (run before the Milestone 10 fixes added tests) |

The one skipped test needs an OpenSearch node with the security plugin: **NOT TESTED**.

## 2. Required test list (plan, part 18) and where each is covered

### Unit

| Required | Where | Status |
|---|---|---|
| Parser, normalizer | `collector/tests/`, `workers/tests/` | PASS; real 7.6.9 samples UNVERIFIED |
| Collector, Kinesis publisher | `collector/tests/` | PASS |
| Detection rules, correlation | `workers/tests/`, rule self-tests | PASS |
| Incident lifecycle | `backend/tests/` | PASS |
| AI response validation | `ai/tests/` | PASS |
| Authentication, RBAC, APIs | `backend/tests/` | PASS (fake identity provider) |
| Reports | `workers/tests/test_reports.py` | PASS |

### Integration

| Required | How it was tested | Status |
|---|---|---|
| FAZ-format sample → collector | Synthetic lines built from vendor documentation | PARTIAL: no real sample |
| Collector → Kinesis | Emulated Kinesis | PASS (emulated); AWS NOT PERFORMED |
| Kinesis → S3 | Firehose is Terraform only; archive reader and verifier tested on emulated S3 | NOT PERFORMED |
| Kinesis → OpenSearch | Emulated Kinesis, real local OpenSearch | PASS (local) |
| Athena historical queries | Query builder and result handling with a stub client | NOT PERFORMED against Athena |
| Incident creation | Real PostgreSQL | PASS |
| SQS → AgentCore | Emulated SQS; the real agent SDK and runtime application run locally with a scripted model | NOT PERFORMED against AgentCore |
| AI tools → evidence retrieval | Real PostgreSQL and local OpenSearch | PASS (local) |
| Dashboard → FastAPI | Browser end-to-end tests | PASS |
| Authentication → authorization | Backend tests, browser tests | PASS (fake identity provider) |

### Failure

| Required | Evidence | Status |
|---|---|---|
| Direct Connect outage, AWS endpoint outage | Publisher against an unreachable endpoint; backlog and recovery measured (`docs/milestone-9/Failure_Recovery.md`) | PASS (emulated) |
| Kinesis throttling | Throttled responses injected | PASS (emulated) |
| Firehose delivery failure | Alarm and runbook only | NOT PERFORMED |
| OpenSearch outage | Node stopped during indexing | PASS (local) |
| EC2 restart, collector crash | Process killed and restarted; about 500 in-flight events lost per crash | PARTIAL |
| Spool full | Receiver stops reading (backpressure to the sender), resumes when space returns, nothing stored is dropped | PASS |
| Duplicate events, malformed records | Deduplication by event ID; dead letters | PASS |
| AI timeout, SQS backlog | Scripted timeouts; queue tests | PASS (emulated) |
| RDS connection failure | Database stopped under the API: 503 with `Retry-After` | PASS (local) |

### Performance (sandbox, synthetic events — not a capacity guarantee)

Detail: `docs/milestone-9/Performance_Test_Report.md`.

| Test | Result |
|---|---|
| Average (1×, 60 GB/day equivalent) | 2.3% of one CPU core, 0 events lost |
| 5× | 10.9% of one core, 0 lost |
| 10× burst | 25.1% of one core, 0 lost |
| Maximum | 35,685 events/s (about 36×) |
| Outage and replay | 2,868,500 events: 0 lost, 0 duplicated; drain 189 MB/s unthrottled |
| Five-day spool recovery | **Extrapolated**, not measured: about 22 hours at 6 shards |
| Detection / indexer, single process | 8,951 / 6,155 events/s |
| API | p95 at or below about 200 ms |

Zero data loss is shown **only for these runs**. It is not claimed for production.

## 3. Added in Milestone 10

| Test | Why |
|---|---|
| Stream closes after sign-out, user disable or role removal (3 cases) | An open stream kept delivering after access was withdrawn |
| Stream accepts a `Last-Event-ID` without a time zone | It caused a 500 |
| Rotating the session cookie does not reset the rate limit | The limiter keyed on an unvalidated cookie |
| API documentation is off by default | It was on by default without login |
| Detection database role cannot read users, audit content, notes, configuration, reports | The role could read every table |
| Images compose pulls = images built = ECR repositories | One repository name did not match |
| Python images install only hash-locked packages; lock files have a hash per package | Supply chain |
| Root build context is an allow-list | Supply chain |
| Every AWS-calling service receives the endpoint settings | Only one service did |
| Host install writes a broker entry for every credentials mount | Two services were missing from the manual procedure |
| Settings template lists every compose variable and no secret | The template is new |

## 4. Not tested

| Area | Reason |
|---|---|
| Anything in AWS (Terraform plan and apply, IAM, endpoints, Firehose, Athena, AgentCore, RDS, OpenSearch Service, SNS delivery, alarms) | No approval, no credentials |
| Container image build, image scan, `docker compose up` | No Docker daemon in the authoring environment |
| Host bootstrap, credential broker, host install on a real instance | No instance |
| Real FortiAnalyzer 7.6.9 logs and forwarding behaviour | No sample, no access |
| Real identity provider | Not chosen |
| A real model | Not chosen |
| Secured OpenSearch (fine-grained access control, SigV4) | Needs the service |
| Load, failover and restore in AWS | Needs approval |
| Penetration test of a deployed system | Nothing deployed |
