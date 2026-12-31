# Milestone 9 Report — Hardening and testing

Status: **complete and tested locally. Not deployed.** No AWS resource was created or changed. No FortiAnalyzer was touched. No Terraform plan or apply was run against AWS. No container image was built. Branch `claude/milestone-9-hardening`, not pushed.

Evidence labels: VERIFIED (run and observed here), NOT TESTED, NOT PERFORMED, NOT APPLIED, NOT IMPLEMENTED, UNVERIFIED.

**Not production-ready.** Every test ran in a 4-CPU sandbox with synthetic or demo data and emulated AWS services. Load, failure and restore tests in AWS are NOT PERFORMED and need approval and a deployment.

## 1. Implementation summary

| Area | What was done | Detail |
|---|---|---|
| Security tests | Dependency, static-analysis, Terraform and Dockerfile scans; hostile-input tests on every API endpoint; container and Compose policy tests; 10 findings fixed; scan is repeatable (`make security-scan`) and clean | [Security_Hardening.md](Security_Hardening.md) |
| Performance tests | Collector at 1×, 5×, 10×, maximum, small and large events; outage with a 2 GB backlog and recovery under live traffic; detection engine, indexer, API latency, report generation | [Performance_Test_Report.md](Performance_Test_Report.md) |
| Failure recovery | All 13 failures in the plan mapped to tests; 2 new tests; 2 defects fixed (link reset dropped a partial line; database outage returned 500) | [Failure_Recovery.md](Failure_Recovery.md) |
| Backup and restore | Database backup/restore drill with structural and behavioural comparison; new archive-to-stream replay tool; restore-from-snapshot variable in Terraform; gaps listed | [Backup_and_Restore.md](Backup_and_Restore.md) |
| Cost validation | Script that prices the Terraform defaults with the recorded AWS list prices and compares with Milestone 0 | [Cost_Validation.md](Cost_Validation.md) |

Headline results:

| Question | Answer | Limits of the answer |
|---|---|---|
| Does the collector hold 60 GB/day? | Yes: 1× used 2.3% of one core; 10× used 25%; maximum 36× | Sandbox, loopback, synthetic events |
| Was data lost under load or outage? | 0 of 2,868,500 events in the outage test; 0 in each load level | Only these runs. A collector crash lost 500 in-flight events each time |
| Five-day outage recovery? | About 22 hours at 6 shards | **Extrapolated** from a 2 GB backlog, not measured |
| Is the 500 GB spool enough for five days? | Yes for 700-byte events (424 GB needed), **no** below about 500-byte events | Depends on the real event size, which is unknown |
| Known vulnerable dependencies? | 1 left (pillow, no fix published, not reachable in our use) | Image contents not scanned |
| Monthly cost of what the code would build? | $2,502 with no interface endpoints; $2,768 with the 14 assumed in Milestone 0 (Milestone 0 expected: $2,833) | List prices × code defaults. No actual spend exists |

## 2. Files created / modified

Created:
- `hardening/tests/test_container_policy.py` (23 tests), `hardening/security-scan.sh`, `hardening/.checkov.yaml`
- `hardening/perf/outage_recovery.py`, `hardening/perf/pipeline_perf.py`
- `hardening/backup/db_restore_drill.py`, `hardening/cost/validate_cost.py`
- `pipeline/soc_pipeline/replay.py`, `pipeline/tests/test_replay.py` (8 tests)
- `backend/tests/test_security.py` (16 tests)
- `docs/milestone-9/` — this report, five topic documents, `data/` with five result files

Modified:
- Backend: `pyproject.toml` (PyJWT 2.15.1), `soc_backend/errors.py` (400 for unprocessable values, 503 for database outage), `soc_backend/middleware.py` (500 responses carry request ID and security headers)
- Collector: `soc_collector/receiver.py` (connection reset keeps the partial message; `connection_resets_total`), `tests/test_failure.py` (link-loss test), `soc_collector/config.py` (scanner annotation)
- Pipeline: `soc_pipeline/archive.py` (reader also returns the stored line bytes)
- Database: `database/roles.sql` (role `soc_indexer`)
- Compose and images: `docker-compose.yml` (process limits, limits on one-shot jobs, indexer role), six `Dockerfile`s (digest pins)
- Terraform: `modules/rds` (Enhanced Monitoring, restore from snapshot), `environments/prod` (variables, indexer database login, spool description), `bootstrap/main.tf` (abort failed uploads), two test files
- Workers and AI: `workers/tests/test_reports.py` (indexer role test), scanner annotations in `workers/soc_workers/health/worker.py`, `ai/soc_ai/archive.py`
- Docs: runbooks 02, 06 (new section E), 10, runbook README, `docs/milestone-5/Detection_Operations.md`, `README.md`, `Makefile` (6 targets)

## 3. Tests performed and results

| Suite | Result |
|---|---|
| Backend (real PostgreSQL, fake identity provider) | 171 passed (was 155) |
| Workers (real PostgreSQL, real local OpenSearch, emulated AWS) | 159 passed, 1 skipped |
| Collector | 79 passed (was 78) |
| Pipeline | 22 passed (was 14) |
| AI | 72 passed |
| Hardening policy | 23 passed (new) |
| Detection rule self-tests | 16 rules, 40 cases, 0 failures |
| Schema drift (`alembic check`) | none |
| Terraform `fmt`, `test` (mocked provider), bootstrap `validate` | clean; 51 passed, 0 failed |
| Web interface: typecheck, lint, unit, build | clean; 19 passed |
| Browser end-to-end through the shipped proxy configuration over TLS | 15 passed |
| Security scan | no findings after fixes and documented exceptions |
| Database restore drill | passed |
| Performance and outage runs | completed; results in `data/` |

The 1 skipped worker test needs a second OpenSearch node with the security plugin enabled; it is **NOT RUN** in this session (it ran in Milestone 5).

Not performed: any test in AWS; container image scan; run-time behaviour of container limits; real model behaviour under prompt injection; real FortiAnalyzer input; concurrent API users; five-day backlog; RDS snapshot or point-in-time restore; archive replay against real Kinesis and Firehose; penetration test.

## 4. Known limitations

1. All performance numbers are from a sandbox with synthetic events. They bound the software, not the AWS services.
2. One detection worker (8,951 events/s) and one indexer (6,155 events/s) are slower than a 10× burst (9,905 events/s). They lag and catch up; detection is delayed during a sustained burst. Scaling them out is NOT IMPLEMENTED.
3. The spool size depends on the mean event size. Small events need more than 500 GB for five days.
4. A collector crash loses the bytes in flight (plain TCP syslog has no acknowledgement). Whether FortiAnalyzer re-sends is UNVERIFIED.
5. Archive replay re-archives the replayed events (Firehose reads the same stream). Archive queries must count distinct event IDs.
6. `/etc/soc` has no backup. No EBS snapshot schedule. Neither is implemented.
7. Recovery objectives are proposals. None has been demonstrated.
8. Transitive Python dependencies are not locked with hashes.
9. The replay tool and the scan tools are not in a container image; they run from a checkout.

## 5. Security findings

Fixed: 10 (table in [Security_Hardening.md](Security_Hardening.md), section 2). The two most important: PyJWT upgrade (22 advisories) and the separate database role for the indexer.

Open:

| Finding | Severity | Owner action |
|---|---|---|
| CloudTrail, GuardDuty, Security Hub, AWS Config are not in this Terraform | Medium until confirmed | Confirm the organisation baseline covers this account |
| Container images not scanned | Medium | Scan at image build (Milestone 10); ECR scan-on-push is defined |
| pillow CVE-2026-137940, no fix available | Low (not reachable) | Upgrade when published |
| TLS key and OIDC client secret are host files | Low | Decide on Secrets Manager |
| Interface endpoint list is empty | Design gap | Needs discovery output |
| Direct Connect encryption | UNVERIFIED | Discovery item; log transport uses TLS regardless |

## 6. Cost impact

- Nothing created; no spend.
- Added by this milestone when deployed: RDS Enhanced Monitoring (CloudWatch Logs ingestion at $0.67/GB; volume unknown, expected small). No other new billable resource.
- As-built estimate: $2,502/month without interface endpoints, $2,768 with 14; Milestone 0 expected $2,833. Detail and unverified inputs: [Cost_Validation.md](Cost_Validation.md).
- The envelope overhead is higher than Milestone 0 assumed (37% at 700-byte events, not 15%). About +$35/month on Firehose; the larger effect is on spool sizing.

## 7. Decisions needed

| Decision | Why now |
|---|---|
| Sample FortiAnalyzer 7.6.9 logs (or the mean event size) | Decides spool size and confirms parsing |
| Is the security baseline (CloudTrail, GuardDuty, Security Hub, Config) already on this account? | Open security finding |
| Interface endpoint list (discovery output) | Up to about $325/month and Session Manager reachability |
| Accept or change the proposed recovery objectives; EBS snapshot schedule; `/etc/soc` secrets in Secrets Manager | Backup gaps |
| Approve a load, failure and restore test in AWS | Everything marked NOT PERFORMED |
| Earlier open items (TLS certificate, identity provider, model, FortiAnalyzer source addresses and port, alert recipients, budget amount, OpenSearch sizing) | unchanged |

## 8. Next milestone

Milestone 10 — deployment readiness (as defined in the plan): Terraform plan, container images, deployment procedure, rollback, production readiness review. The Terraform plan needs read access to the account and the open decisions above; it will not be run without explicit approval. Image build needs a Docker host, which this environment does not have. The tests marked NOT PERFORMED here carry over into the readiness review.
