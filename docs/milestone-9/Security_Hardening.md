# Security hardening — Milestone 9

Status words: **VERIFIED** = shown by a test or scan that ran here. **NOT APPLIED** = defined in Terraform and checked with a mocked provider, never created in AWS. **UNVERIFIED** = depends on something not available here. **NOT IMPLEMENTED** = not built.

Nothing was deployed. No statement here is evidence about a running AWS environment.

## 1. Scans run (`make security-scan`)

| Scan | Tool | Result |
|---|---|---|
| Python dependencies (backend, workers, collector, pipeline, AI) | pip-audit 2.10.1 | PyJWT 2.10.1 had 22 advisories → upgraded to 2.15.1, tests pass. 1 open: pillow 13.0.0, CVE-2026-137940, section 3 |
| Web interface dependencies | npm audit | 0 vulnerabilities (all, and production only) |
| Python static analysis, 9,569 lines | bandit 1.9.4 | 0 high. 3 medium, each reviewed and marked in the code with the reason, section 3. Low findings reviewed, none exploitable |
| Terraform | checkov 3.4.20 | 575 passed, 0 failed with 16 documented exceptions (section 4). 2 real findings fixed |
| Dockerfiles | checkov | 187 passed, 0 failed (health checks are in Compose: 1 exception) |
| Container and Compose policy | `hardening/tests`, 23 tests | pass |
| Hostile input against every API endpoint | `backend/tests/test_security.py`, 16 tests | pass after 4 fixes (section 2) |
| Container image contents | — | **NOT PERFORMED**: no Docker daemon and no image scanner reachable here. ECR `scan_on_push` is set in Terraform (NOT APPLIED). Do this at the Milestone 10 image build |
| Penetration test of a running system | — | **NOT PERFORMED** |

The scan makes no network call except to the package advisory databases (`skip-download` is set for checkov).

## 2. Findings fixed in this milestone

| # | Finding | Severity | Fix |
|---|---|---|---|
| 1 | PyJWT 2.10.1: 22 published advisories | High | `PyJWT[crypto]==2.15.1` |
| 2 | Base images referenced by tag only (a tag can be re-pointed) | Medium | All six Dockerfiles pin the image digest |
| 3 | The search indexer logged in to the database with the detection worker's role and so held rights it does not need (write incidents and detections) | Medium | New role `soc_indexer`: its position table and dead letters only. Test proves the forbidden statements are refused |
| 4 | No limit on process count per container | Low | `pids_limit: 512` on every service; memory and CPU limits added to the two one-shot jobs |
| 5 | A NUL byte in a query parameter caused HTTP 500 | Low | 400 `invalid_input` |
| 6 | HTTP 500 responses had no request ID and no security headers | Low | The request middleware now builds the 500 response |
| 7 | A database outage caused HTTP 500 | Low | 503 `database_unavailable` with `Retry-After`; no driver text |
| 8 | A connection reset discarded a partly received log line | Low (data loss, not exposure) | Stored and flagged `truncated` |
| 9 | RDS had no operating-system level metrics | Low | Enhanced Monitoring, 60 s (checkov finding) |
| 10 | Terraform state bucket did not abort failed multipart uploads | Low | Lifecycle rule, 7 days (checkov finding) |

## 3. Findings reviewed and accepted

| Finding | Why accepted | Condition to revisit |
|---|---|---|
| pillow 13.0.0, CVE-2026-137940 (through reportlab, report worker only) | 13.0.0 is the newest release; no fixed version exists. The report worker creates PDFs from database values and never opens an image file | A fixed pillow release. The exception is one line in `hardening/security-scan.sh` |
| bandit B608, `ai/soc_ai/archive.py` (SQL built as a string) | Database and table names are checked against `^[a-z0-9_]{1,128}$` at start-up; every value is a bound parameter | Any change to how the query is built |
| bandit B104, collector binds `0.0.0.0` | It is the listener inside the container. Exposure is decided by the published port and the security group (FortiAnalyzer source addresses only) | — |
| bandit B310, health worker `urlopen` | The URL scheme is checked to be http or https on the line above | — |
| Transitive Python dependencies are not locked with hashes | Direct dependencies are pinned. Full lock files with hashes belong with the image build | Milestone 10 |

## 4. Terraform policy exceptions (`hardening/.checkov.yaml`)

| Check | Resource | Reason |
|---|---|---|
| CKV_AWS_338 log retention under 1 year | 3 log groups | Retention is a variable. The owner sets it to their compliance rule |
| CKV_AWS_109, 111, 356 wildcard in key policy | KMS key policies | The account-root statement is the standard delegation to IAM |
| CKV_AWS_318, CKV2_AWS_59 dedicated master nodes | OpenSearch | Count is a variable, default 3. The check cannot resolve it |
| CKV_AWS_317 audit logging | OpenSearch | Configured through a variable-driven block the check cannot resolve |
| CKV_AWS_297 customer key on schedule | Report scheduler | The payload is a constant, non-sensitive tick message |
| CKV2_AWS_62 event notifications | S3 buckets | Not used by this design |
| CKV_AWS_144 cross-region replication | S3 buckets | Single-region design: data stays in ap-south-1. Owner to confirm |
| CKV_AWS_21 versioning | Athena results, access logs | Short-lived query output and delivery logs. The raw archive and reports buckets are versioned |
| CKV2_AWS_5 unattached security group | 3 security groups | Attached in other modules; the check does not follow module boundaries |
| CKV_AWS_18 access logging | Terraform state bucket | Created by bootstrap before any log bucket exists |
| CKV2_AWS_64 key policy | Terraform state key | Default key policy (delegates to IAM in the same account) |
| CKV_DOCKER_2 HEALTHCHECK | 6 Dockerfiles | Health checks are defined per service in Compose (policy test enforces it) |

## 5. Plan requirements (PART 14) and status

### AWS security

| Requirement | Status | Evidence |
|---|---|---|
| IAM least privilege, IAM roles | NOT APPLIED | One role per workload, resource-scoped policies; `*.tftest.hcl` (51 runs) |
| No permanent access keys | VERIFIED (static) / NOT APPLIED | Policy test: no static AWS keys or inline secrets in Compose; instance role + credential broker |
| IMDSv2 | NOT APPLIED | `foundation.tftest.hcl` run `host_is_private_and_imdsv2_only` |
| KMS encryption | NOT APPLIED | 6 customer managed keys; Kinesis, S3, SQS, SNS, EBS, RDS, OpenSearch, ECR, logs |
| Private subnets, security groups | NOT APPLIED | No public IP; ingress only from FortiAnalyzer and UI client ranges |
| Private service endpoints | NOT APPLIED, list empty | `interface_endpoint_services` is an open decision (discovery output needed) |
| CloudTrail, GuardDuty, Security Hub, AWS Config | **NOT IMPLEMENTED** in this Terraform | Account-level services. Whether an organisation baseline already provides them is **UNVERIFIED**. Do not enable twice; confirm with the account owner |
| CloudWatch | NOT APPLIED | 30 alarms, 1 dashboard, 74 custom metrics |
| Secrets Manager | NOT APPLIED, partial | RDS master password is managed by RDS in Secrets Manager. Applications use IAM database tokens, no stored password. TLS key and OIDC client secret are files under `/etc/soc`: see Backup document, gap 1 |
| Systems Manager Session Manager | NOT APPLIED | `AmazonSSMManagedInstanceCore` on the instance role; no SSH key, no port 22. Reachability from the private subnet depends on endpoints: UNVERIFIED |
| S3 Block Public Access | NOT APPLIED | All four settings on every bucket; TLS-only bucket policy |
| RDS private access | NOT APPLIED | `publicly_accessible = false`, IAM authentication, TLS required, deletion protection |
| OpenSearch VPC-only access | NOT APPLIED | VPC domain, fine-grained access control, IAM-mapped roles |

### Container security

| Requirement | Status | Evidence |
|---|---|---|
| Non-root containers | VERIFIED (static) | Policy test: UID ≥ 1000 in every Dockerfile and service |
| Pinned image versions | VERIFIED (static) | Digest pins; application images by tag variable, ECR tags immutable |
| Vulnerability scanning | PARTIAL | Dependencies scanned. Image scan NOT PERFORMED |
| No privileged containers, restricted capabilities | VERIFIED (static) | `cap_drop: ALL`, `no-new-privileges`, read-only root file system |
| No Docker socket exposure | VERIFIED (static) | Policy test |
| Resource limits, health checks | VERIFIED (static) | Memory, CPU, process limits and a health check on every long-running service |
| Secrets not in source code | VERIFIED (static) | Policy test; `.gitignore`; bandit |
| Separate service identities | VERIFIED | One database role per service; role tests run the real workers under their roles |
| Behaviour of the limits at run time | **NOT TESTED** | No Docker daemon here |

### Application security

| Requirement | Status | Evidence |
|---|---|---|
| Input validation | VERIFIED | Hostile values on every GET parameter, path and write body: never a 500, never executed |
| Output encoding, XSS | VERIFIED | Stored markup returned as inert JSON with `nosniff`; React escapes on render; CSP without inline script (proxy policy test); browser tests |
| SQL injection | VERIFIED | Bound parameters only; injection strings and LIKE wildcards treated as text |
| CSRF | VERIFIED | `test_authz.py::test_state_changing_requests_need_the_csrf_token` |
| Secure cookies | VERIFIED | `test_auth.py::test_login_creates_user_session_and_hardened_cookie` |
| Rate limiting | VERIFIED | Application limiter tests; proxy limit in policy test |
| Authentication and authorization | VERIFIED with a fake identity provider | Every endpoint needs a session and a permission, enforced in the API. The real identity provider is an open decision: UNVERIFIED |
| Audit trail | VERIFIED | Append-only by trigger, also after restore |
| Dependency scanning | VERIFIED | Section 1 |
| Secure error responses | VERIFIED | No stack trace, driver text or host name in any error; request ID on every response |

### AI security

| Requirement | Status | Evidence |
|---|---|---|
| Prompt-injection protection, untrusted log content | VERIFIED with a scripted model | `ai/tests/test_agent.py::test_prompt_injection_in_log_data_cannot_do_anything_but_be_read`. Behaviour of a real model: **NOT TESTED** (no model access) |
| Tool authorization | VERIFIED | Fixed list of eight read tools plus submit; scope limited to the incident; `test_tools.py::test_tool_allowlist` |
| Read-only investigation | VERIFIED | Database role `soc_ai_reader` (15 forbidden statements refused) |
| Evidence validation | VERIFIED | Citations checked against what the tools returned; unverified evidence lowers confidence |
| Output validation | VERIFIED | Schema enforced; malformed answer refused |
| Model invocation auditing | VERIFIED locally | Tokens, model, duration and outcome stored per investigation. CloudTrail and Bedrock invocation logging: NOT APPLIED |
| No autonomous remediation | VERIFIED by construction | No tool can change anything outside the investigation record |
| Guardrail | NOT APPLIED | Optional variable; not chosen |

### Network security

| Requirement | Status | Evidence |
|---|---|---|
| No public collector listener, no public EC2 administration | NOT APPLIED | Private subnet, no public IP, no SSH |
| Restrict FortiAnalyzer source IPs | NOT APPLIED | Security group from `faz_source_cidrs` (required, no default) and collector allow-list |
| TLS for log transport | VERIFIED locally | Collector TLS listener tested; plaintext needs an explicit override. FortiAnalyzer 7.6.9 TLS forwarding settings: **UNVERIFIED** (no device, no sample) |
| Direct Connect encryption | **UNVERIFIED** | Direct Connect is not assumed to encrypt. Transport is protected by TLS at the application layer. Whether MACsec or a VPN overlay exists is a discovery item |
