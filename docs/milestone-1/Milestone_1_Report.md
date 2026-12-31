# Milestone 1 — Foundation: report

Status: **code written and validated offline. Nothing planned against or applied to AWS.** No Terraform plan against the real account exists yet because the discovery output (VPC, subnets, account ID) and AWS access are still missing.

## 1. Implementation summary

- Repository structure for infrastructure and deployment.
- Six Terraform modules: `network` (integration only), `kms`, `iam`, `ec2`, `ebs`, `ecr`.
- `environments/prod` root that wires them together, with input validation, standard tags and an account-ID guard.
- `bootstrap` configuration for the encrypted, versioned S3 state bucket with S3-native locking.
- Host bootstrap (cloud-init) for Ubuntu 24.04: service users, data-volume mounting, Docker Engine, hardened daemon settings.
- Docker Compose baseline: hardening anchors, resource tiers, networks, volumes (no services yet).
- Offline Terraform tests with a mocked AWS provider.

Scope note: the remaining modules from the brief (Kinesis, Firehose, S3, OpenSearch, RDS, SQS, SNS, EventBridge, ALB, VPC endpoints, CloudWatch, CloudTrail, GuardDuty, Security Hub, Config, AgentCore) are **NOT IMPLEMENTED** — they belong to Milestones 3, 6 and 8 per the milestone plan.

## 2. Files created

| Path | Purpose |
|---|---|
| `infrastructure/terraform/modules/network/` | Reads an existing VPC; optional new private subnets on existing route tables; host and endpoint security groups |
| `infrastructure/terraform/modules/kms/` | Customer managed keys with rotation and aliases |
| `infrastructure/terraform/modules/iam/` | Instance role/profile and per-function roles assumed from it |
| `infrastructure/terraform/modules/ec2/` | Private, IMDSv2-only instance; attaches data volumes |
| `infrastructure/terraform/modules/ebs/` | Encrypted gp3 data volumes independent of the instance lifecycle |
| `infrastructure/terraform/modules/ecr/` | Immutable, scan-on-push, KMS-encrypted repositories with lifecycle policy |
| `infrastructure/terraform/environments/prod/` | Root module, variables, outputs, `terraform.tfvars.example`, `backend.hcl.example`, tests |
| `infrastructure/terraform/bootstrap/` | Remote-state bucket and key |
| `deployment/cloud-init/host-bootstrap.sh.tftpl` | Host bootstrap template |
| `deployment/docker/daemon.json` | Docker daemon hardening and log rotation |
| `deployment/compose/base.yml` (moved to `docker-compose.yml` in Milestone 2) | Compose baseline |
| `Makefile` | `tf-fmt`, `tf-validate`, `tf-test`, `tf-plan`, `discovery` (no apply target) |

## 3. What the foundation would create (after approval)

| Resource | Count | Notes |
|---|---|---|
| KMS keys + aliases | 7 | data, ebs, rds, opensearch, secrets, ecr, logs |
| ECR repositories | 6 | frontend, backend, collector, worker, reverse-proxy, ai-agent |
| IAM roles | 2 | host instance role; `collector-publisher` function role |
| Security groups | 2 | host; interface endpoints |
| EC2 instance | 1 | r7i.2xlarge, Ubuntu 24.04, no public IP, termination protection |
| EBS data volumes | 2 | spool 500 GB, application data 100 GB (+ 100 GB root) |
| Subnets | 0 or more | only if `new_private_subnets` is set |

It does **not** create or change: VPCs, route tables or routes, internet/NAT gateways, Transit Gateway or Direct Connect resources.

## 4. Tests performed and results

| Test | Command | Result |
|---|---|---|
| Formatting | `terraform fmt -recursive -check` | PASS |
| Validation, prod environment | `terraform validate` (Terraform 1.17.3, AWS provider 6.75.0) | PASS |
| Validation, bootstrap | `terraform validate` | PASS |
| Offline policy tests (mocked provider) | `terraform test` | PASS — 9 passed, 0 failed |
| Bootstrap template renders and parses | rendered with sample values, `bash -n` | PASS |
| `daemon.json` parses | JSON load | PASS |

Policy tests cover: no public IP; IMDSv2 required with hop limit 1; encrypted root and data volumes; gp3 and 500 GB spool default; collector ingress exactly the registered FAZ sources on one TCP port; no `0.0.0.0/0` egress; KMS rotation; ECR immutability and scan-on-push; rejection of an open collector source, an open UI range, another region, a privileged port and an empty FAZ list.

**NOT TESTED**

| Item | Why |
|---|---|
| `terraform plan` against the real account | No AWS access; no discovery output for `vpc_id`, subnets, account ID |
| Host bootstrap on a real instance | No deployment approved |
| `docker compose config` on `base.yml` | No Docker daemon in the build session; YAML only |
| `shellcheck` on the bootstrap | Not installed in the build session |
| IAM policies against real API behaviour | Mocked provider does not evaluate IAM |

The mocked tests prove the configuration's intent, not AWS behaviour. They are not a substitute for a reviewed plan.

## 5. Known limitations and open items

| # | Item | Impact |
|---|---|---|
| 1 | **Package sources for the private host.** The bootstrap installs Docker from `download.docker.com` and Ubuntu archives. A private subnet with no NAT or proxy cannot reach them | Decide: outbound proxy, NAT, internal mirror, or a pre-baked AMI. Until then the bootstrap would fail at step 3 (loudly) |
| 2 | Container credentials. IMDS hop limit 1 keeps containers away from the instance role; the per-service credential broker that hands each container its function-role session is **NOT IMPLEMENTED** (comes with the first AWS-calling service in Milestone 2) | — |
| 3 | The host security group opens 443 to `ui_client_cidrs` directly. This is interim until the internal ALB module exists | Milestone 7 |
| 4 | Host egress to the VPC CIDR on 443 is broader than "endpoints only" | Tighten to the endpoint security group once the endpoints module exists |
| 5 | `final_snapshot = true` on data volumes means a destroy leaves snapshots behind (intended, but they cost money and must be cleaned up deliberately) | Rollback procedure |
| 6 | The instance has termination protection; `terraform destroy` needs it disabled first | Rollback procedure |
| 7 | Kinesis stream ARN in the publisher policy is built from the planned name; the stream itself is Milestone 3 | — |
| 8 | AMI is resolved from Canonical's SSM parameter at first apply and then ignored for changes; patching is by in-place updates or a deliberate rebuild | Operations runbook |
| 9 | Single shared host remains a single point of failure | By design for the POC |

## 6. Security findings

- No secrets, account IDs or real addresses are in the repository; `terraform.tfvars`, `backend.hcl`, state and plan files are git-ignored.
- KMS key policies delegate to IAM in the same account (standard pattern). Per-role key usage is granted in role policies; only the `collector-publisher` grant exists so far.
- One instance role can assume every function role on the shared host (threat T08, risk R16) — unchanged, inherent to the single-host POC.

## 7. Cost impact

Foundation only, on-demand Mumbai list prices from the Milestone 0 price file: EC2 $399 + EBS 700 GB $64 + 7 KMS keys $7 + ECR (small) ≈ **$470/month** once applied. The state bucket and its key add about $1. Nothing is being charged now — nothing is deployed.

## 8. Rollback (foundation)

Before apply there is nothing to roll back. After an approved apply: disable termination protection on the host, `terraform destroy` in `environments/prod`, then delete the final EBS snapshots if they are not needed. KMS keys enter a 30-day deletion window. The state bucket has `prevent_destroy` and is removed last, by hand.

## 9. Next

- Blocked on you: discovery output, FAZ sources and port, package-source decision (item 1).
- Milestone 2 (collector) can start in parallel without AWS: receiver, parser, write-ahead spool, publisher and tests against a local Kinesis emulator — but the parser needs sanitised FAZ sample logs to be more than a hypothesis.
