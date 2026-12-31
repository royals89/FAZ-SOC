# 07 — Security Threat Model (Milestone 0)

Method: STRIDE per trust boundary. Status of every control here is **DESIGNED** (nothing is built or deployed yet). Controls become PASS only after Milestone 9 testing.

## 1. Trust boundaries

| # | Boundary | From → To | Data crossing |
|---|---|---|---|
| TB1 | On-prem → AWS | FortiAnalyzer → collector listener over Direct Connect | Firewall logs (contain internal IPs, usernames, URLs) |
| TB2 | Collector host → AWS APIs | Collector/publisher → Kinesis (VPC endpoint) | Log envelopes |
| TB3 | Stream → stores | Kinesis → Firehose → S3; Kinesis → indexer → OpenSearch | Raw + normalized events |
| TB4 | Users → application | Analyst browser → ALB/reverse proxy → FastAPI | Sessions, incident data |
| TB5 | Application → data stores | FastAPI/workers → RDS, OpenSearch, Athena, S3 | Queries, metadata |
| TB6 | Application → AI | AI worker → SQS → AgentCore Runtime → Bedrock model | Incident context, event excerpts |
| TB7 | AI → tools | Agent → read-only tool API → OpenSearch/Athena/RDS | Tool calls and results |
| TB8 | Operators → infrastructure | Engineers → SSM Session Manager, Terraform, ECR | Admin actions, images, state |

## 2. Assets

1. Raw firewall logs (confidentiality, integrity, 90-day availability).
2. Incident records, analyst decisions, audit trail (integrity, non-repudiation).
3. Detection rules (integrity — tampering blinds the SOC).
4. Credentials: instance role, RDS secret, OIDC client secret, OpenSearch master role.
5. AI investigation output (integrity — must be evidence-backed).
6. Terraform state (contains resource identifiers and possibly sensitive attributes).

## 3. Threats and controls

| ID | STRIDE | Threat | Boundary | Planned control | Residual risk / note |
|---|---|---|---|---|---|
| T01 | Spoofing | Host on the corporate network sends forged syslog to the collector to inject fake events or hide activity | TB1 | Security group allows listener port only from each FAZ source IP; collector re-validates peer IP against the registered FAZ list; TLS with client-certificate verification **if FAZ 7.6.9 supports presenting one** (see doc 03) | Source-IP filtering alone is spoofable on a routed network; mutual TLS support is the deciding control |
| T02 | Information disclosure | Logs travel in clear text over Direct Connect (DX does not encrypt by default) | TB1 | TLS syslog (FAZ `fwd-secure`) terminated in the collector; alternative: MACsec on DX or IPsec over DX if TLS is not usable | Requires a certificate the FAZ trusts; decision needed in prerequisites |
| T03 | Tampering | Log modified between FAZ and archive | TB1–TB3 | TLS in transit; collector computes SHA-256 of the exact received bytes and stores it in the envelope; S3 SSE-KMS; bucket policy denies non-TLS and non-Firehose writers; versioning decision in doc 08 | Hash proves integrity from collector onward, not before the FAZ |
| T04 | Repudiation | Analyst denies changing an incident or disabling a rule | TB4 | Append-only `audit_events` (no UPDATE/DELETE grant for the app role), previous/new state, OIDC subject, source IP, correlation ID | DB superuser can still alter; mitigated by RDS log export + CloudTrail |
| T05 | DoS | Log burst (10x) or Kinesis throttling fills collector memory | TB1–TB2 | Disk spool, bounded memory queues, TCP backpressure to FAZ, spool alarms at 60/75/85%, rate-limited publisher | FAZ-side buffer behaviour when back-pressured must be verified (doc 03) |
| T06 | DoS | Spool disk full → log loss | TB2 | Dedicated 500 GB volume; at 85% emergency alarm; at a hard limit the listener stops accepting (backpressure) rather than deleting spooled data | Loss then shifts to the FAZ forwarding buffer — measurable, not silent |
| T07 | Elevation | Compromised dashboard container pivots to the collector or AWS | TB4/TB8 | Separate containers, users and Docker networks; no Docker socket mounts; `cap_drop: ALL`; read-only root FS; IMDSv2 with hop limit 1 so containers cannot reach instance credentials directly — credentials are brokered per service | Shared EC2 = shared kernel and one instance role in the POC. **Known limitation of the single-host POC**; separated hosts/roles are the production target |
| T08 | Elevation | Over-broad instance role (one role for collector + app on the shared host) | TB2/TB5 | Per-function IAM roles assumed via `sts:AssumeRole` from the instance role with distinct session policies; collector path limited to `kinesis:PutRecords` on one stream ARN; no S3 write for collector | Instance role can assume all of them — residual until hosts are split |
| T09 | Tampering | Prompt injection inside log fields (URL, username, hostname, `msg`) steers the agent | TB6/TB7 | Log content passed only as delimited, labelled untrusted data; tools are read-only and parameter-validated; no shell/SQL/AWS tools exist in the agent; output must validate against a JSON schema; every cited event ID is re-checked against the store before the result is saved | Injection can still bias the *summary text*; mitigated by mandatory analyst review and evidence validation |
| T10 | Information disclosure | Agent used to read data outside the incident's scope | TB7 | Tool layer enforces the requesting incident's scope, time bounds, page limits and the initiating analyst's RBAC; all tool calls written to `ai_tool_calls` | — |
| T11 | Spoofing/Tampering | Fabricated evidence in AI output ("hallucinated" event IDs) | TB6 | Post-validation: each `supporting_event_id` must exist in OpenSearch/S3; investigation is marked `validation_failed` otherwise | — |
| T12 | Information disclosure | Log data leaves ap-south-1 through cross-region model inference | TB6 | Model/inference-profile choice documented with destination regions (doc 05); configurable; default to in-region where a suitable model exists | Business/compliance decision required |
| T13 | Spoofing | Session theft / CSRF against the SOC UI | TB4 | OIDC authorization-code + PKCE; server-side sessions; `Secure`, `HttpOnly`, `SameSite=Lax` cookies; CSRF token on state-changing requests; idle and absolute timeouts | IdP not yet identified (prerequisite) |
| T14 | Elevation | Broken access control (frontend-only checks, IDOR on incidents/reports) | TB4 | Permission checks as FastAPI dependencies on every route; object-level checks; tests per role | — |
| T15 | Tampering | SQL / OpenSearch query injection through search filters | TB5 | SQLAlchemy bound parameters only; OpenSearch queries built from a whitelisted field/operator model, never string-concatenated DSL; Athena queries parameterized with enforced partition predicates | — |
| T16 | Information disclosure | Public exposure of S3, OpenSearch, RDS or the listener | TB3/TB5 | Private subnets only; S3 Block Public Access; VPC-only OpenSearch; RDS not publicly accessible; ALB internal; AWS Config rules to detect drift | — |
| T17 | Tampering | Malicious or vulnerable container image / dependency | TB8 | Pinned image digests, ECR scan-on-push, `pip-audit`/`npm audit` and Trivy in CI, non-root images | — |
| T18 | Information disclosure | Secrets in repo, `.env` or Terraform state | TB8 | Secrets Manager; no AWS keys anywhere (instance role); state in encrypted, versioned S3 backend with locking; `.gitignore` for state/tfvars | — |
| T19 | Repudiation/Tampering | Attacker with AWS access deletes the archive or disables logging | TB3/TB8 | CloudTrail (multi-region, log-file validation), S3 access logging, bucket policy deny on delete except lifecycle, GuardDuty, alarms on StopLogging / policy changes | Object Lock is an option — decision in doc 08 |
| T20 | DoS | Alert storm floods SNS / analysts | — | Dedup key per (rule, correlation key), suppression windows, escalation tiers | — |
| T21 | DoS / cost | Unbounded Athena scans or runaway AI invocations | TB5/TB6 | Workgroup bytes-scanned cutoff; mandatory partition filters; SQS-gated AI concurrency, per-day investigation cap, token limits | — |
| T22 | Tampering | Detection rule silently disabled | TB4 | Admin-only permission, versioned rules (`detection_rule_versions`), audit event + notification on every enable/disable | — |

## 4. Security assumptions (all UNVERIFIED until confirmed)

- The FAZ management/forwarding source IPs are static and known.
- The corporate network between FAZ and Direct Connect is trusted to the same level as the FAZ management network.
- An enterprise OIDC identity provider exists and can issue group/role claims.
- An organisational CloudTrail / GuardDuty / Security Hub / Config baseline may already exist; the discovery script checks this so the project does not duplicate or conflict with it.

## 5. Explicit non-goals

- No automated response (no firewall policy changes, IP blocks, account disablement). The agent has no write tools.
- No log sources other than FortiAnalyzer.
