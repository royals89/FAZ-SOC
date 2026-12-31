# Milestone 10 Report — Deployment readiness

**Verdict: NOT READY for production.** The code, the Terraform and the procedures are complete enough to request
a Terraform plan. Nothing has been deployed. The Terraform plan, the container image build and scan, and every
AWS-side test are **NOT PERFORMED**: there is no approval, no AWS access and no Docker host in the authoring
environment. Twelve blockers are listed in [Production_Readiness_Checklist.md](../Production_Readiness_Checklist.md).

## 1. Implementation summary

| Plan item | What was done | Status |
|---|---|---|
| Terraform plan | Pre-plan check script (no AWS call): input files present and untracked, no placeholders, every required variable set, format, mocked-provider tests. Plan procedure in the deployment guide | Plan **NOT PERFORMED**. The check fails here as designed: the input files do not exist |
| Container images | Every Python image now installs only from a lock file with exact versions and SHA-256 hashes. Build, scan and push script with the commit ID as tag. Allow-list build context. Each lock file installs cleanly in a fresh environment and all Python suites pass on the locked versions | Images **NOT BUILT**, **NOT SCANNED** |
| Deployment procedure | [Deployment_Guide.md](../Deployment_Guide.md): 11 steps with approval gates. Host install script (compose file, credential broker, broker configuration for all nine roles). Settings template for the host | **NOT PERFORMED**; file handling of the install script tested locally |
| Rollback | [Rollback_Plan.md](../Rollback_Plan.md): per layer, what each database downgrade deletes, what cannot be rolled back | **NOT TESTED** in AWS |
| Production readiness review | [Production_Readiness_Checklist.md](../Production_Readiness_Checklist.md): 12 blockers, 11 go-live items, status per requirement with evidence | Done |
| Documentation (plan part 20) | All 21 documents exist, written from the code. Index: [docs/README.md](../README.md) | Done |

### Defects found by the review and fixed

The documents were written by reading the code. That reading found defects; the ones below were fixed and tested.

| # | Defect | Effect if deployed | Fix |
|---|---|---|---|
| 1 | ECR repository was named `worker`; Compose pulls `workers` | Six services could not pull their image | Repository renamed; test keeps build list, Compose and ECR in step |
| 2 | Only the Kinesis publisher received the AWS endpoint addresses | With endpoints without private DNS (the default), eight services could not reach AWS | One shared settings block for every AWS-calling service |
| 3 | The manual host procedure had no broker entry for the report and health workers | Both would have had no credentials | Install script generates all nine entries from the Terraform output |
| 4 | Where the compose file and its settings live on the host was undefined | Deployment could not be followed | `/opt/soc/docker-compose.yml`, `/opt/soc/.env`, template with every variable |
| 5 | The detection worker's database role could read every table | A compromised worker could read users, audit content and analyst notes | Read access limited to the ten tables it needs |
| 6 | An open live stream kept delivering after sign-out, user disable or role removal | Withdrawn access stayed effective until the session limit (8 hours by default) | Stream re-checks every 30 seconds and closes |
| 7 | A `Last-Event-ID` without a time zone caused HTTP 500 | Error on reconnect from some clients | Read as UTC, bounded |
| 8 | Rate limit keyed on an unvalidated cookie | A client could reset its limit by changing the cookie | Additional ceiling per client address |
| 9 | Interactive API documentation was on by default, without login | API description exposed to anyone who can reach the interface | Off by default |
| 10 | The collector-offline alarm could not fire for a publisher that never published | A dead-on-arrival publisher would go unnoticed | Metric counts from process start |
| 11 | The cost script counted 6 of the 8 KMS keys | Estimate was $2/month low | Fixed; figures re-derived |

Also corrected: the build-tool pins first chosen for the lock files had known advisories (caught by the scan, replaced);
stale "not implemented" texts in the API description; the rebuild runbook did not start the health and report workers.

## 2. Files created / modified

**Created**

- `deployment/images/lock-dependencies.sh`, `deployment/images/build-images.sh`
- `collector/requirements.lock`, `backend/requirements.lock`, `workers/requirements.lock`, `ai/requirements.lock`
- `.dockerignore`
- `deployment/host/install-host.sh`, `deployment/compose/soc.env.example`
- `infrastructure/terraform/preplan-check.sh`
- `docs/README.md` and 20 documents in `docs/`: Architecture, Deployment_Guide, AWS_Infrastructure,
  Collector_Configuration, FortiAnalyzer_Forwarding, Data_Flow, Database_Design, API_Documentation,
  AI_Agent_Design, Security_Architecture, IAM_Permissions, Network_Firewall_Matrix, Cost_Estimation,
  Backup_Recovery, Disaster_Recovery, Monitoring_Runbook, Troubleshooting, Testing_Report, Rollback_Plan,
  Production_Readiness_Checklist
- `docs/milestone-10/Milestone_10_Report.md`

**Modified**

- Dockerfiles: `collector`, `backend`, `workers`, `ai` (hash-locked installs, `pip check`)
- `docker-compose.yml` (shared AWS endpoint settings; header)
- `database/roles.sql` (detection role read access)
- `backend/soc_backend/`: `api/system.py`, `middleware.py`, `config.py`, `main.py`, `api/records.py`, `platform_metrics.py`
- `collector/soc_collector/publisher.py`
- `infrastructure/terraform/environments/prod/variables.tf`, `terraform.tfvars.example`
- `hardening/security-scan.sh` (audits the lock files; lock freshness check), `hardening/cost/validate_cost.py`,
  `hardening/tests/test_container_policy.py` (10 new tests)
- Tests: `backend/tests/test_stream.py`, `test_security.py`, `conftest.py`; `workers/tests/test_detection_pipeline.py`
- Runbooks 01, 05, 11 and the runbook README; Milestone 9 cost figures; `Makefile`; `README.md`; `.gitignore`

## 3. Tests performed

All local. Detail and the full required-test mapping: [Testing_Report.md](../Testing_Report.md).

## 4. Test results

| Suite | Result |
|---|---|
| Backend | 177 passed (was 171) |
| Workers | 159 passed, 1 skipped (needs a secured OpenSearch node) |
| Collector | 79 passed |
| Pipeline | 22 passed |
| AI | 72 passed |
| Container, Compose and supply-chain policy | 33 passed (was 23) |
| Detection rule self-tests | 16 rules, 40 cases, 0 failures |
| Terraform format and mocked-provider tests | clean; 51 passed, 0 failed |
| Web interface typecheck, lint, unit, build | clean; 19 passed |
| Browser end-to-end | 15 passed |
| Security scan (now over every locked package of every image) | no findings; 1 documented exception |
| Lock files match `pyproject.toml` | 4 of 4 |
| Each lock file installs with hash checking in a fresh environment | 4 of 4; `pip check` clean |
| Python suites on the locked versions | all passed |
| Database restore drill after the role change | passed (3,164 grants compared; 3,334 before the detection role was narrowed) |
| Pre-plan check | fails as designed (no input files) |
| Terraform plan, image build, image scan, deployment, rollback in AWS | **NOT PERFORMED** |

No test failed in the final run. During the work, new tests failed four times for reasons in the tests or in my
changes (a missing column grant, a wrong assertion, a missing import, a duplicated argument); each was fixed and rerun.

## 5. Known limitations

- Nothing was run in AWS, in Docker or against FortiAnalyzer. Every deployment step is unproven.
- No route from the host to AWS service APIs or to package sources is defined by default (blockers B3, B4).
- The host bootstrap does not install AWS CLI. The install script stops with a clear message if it is missing.
- The parser has never seen a real FortiAnalyzer 7.6.9 log line.
- One host: collection stops while it is down.
- Stream capacity check can be exceeded slightly under a burst of connections; an open stream does not re-check idle expiry.
- `DeadLettered` is published as a running total, so its alarm stays on until the publisher restarts.
- Retention exists only for sessions and the search index.
- Twelve documents were drafted by delegated review of the code and then reconciled with the fixes above. They cite
  files so they can be checked; they have not been reviewed by a second person.

## 6. Security findings

| Finding | Severity | State |
|---|---|---|
| Detection database role could read all tables | Medium | Fixed |
| Live stream outlived withdrawn access | Medium | Fixed |
| Rate limit bypass by cookie rotation | Low | Fixed |
| API documentation exposed by default | Low | Fixed |
| Dependencies not locked or hashed (carried from Milestone 9) | Medium | Fixed for all four Python images |
| Container images not scanned | Medium | Open: needs a Docker host. Scan step is in the build script; ECR scan-on-push is defined |
| Host root can assume every workload role; collector and proxy share the TLS directory | Medium | Open: design limit, documented |
| Account security baseline (CloudTrail, GuardDuty, Security Hub, Config) | Medium until confirmed | UNVERIFIED |
| Scheduler role KMS statement without a service condition; unused `secrets` KMS key | Low | Open |
| pillow CVE-2026-137940 | Low (not reachable) | No fix published |

## 7. Cost impact

- No AWS cost: nothing was created.
- Estimate corrected from $2,500 to **$2,502 per month** without interface endpoints, **$2,768** with 14 (two KMS keys
  were not counted). Milestone 0 expected $2,833. List prices recorded in Milestone 0, not actual charges.
- The interface endpoints needed to close blocker B3 are the largest undecided cost item (up to about $266 per month).
- No budget amount is approved. `monthly_budget_limit_usd` is unset, so no budget alarm would be created.

## 8. Next milestone

Milestone 10 is the last milestone in the plan. The next step is not more building; it is decisions and approvals:

1. Approve AWS spend and a budget amount; run the read-only discovery.
2. Provide: VPC and subnets, FortiAnalyzer source addresses and port, sample 7.6.9 logs, interface client addresses,
   identity provider, certificates, alert recipients.
3. Decide with the network team how the host reaches AWS APIs and package sources.
4. Then: pre-plan check, Terraform plan for review, image build and scan. Each is a separate approval.
