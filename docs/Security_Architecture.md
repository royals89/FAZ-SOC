# Security architecture (as built)

**Status: NOTHING IS DEPLOYED.** The controls below exist as code, configuration and Terraform in
this repository. Application controls were tested locally with synthetic data, a fake identity
provider and emulated AWS services. No AWS control has been applied or observed in an account.

Status words: **VERIFIED** (named test, runs locally), **NOT APPLIED** (Terraform only),
**UNVERIFIED**, **NOT IMPLEMENTED**, **NOT TESTED**.

This document does not repeat two others:

- `docs/milestone-0/07_Security_Threat_Model.md`: the threat list (T01 to T22) and trust
  boundaries (TB1 to TB8) as designed. Section 11 below lists where the build differs from it.
- `docs/milestone-9/Security_Hardening.md`: scan results, findings fixed and accepted, Terraform
  policy exceptions, and the requirement-by-requirement status table.

## 1. Trust boundaries as built

| Boundary | Enforced by | Status |
|---|---|---|
| FortiAnalyzer to collector (TB1) | Security group rule per FortiAnalyzer CIDR, no wider than /24 (`modules/network/main.tf`, `variables.tf`). The receiver re-checks the peer address (`receiver.py`, `identify`). TLS 1.2 minimum; plain TCP needs `SOC_ALLOW_PLAINTEXT=true`. Optional client certificate | Receiver checks VERIFIED: `collector/tests/test_integration.py::test_unregistered_source_is_rejected_and_nothing_is_stored`, `::test_plaintext_must_be_enabled_explicitly`, `::test_tls_listener`, `::test_mutual_tls_requires_client_certificate`. Security group NOT APPLIED. FortiAnalyzer TLS settings UNVERIFIED |
| Receiver to AWS (TB2) | The receiver holds no credentials and sits on the `ingest` network only. The publisher is a separate process and UID with one IAM role | Compose layout VERIFIED (static); IAM NOT APPLIED |
| Browser to application (TB4) | One published HTTPS port on a private address; security group admits `ui_client_cidrs` (never 0.0.0.0/0). No load balancer | Proxy policy VERIFIED (static): `hardening/tests/test_container_policy.py::test_reverse_proxy_policy`. Security group NOT APPLIED |
| Containers to each other | Separate Compose networks; `app` is internal; the backend has no published port; Docker daemon `icc: false` (`deployment/docker/daemon.json`) | Static only. Run-time isolation NOT TESTED (no Docker daemon was available) |
| Containers to instance credentials | IMDSv2 required, hop limit 1 (`modules/ec2/main.tf`) | NOT APPLIED |
| Application to data stores (TB5) | One database role and one IAM role per workload; TLS `verify-full` to PostgreSQL; SigV4 over HTTPS to OpenSearch | Database roles VERIFIED on local PostgreSQL; IAM NOT APPLIED |
| Application to AI (TB6, TB7) | The queue worker can only invoke the runtime. The agent runs outside the host under its own role, in a VPC security group with no inbound rule | NOT APPLIED; logic VERIFIED with a scripted model |
| Operators to infrastructure (TB8) | SSM Session Manager policy on the instance role; no SSH key, no port 22 rule | NOT APPLIED; reachability of SSM from the private subnet UNVERIFIED |

## 2. Identity

### 2.1 Users: OpenID Connect

Code: `backend/soc_backend/security/oidc.py`, `security/sessions.py`, `api/auth.py`.

- Authorization Code flow with PKCE (S256), `state` and `nonce`. Login state is single use and
  expires after 10 minutes.
- Endpoints come from the provider's discovery document. Issuer, token, authorization and key
  URLs must be HTTPS.
- ID token checks: signature against the provider's keys, algorithm from an allow-list (RS256,
  ES256; `none` and HMAC algorithms are refused at configuration time), issuer, audience, expiry,
  nonce, and `azp` when there are several audiences.
- The session is server-side. The cookie holds a random token; the database holds only its
  SHA-256. Cookie: `__Host-` prefix, `Secure`, `HttpOnly`, `SameSite=Lax`. Idle timeout 30 minutes,
  absolute timeout 8 hours.
- A disabled account cannot log in, and an existing session of a disabled account is refused on
  the next request (`deps.py`, `current_principal`).
- An open event stream re-checks every 30 seconds that the session is not revoked, the user is
  active and the user still has `incident.read`. If not, it ends with `session_expired`
  (`api/system.py`). It does not re-check idle expiry. VERIFIED:
  `backend/tests/test_stream.py::test_stream_ends_when_the_session_or_permission_is_withdrawn`.
- VERIFIED with a fake provider (`backend/tests/fake_idp.py`):
  `backend/tests/test_auth.py::test_login_creates_user_session_and_hardened_cookie`.
- **UNVERIFIED:** the real identity provider. None has been chosen. Group claim name and the
  group-to-role map are configuration (`SOC_OIDC_GROUPS_CLAIM`, `SOC_OIDC_GROUP_ROLE_MAP`).

### 2.2 Workloads: IAM roles (all NOT APPLIED)

Code: `infrastructure/terraform/modules/iam/main.tf`, policy documents in
`environments/prod/main.tf`, `deployment/host/soc-credential-broker.sh`.

- The instance role can use SSM, pull images, write host logs and assume the per-workload roles.
  It has no data permission of its own.
- Each workload role trusts the instance role only. A host-side script, run by a systemd timer
  every 15 minutes, assumes each role and writes one-hour credentials to
  `/run/soc/creds/<service>/credentials.json` (mode 0440, group = that service's GID). The
  directory is mounted read-only into exactly one container.
- Containers re-read the file before the credentials expire (`backend/soc_backend/awsauth.py`,
  `collector/soc_collector/awsauth.py`).
- The broker script states it is **NOT TESTED** against AWS. The host bootstrap template
  (`deployment/cloud-init/host-bootstrap.sh.tftpl`) does not install the broker or the AWS CLI it
  needs. `deployment/host/install-host.sh`, run by hand on the host, installs the broker script,
  its systemd units and `/etc/soc/broker.conf` with one entry for each of the nine function roles
  (NOT TESTED on a real host). Installing the AWS CLI stays a manual step.

| Role | Allowed |
|---|---|
| collector-publisher | `PutRecords` on the one stream; metrics to `SOC/Collector` |
| detection-worker | read the stream; database login as `soc_worker`; publish to the two alert topics |
| opensearch-indexer | read the stream; `_bulk` and one template read on the domain; database login as `soc_indexer` |
| backend | database login as `soc_api`; `_search` on `soc-events-*`; read report objects; read CloudWatch metrics |
| ai-worker | the investigation queue; `InvokeAgentRuntime` on the SOC runtime; database login as `soc_ai` |
| ai-agent (AgentCore execution role) | database login as `soc_ai_reader`; `_search`; Athena on one workgroup; read the raw archive; write Athena results; invoke only the listed model ARNs (the list is empty by default) |
| report-worker | write and read `reports/*`; scheduler queue; `_search`; database login as `soc_report` |
| health-worker | metrics to `SOC/Platform`; database login as `soc_health` |
| opensearch-admin, db-migrator | used by one-shot jobs only |

### 2.3 Database roles

Code: `database/roles.sql`. Logins use 15-minute RDS IAM tokens generated for every new connection
(`backend/soc_backend/db.py`). No password is stored for any application role.

| Role | Used by | Can write |
|---|---|---|
| soc_migrator | `db-migrate` job | schema (owner) |
| soc_api | backend | application tables; not roles or permissions; audit trail insert only |
| soc_worker | detection-worker | reads and writes detections, incidents, event links, rules, notifications, checkpoints and dead letters; reads firewalls; audit insert, AI request insert; no access to sessions, users, notes, configuration or audit content (`workers/tests/test_detection_pipeline.py::test_worker_role_can_do_its_job_and_nothing_else`) |
| soc_indexer | opensearch-indexer | its checkpoints and dead letters only |
| soc_ai | ai-worker | AI investigation records and audit insert |
| soc_ai_reader | agent runtime | nothing. SELECT on nine evidence tables |
| soc_report | report-worker | reports, daily counts, heartbeat, audit insert |
| soc_health | health-worker | its heartbeat; reads named status and time columns only |

VERIFIED on local PostgreSQL 16:
`ai/tests/test_db_roles.py::test_agent_role_reads_its_tables_and_nothing_else`,
`workers/tests/test_detection_pipeline.py::test_worker_role_can_do_its_job_and_nothing_else`,
`workers/tests/test_reports.py::test_report_and_health_workers_run_with_their_own_database_roles`,
`backend/tests/test_schema.py::test_runtime_role_cannot_tamper_with_audit_or_roles`.
`roles.sql` states it is NOT TESTED on Amazon RDS; the `GRANT rds_iam` step is a manual command.

## 3. Authorization

Code: `backend/soc_backend/rbac.py`, `deps.py`, routers in `backend/soc_backend/api/`.

- Four roles: `soc_analyst`, `soc_lead`, `soc_admin`, `auditor`. 22 permissions. The matrix is in
  `rbac.py` and seeded by the first migration; a test checks they agree
  (`test_schema.py::test_role_and_permission_seed_matches_code`).
- Every route declares its permission with the `require(...)` dependency. The only routes without
  a session are `/api/v1/health` and the login endpoints. VERIFIED:
  `backend/tests/test_authz.py::test_every_endpoint_except_health_and_login_requires_a_session`,
  `::test_role_matrix`, `::test_auditor_is_read_only_on_every_endpoint`.
- Roles and permissions are read from the database on every request, so a removed role takes
  effect at once.
- Object-level rules: an analyst updates only incidents assigned to them; only leads assign; a
  decision cannot be approved by its proposer (`SOC_REQUIRE_FOUR_EYES`, default true). VERIFIED:
  `test_authz.py::test_analyst_can_only_update_incidents_assigned_to_them`,
  `::test_a_lead_cannot_approve_their_own_proposal`.
- CSRF: every state-changing request needs the `X-CSRF-Token` header, and `Origin` (or `Referer`)
  must match the configured public URL. VERIFIED:
  `test_authz.py::test_state_changing_requests_need_the_csrf_token`.
- The frontend hides controls the user lacks permission for. That is a convenience only; the API
  decides.
- Administrators manage users, rules and inventory but hold no incident-update, AI-request or
  AI-review permission. Auditors read everything, including the audit trail, and change nothing.

## 4. Encryption

### 4.1 In transit

| Path | Protection | Status |
|---|---|---|
| FortiAnalyzer to collector | TLS 1.2+ when `SOC_TLS_CERT` and `SOC_TLS_KEY` are set; the process refuses to start without them unless plain TCP is enabled explicitly | VERIFIED locally; FortiAnalyzer side UNVERIFIED |
| Browser to reverse proxy | TLS 1.2 and 1.3 only, HSTS, no plain-HTTP listener (`reverse-proxy/nginx.conf`) | VERIFIED (static) |
| Reverse proxy to backend and frontend | Plain HTTP on the internal Docker network of the same host | by design |
| Services to PostgreSQL | `sslmode=verify-full` with the RDS certificate bundle; `rds.force_ssl` in the parameter group | client setting in Compose; server NOT APPLIED |
| Services to OpenSearch | HTTPS required by the client (`backend/soc_backend/opensearch.py`); node-to-node encryption and a TLS policy on the domain | client VERIFIED: `workers/tests/test_indexer.py::test_client_requires_https_and_signs_requests_for_the_es_service`; domain NOT APPLIED |
| Services to AWS APIs | HTTPS (boto3). S3 bucket policies deny non-TLS requests | NOT APPLIED |
| Direct Connect | Not assumed to be encrypted. Protection is the TLS session above | UNVERIFIED |

### 4.2 At rest (all NOT APPLIED)

Eight customer managed KMS keys (`module "kms"` in `main.tf`): `data` (Kinesis, S3, SQS, SNS
alerts), `ebs`, `rds`, `opensearch`, `secrets`, `ecr`, `ops` (operations topic), `logs`. The S3
access-log bucket uses SSE-S3. IAM statements that use the data key are restricted with
`kms:ViaService`.

## 5. Secrets

- No AWS access key and no database password exists in any container, file in the repository or
  Compose variable. VERIFIED (static):
  `test_container_policy.py::test_no_secret_values_or_static_aws_keys_in_compose`.
- The RDS master password is managed by RDS in Secrets Manager (`manage_master_user_password`).
  NOT APPLIED. No application uses it.
- Two secrets are files on the host: the TLS certificate and key in `/etc/soc/tls`, and the OIDC
  client secret (only if the client is confidential) in `/etc/soc/secrets/backend`. The backend
  reads secrets from files, never from environment values (`backend/soc_backend/config.py`).
- The source of the TLS certificate is an open decision. No rotation mechanism for these two files
  exists: NOT IMPLEMENTED.
- The `secrets` KMS key is created but no Secrets Manager secret is defined by this Terraform
  other than the RDS-managed one.

## 6. Container hardening

Source: `docker-compose.yml` (anchor `x-hardened`), the Dockerfiles, `deployment/docker/daemon.json`.
Checked by `hardening/tests/test_container_policy.py`. These are static checks of the files; no
image was built or run.

| Control | Setting | Test |
|---|---|---|
| Non-root | numeric UID 2001 to 2010 per service | `test_service_is_hardened` |
| Read-only root file system | `read_only: true`; `/tmp` is a 64 MB `noexec,nosuid` tmpfs | `test_service_is_hardened` |
| No capabilities, no privilege gain | `cap_drop: ALL`, `no-new-privileges` (also daemon-wide) | `test_service_is_hardened` |
| Resource limits | memory, CPU and `pids_limit: 512` on every service | `test_service_is_hardened` |
| No Docker socket, no host-root mounts | checked for every volume | `test_service_is_hardened` |
| Own identity per service | distinct UID and database role; one-shot jobs share with the service they prepare | `test_each_long_running_service_has_its_own_identity` |
| Published ports | collector and reverse proxy only; the interface on one named private address | `test_only_the_collector_and_the_proxy_publish_ports_...` |
| Images | built and scanned before deployment, referenced by registry and tag variables, no `build:` on the host | `test_images_are_referenced_by_an_explicit_tag_variable` |
| Dockerfiles | base image pinned by digest, non-root final user, no remote `ADD`, no pipe-to-shell, no baked secret | `test_dockerfile_policy` |
| Dependencies | Python packages are installed only from the hash-locked `requirements.lock` of each image (collector, backend, workers, ai): `pip install --require-hashes --no-deps -r requirements.lock`. The root `.dockerignore` is an allow-list | Dockerfiles; images NOT BUILT |
| Logs | `json-file`, 5 files of 50 MB | `test_service_is_hardened` |

NOT TESTED: behaviour of the limits at run time. NOT PERFORMED: container image scan (ECR
`scan_on_push` is NOT APPLIED; the build, scan and push script `deployment/images/build-images.sh`
was NOT RUN).

## 7. Application controls

| Control | Where | Status |
|---|---|---|
| Rate limiting | nginx: 20 requests/s per address with a burst of 60, 6 live streams per address. API: 300/min per session, a ceiling of 3,000/min per client address whatever cookie is sent, 20/min per address on login | VERIFIED: proxy statically by `test_reverse_proxy_policy`; application limiter by `backend/tests/test_api.py::test_rate_limiting` and `backend/tests/test_security.py::test_rotating_the_session_cookie_does_not_reset_the_rate_limit` |
| Security headers | CSP without inline or remote script, `nosniff`, frame denial, HSTS, on pages and on API responses including errors | VERIFIED: `test_reverse_proxy_policy`, `backend/tests/test_security.py` |
| Client address | The proxy sets (not appends) `X-Forwarded-For`; the API trusts exactly one hop | code: `reverse-proxy/api_proxy.inc`, `middleware.py` |
| API documentation | `/api/docs` and `/api/openapi.json` return 404 at the proxy. They are off by default in the backend (`docs_enabled` in `config.py`) and in Compose; `SOC_API_DOCS_ENABLED=true` turns them on, without a login | code |
| Error responses | Fixed JSON shape with a request ID; no stack trace or driver text | VERIFIED: `backend/tests/test_security.py` |
| Query construction | SQLAlchemy bound parameters; OpenSearch queries built as `term`, `range` and `match` clauses from validated fields; Athena values as execution parameters | VERIFIED: `backend/tests/test_security.py`, `ai/tests/test_archive.py` |

## 8. Audit trail

Code: `backend/soc_backend/audit.py`, `database/migrations/versions/0001_initial_schema.py`.

- Table `audit_events`: actor, action, outcome, resource, client address, user agent, correlation
  ID, details.
- Append-only at two levels: a trigger rejects UPDATE, DELETE and TRUNCATE for every role, and the
  application roles have INSERT only. VERIFIED:
  `backend/tests/test_schema.py::test_audit_trail_is_append_only_in_the_database`.
- A successful change and its audit row are written in the same transaction. Denied requests and
  failed logins are written in their own transaction. VERIFIED:
  `test_authz.py::test_denied_requests_are_audited_with_who_and_what`.
- Workers write audit rows too: rule versions and incident creation (detection), investigation
  outcomes (AI), report outcomes.
- If an audit write for a denial fails, the denial still stands and an error is logged
  (`audit.py`, `record_now`).
- Limits: the schema owner (`soc_migrator`) or a database superuser can disable the trigger. The
  trail is not copied to a second store: NOT IMPLEMENTED. No retention rule exists.

## 9. AI security controls

Code: `ai/soc_ai/`. Details of the agent are in [AI_Agent_Design.md](AI_Agent_Design.md).

| Control | Implementation | Status |
|---|---|---|
| Tool allow-list | Nine fixed functions (eight read tools and the submit call) in `tools.py`. `SOC_AI_ALLOWED_TOOLS` can only narrow the list. A call to any other name is refused and recorded | VERIFIED: `ai/tests/test_tools.py::test_exactly_the_eight_evidence_tools_and_the_submit_call_exist`, `::test_tool_allowlist`, `::test_unknown_tools_and_non_object_arguments_are_refused` |
| No remediation tools | No tool writes to any system. The agent image exposes no shell tool to the model. The prompt states the limit (`prompts.py`) | VERIFIED: `test_tools.py::test_the_tools_cannot_write` |
| Read-only database role | `soc_ai_reader`, plus `SET TRANSACTION READ ONLY` and a 10 s statement timeout on every read (`data.py`) | VERIFIED: `ai/tests/test_db_roles.py::test_agent_role_reads_its_tables_and_nothing_else` |
| Scope | A tool reads only the incident under investigation, plus incidents that `get_related_incidents` returned | VERIFIED: `test_tools.py::test_scope_only_the_own_incident_and_returned_related_incidents` |
| Input validation | Pydantic models with patterns, bounds and `extra="forbid"` for every tool; time ranges capped (7 days search, 24 hours archive) | VERIFIED: `test_tools.py::test_invalid_arguments_are_refused_before_anything_runs` |
| No model-written queries | The model supplies values only. The Athena statement is fixed (`archive.py`); OpenSearch text is a `match` query | VERIFIED: `ai/tests/test_archive.py` |
| Untrusted log content | Strings stripped of control characters and cut to 512 characters; every result carries a notice that it is data; instruction-like text is flagged (`sanitize.py`). The module states the flag is a heuristic, not the control | VERIFIED: `test_tools.py::test_log_content_is_bounded_flagged_and_stripped_of_control_characters` |
| Output schema | `Submission` in `schemas.py`: closed set of fields, bounded strings and lists, no value meaning "confirmed" | VERIFIED: `ai/tests/test_agent.py::test_a_malformed_assessment_is_refused_and_can_be_corrected` |
| Evidence validation | Cited event IDs, firewalls and sites that no tool returned are removed and reported; with no verified citation the confidence is forced to `low` (`agent.py`, `check_evidence`) | VERIFIED: `test_agent.py::test_invented_event_ids_devices_and_sites_are_removed_and_reported`, `::test_an_assessment_without_any_verified_evidence_cannot_keep_high_confidence` |
| Detection severity is separate | The AI's `suggested_severity` is stored next to the detection severity and never replaces it | VERIFIED: `backend/tests/test_ai_api.py::test_result_shows_ai_severity_next_to_and_not_instead_of_detection_severity` |
| Budgets | Tool calls, turns, tokens and time are capped; daily caps on requests | see AI_Agent_Design.md |
| Audit | Every tool call is logged and stored with arguments, status and duration | VERIFIED: `test_tools.py::test_every_call_is_audited_with_arguments_status_and_duration` |
| Prompt injection end to end | A scripted model that follows planted instructions can only read and submit | VERIFIED with a scripted model: `test_agent.py::test_prompt_injection_in_log_data_cannot_do_anything_but_be_read` |
| Model access | IAM allows only listed model ARNs without wildcards; the list is empty and no model is chosen | NOT APPLIED |
| Guardrail | Optional variables; none configured | NOT APPLIED |

**NOT TESTED:** behaviour of any real model. No model was called at any point. No evaluation set
exists (`docs/milestone-6/Model_Selection.md`, section 3).

## 10. Logging and monitoring

- Every Python service writes JSON lines to stdout. The API adds a correlation ID per request and
  an access log with method, path, status, duration and client address
  (`backend/soc_backend/logging_setup.py`, `middleware.py`).
- Docker keeps the logs on the host with rotation. Shipping container logs to CloudWatch Logs is
  **NOT IMPLEMENTED**: the bootstrap template installs no log agent, although the instance role
  allows writing to `/soc/<environment>/*` log groups.
- Each service exposes `/healthz` and `/metrics` inside its container. Workers publish counters to
  CloudWatch namespaces `SOC/Collector`, `SOC/Detection`, `SOC/Indexer`, `SOC/AI`, `SOC/Reports`.
- The health worker publishes security-relevant gauges to `SOC/Platform`: authentication failures
  and denied requests, failed AI investigations, abandoned alerts, age of the oldest unprocessed
  stream record, and its own heartbeat (`workers/soc_workers/health/worker.py`).
- CloudWatch alarms and a dashboard are defined in `modules/monitoring` and send to a separate
  operations topic. NOT APPLIED.
- OpenSearch audit and application logs, RDS connection logging and S3 access logging are set in
  Terraform. NOT APPLIED.
- CloudTrail, GuardDuty, Security Hub and AWS Config are **NOT IMPLEMENTED** in this Terraform.
  Whether an organization baseline provides them is UNVERIFIED.
- Bedrock model invocation logging: NOT IMPLEMENTED in this Terraform.

## 11. Differences from the threat model

| Threat model (`07_Security_Threat_Model.md`) | As built |
|---|---|
| TB4 and T16: internal ALB in front of the application | No load balancer; nginx on the host's private address |
| TB7 and T10: tools go through a read-only tool API that also applies the requesting analyst's permissions | Tools read the stores directly under `soc_ai_reader` and the agent's IAM role. Scope is the incident. The analyst's permissions are checked when the investigation is requested and when its result is read, not inside the tools |
| T11: each cited event must exist in OpenSearch or S3, otherwise the investigation is marked `validation_failed` | A citation is valid when a tool returned that event during the same investigation. Invalid citations are removed and listed; the status stays `completed` and confidence may be lowered. There is no `validation_failed` status |
| T17: Trivy in CI | No CI pipeline exists in the repository. `deployment/images/build-images.sh --scan` scans each image with Trivy and stops on HIGH or CRITICAL findings that have a fix; it is run by hand and was NOT RUN. `hardening/security-scan.sh` runs pip-audit, npm audit, bandit and checkov locally |
| T19: CloudTrail, GuardDuty, alarms on logging changes | NOT IMPLEMENTED here (section 10) |
| T22: notification on every rule enable or disable | An audit entry is written. No notification is sent |
| T18: secrets in Secrets Manager | Only the RDS master password. The TLS key and OIDC client secret are host files |

## 12. Residual risks

1. **Nothing has run in AWS.** Every IAM policy, security group, KMS policy and bucket policy is
   unproven against the real services. Mocked-provider tests check the plan only.
2. **Host compromise is total.** Root on the shared host can assume every workload role (the
   instance role is trusted by all of them), read every credential file, the TLS key and the
   spool. One host carries collection, detection and the interface.
3. **Shared TLS directory.** The collector and the reverse proxy both mount the host directory
   `/etc/soc/tls` (`docker-compose.yml`, collector and reverse-proxy volumes). Separation of the
   two private keys depends on file ownership inside that directory, not on the mounts.
4. **No real model was tested.** Prompt-injection resistance rests on structure (read-only tools,
   scope, validation), which was tested with a scripted model. A real model may still write a
   misleading summary; an analyst must review it. A flagged or injected text is not removed from
   what the model reads.
5. **"Validated" is narrow.** A validated citation means a tool returned that event. It does not
   mean the event supports the claim (`agent.py`, `check_evidence` note).
6. **Log data goes to a model.** Tool results contain user names, addresses and host names. Where
   they are processed depends on the model or inference profile, which is not chosen. Data
   residency is an open decision.
7. **Identity provider not chosen.** Login was tested against a fake provider. Group mapping,
   logout and MFA depend on the real one. The host security group allows HTTPS only inside the
   VPC, so reaching an external provider needs a network decision.
8. **AWS detective controls absent.** No CloudTrail, GuardDuty, Config or invocation logging in
   this code. Container logs stay on the host that an attacker would compromise.
9. **Audit trail has one copy.** It is protected from the application roles, not from the schema
   owner or a database administrator.
10. **Plaintext hop on the host.** Traffic between nginx and the API is HTTP on a Docker network.
11. **Log transport without TLS is possible** by configuration (`SOC_ALLOW_PLAINTEXT=true`), and
    FortiAnalyzer's TLS forwarding has not been tested. Source-address checks do not stop a host
    that can spoof or share a registered address.
12. **Secrets on disk without rotation:** TLS key and OIDC client secret.
13. **No VPC endpoints by default.** Until they are decided, the services have no path to AWS
    APIs; the choice also decides whether traffic stays on private addresses.
14. **Open dependency finding:** one accepted advisory in an indirect dependency of the report
    worker, and no image scan (`docs/milestone-9/Security_Hardening.md`, sections 1 and 3).
15. **Rate limiter is per process.** Adding a second backend container weakens it silently.
16. **No penetration test** of a running system has been performed.
